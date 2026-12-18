"""Offline validation of the bundled JSON Schema subset and gate constraints."""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = ROOT / "references/suite/schemas"
if not SCHEMAS.exists():
    SCHEMAS = ROOT / "schemas"


def validate(value, schema, path="$"):
    if isinstance(schema, str):
        schema = json.loads((SCHEMAS / schema).read_text())
    if "$ref" in schema:
        return validate(value, schema["$ref"], path)
    kind = schema["type"]
    if not isinstance(value, {"string": str, "array": list, "object": dict}[kind]):
        raise ValueError(f"{path} expected {kind}")
    if kind == "object":
        if set(value) != set(schema["required"]):
            raise ValueError(f"{path} missing or unexpected keys")
        for key, spec in schema["properties"].items():
            validate(value[key], spec, path + "." + key)
    elif kind == "array":
        if len(value) < schema["minItems"] or len({json.dumps(i, sort_keys=True) for i in value}) != len(value):
            raise ValueError(f"{path} insufficient or duplicate entries")
        for index, item in enumerate(value):
            validate(item, schema["items"], f"{path}[{index}]")
    elif value not in schema.get("enum", [value]) or not re.search(schema.get("pattern", ""), value):
        raise ValueError(f"{path} invalid value")


IDENTITY = ("candidate", "build_inputs", "package", "environment", "scope", "evidence_id")
GATES = ("pass", "conditional", "undetermined", "block")
LABELS = {
    "SER": ("Merge", "Conditional Merge", "Insufficient Evidence", "Request Changes"),
    "SSR": ("Approve", "Request Security Changes", "Insufficient Evidence", "Block Release"),
    "UXR": ("Ship", "Request UX Changes", "Insufficient Evidence", "Block Release"),
    "SQA": ("Validated", "Conditional Validation", "Insufficient Evidence", "Failed Validation"),
    "SRR": ("Operationally Ready", "Conditional Readiness", "Insufficient Evidence", "Operational Hold"),
    "GRB": ("🟢 Go", "🌕 Conditional Go", "⚪ Decision Deferred", "🔴 No-Go"),
}
CLOSED = {"resolved", "superseded"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def known(value):
    return value.strip().lower() not in {"unknown", "unverified", "tbd", "n/a", "none", "pending", "missing", "no recorded decision", "no decision supplied", "not approved", "denied", "-", ""}


def shape(data, kind):
    require(isinstance(data, dict), "expected object")
    validate(data, kind + ".schema.json")
    if re.search(r"(?i)\b(?:api[_-]?key|password|access[_-]?token|client_secret)\s*[:=]\s*\S+", json.dumps(data)):
        raise ValueError("possible credential assignment, redact before exchange")


def check_report(r):
    role, gate, complete = r["domain"], r["gate"], r["completeness"]
    require(not re.search(r"(?i)\bverdict\s*:|[\r\n]", r["reason"]), "supply rationale only, without a verdict")
    if gate == "pass":
        require(complete == "complete" and all(known(r[k]) for k in IDENTITY), "pass requires complete coverage and identity")
    if complete == "insufficient":
        require(gate in ("undetermined", "block"), "insufficient coverage")
    tier = r["tier"]
    if role == "UXR":
        require(tier != "n/a", "missing UX tier")
        minimum = "undetermined" if tier == "unassessed" else "block" if tier == "1" else "conditional" if int(tier) < 6 else "pass"
        require(GATES.index(gate) >= GATES.index(minimum), "UX tier contradicts verdict")
    else:
        require(tier == "n/a", "UX tier only")
    ids = set()
    proofs = {p["finding"]: p for p in r["closures"]}
    require(len(proofs) == len(r["closures"]), "duplicate closure")
    for f in r["findings"]:
        key = f["id"]
        require(key not in ids and key.startswith(role + "-"), "duplicate or foreign finding ID")
        ids.add(key)
        if f["kind"] == "gap":
            require(f["severity"] == "Unassessed", "do not grade an evidence gap as a defect")
        else:
            require(f["severity"] in ("Minor", "Major", "Critical", "Low", "Medium", "High"), "invalid severity")
        if f["status"] in CLOSED:
            p = proofs.pop(key, None)
            require(p and p["decision"] == f["status"] and all(known(x) for x in p.values())
                    and p["candidate"] == r["candidate"] and p["scope"] == r["scope"],
                    "missing or mismatched closure evidence")
            expected = "passed" if f["status"] == "resolved" else "scope-change-verified"
            require(p["result"] == expected, "closure requires verified outcome")
            require(f["basis"] == "Observed" and f["verification"] not in ("reported", "unverified"),
                    "independent verification required")
            continue
        if f["priority"] == "P0" or f["severity"] == "Critical" or f["effect"] == "block":
            require(gate == "block", "blocking finding cannot be downgraded")
        if f["priority"] == "P1" or f["effect"] == "conditional" or f["kind"] == "gap":
            require(gate != "pass", "open conditions prevent pass")
    require(not proofs, "unused closure")
    return gate


def specialist_gate(data):
    shape(data, "bundle")
    ids, seen = set(), {}
    stale = any(not known(data[k]) for k in IDENTITY)
    for r in data["reports"]:
        gate = check_report(r)
        role = r["domain"]
        require(role != "GRB" and r["review_id"] not in ids, "expected distinct specialists")
        ids.add(r["review_id"])
        if any(data[k] != r[k] for k in IDENTITY):
            stale = True
            continue
        seen.setdefault(role, set()).add(gate)
    gates = set().union(*seen.values())
    if "block" in gates:
        return "block"
    if stale or set(data["required"]) - seen.keys() or "undetermined" in gates or any(len(g) > 1 for g in seen.values()):
        return "undetermined"
    return "conditional" if "conditional" in gates else "pass"


def assess(data, bundle=None):
    require(isinstance(data, dict), "expected object")
    if "tasks" in data:
        shape(data, "remediation")
        require(bundle is not None, "handoff requires --bundle")
        require(data == handoff(bundle), "handoff differs from source findings or release identity")
        return "pending"
    if "reports" not in data:
        shape(data, "review-report")
        return check_report(data)
    gate = specialist_gate(data)
    return "block" if approval_failures(data) else gate


def approval_failures(data):
    failures = []
    requirements = set()
    for a in data["approvals"]:
        name = a["requirement"]
        require(name not in requirements, "duplicate approval requirement")
        requirements.add(name)
        if a["state"] != "approved":
            failures.append(f"{name} is {a['state']}")
        elif not known(a["reference"]) or not known(a["owner"]):
            failures.append(f"{name} lacks a decision reference or owner")
        for key in IDENTITY[:-1]:
            if a[key] != data[key]:
                failures.append(f"{name} {key} mismatch. Expected {data[key]}, supplied {a[key]}")
    return failures


def unique(values):
    return list(dict.fromkeys(values))


def handoff(bundle):
    assess(bundle)
    groups = {}
    for r in bundle["reports"]:
        require(all(r[k] == bundle[k] for k in IDENTITY), "cannot transfer stale findings")
        for f in r["findings"]:
            if f["status"] not in CLOSED:
                groups.setdefault(f["group"], []).append((r, f))
    tasks = []
    for group in groups.values():
        priority = min(min(f["priority"], "P0" if f["severity"] == "Critical" or f["effect"] == "block"
                           else "P1" if f["effect"] == "conditional" or f["kind"] == "gap" else "P3")
                       for _, f in group)
        tasks.append(dict(sources=[r["review_id"] + "/" + f["id"] for r, f in group],
                          owner=", ".join(unique(f["owner"] for _, f in group)),
                          priority=priority, objective=" ".join(unique(f["fix"] for _, f in group)),
                          constraints=["Preserve evidence and existing authorization limits"],
                          due="before release" if priority <= "P1" else "backlog",
                          acceptance=unique(f["acceptance"] for _, f in group),
                          return_to=unique(r["domain"] for r, _ in group)))
    return dict(**{k: bundle[k] for k in IDENTITY}, contract_version="2.0.0", authorization="pending", tasks=tasks)


def load(path):
    return json.loads(Path(path).read_text())


def label(role, gate):
    return LABELS[role][GATES.index(gate)]


def markdown_check(text, role, bundle=None):
    first = text.strip().splitlines()[0] if text.strip() else ""
    prefix = "" if role == "GRB" else "Verdict: "
    gate = next((g for g in GATES if first.startswith(prefix + label(role, g) + " —")), None)
    require(gate, "invalid decision line")
    declarations = r"(?im)^\s*(?:🟢 Go|🌕 Conditional Go|🔴 No-Go|⚪ Decision Deferred)" if role == "GRB" else r"(?im)^\s*Verdict:"
    require(len(re.findall(declarations, text)) == 1, "ambiguous verdict")
    # Strip only the negated phrase. Other risks on that line remain active.
    active = re.sub(r"(?i)\b(?:no (?:P[01]|critical)|P[01]:\s*none)\b", "", text)
    if gate != "block":
        require(not re.search(r"(?i)\b(?:P0|Critical|open blocker|mandatory (?:policy )?hold)\b", active),
                "explicit blocker requires hold or structured closure review")
    if gate in ("pass", "conditional"):
        require(not re.search(r"(?i)completeness:\s*insufficient\b", text), "insufficient coverage")
    if gate == "pass":
        require(not re.search(r"(?i)completeness:\s*partial|\bP1\b", active), "pass contradicts evidence")
    if role == "UXR":
        section = re.search(r"(?im)^## Risk Tier\s*\n([^\n]+)", text)
        require(section, "missing overall tier")
        tier = re.match(r"(unassessed|tier [1-7])\b", section[1], re.I)
        require(tier, "invalid overall tier")
        t = tier[1].lower()
        require(gate == "block" or (t != "tier 1" and (gate == "undetermined" or
                (t != "unassessed" and (gate != "pass" or t in ("tier 6","tier 7"))))), "tier conflict")
    if role == "GRB":
        require(bundle is not None or gate == "block", "supply --bundle for non-blocking board decisions")
        if bundle is not None:
            require(GATES.index(gate) >= GATES.index(assess(bundle)), "board weaker than evidence")
    return gate


def render(b, out):
    gate = assess(b)
    tasks = handoff(b)
    assess(tasks, b)
    out.mkdir(parents=True, exist_ok=True)
    (out/"handoff.json").write_text(json.dumps(tasks, indent=2)+"\n")
    lines = [label("GRB", gate)+" — specialist result "+specialist_gate(b),
             "## TL;DR", "Verify all conditions and human decisions before use.",
             "## Gate Scorecard", "Evidence: scoped specialist reports. Assumption: supplied target. Unknown: see gaps below."]
    lines.extend(f"- {k} • {b[k]}" for k in IDENTITY)
    for i,r in enumerate(b["reports"],1):
        decision = label(r["domain"], r["gate"])
        name = f"report-{i}.md"
        lines.append(f"- [{r['review_id']}]({name}) • {decision}")
        body = ["Verdict: "+decision+" — "+r["reason"], "Scope: "+r["scope"], "Completeness: "+r["completeness"],
                "Coverage: "+", ".join(r["coverage"])]
        if r["domain"]=="UXR":
            body.extend(["## Risk Tier","Unassessed" if r["tier"]=="unassessed" else "Tier "+r["tier"]])
        body.append("## Findings")
        for f in r["findings"]:
            if f["status"] in CLOSED:
                body.append(f"- {f['id']} · {f['status']} · See closure record in bundle.json.")
                continue
            body.append(f"- {f['id']} · {f['severity']} · {f['priority']} · {f['status']} · {f['impact']} Evidence: {f['basis']} at {f['location']}. Verification: {f['check']}")
        if not r["findings"]:
            body.append("No findings.")
        body.extend(["## Release Checklist" if r["domain"]=="UXR" else "## Required Actions", "Required actions:","- [ ] Verify applicable conditions in [handoff](handoff.json)."])
        (out/name).write_text("\n\n".join(body)+"\n")
    lines.extend(["## Execution Plan","Risk severity and mitigation appear in linked reports. Verification by owner before release date. Minimum CI and permissions require separate review."])
    lines.append("P0: hold release pending resolution." if gate == "block" else "P0: none confirmed.")
    lines.extend(f"- {a['requirement']} • {a['state']} • {a['owner']} • {a['reference']}" for a in b["approvals"])
    lines.extend(f"- Approval hold • {failure}" for failure in approval_failures(b))
    for task in tasks["tasks"]:
        lines.append(f"- {task['priority']} · {', '.join(task['sources'])} · {task['owner']} · {task['objective']} Due {task['due']}.")
    lines.extend(["## Artifacts","[Source bundle](bundle.json)","## Implementation Handoff","[Pending tasks](handoff.json)"])
    (out/"board.md").write_text("\n\n".join(lines)+"\n")
    (out/"bundle.json").write_text(json.dumps(b,indent=2,ensure_ascii=False)+"\n")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("input")
    parser.add_argument("--bundle")
    parser.add_argument("--render", type=Path)
    args = parser.parse_args()
    try:
        data = load(args.input)
        print(assess(data, load(args.bundle) if args.bundle else None))
        if args.render:
            render(data, args.render)
    except (ValueError, OSError, KeyError) as error:
        sys.exit(str(error))
