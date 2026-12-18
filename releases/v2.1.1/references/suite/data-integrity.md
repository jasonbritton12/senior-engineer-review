# Data Integrity 1.0.0

Name the authoritative source, entity key, schema version, effective time zone and expected invariants. Trace one record across import, transformation, persistence, publication and readback. Compare counts and field-level values, including missing versus null, duplicates, stale snapshots and inclusive/exclusive time boundaries.

Engineering checks transactions, ordering and idempotency. Security checks isolation and retention. UX checks scope previews, status and recovery. QA reconciles expected vs observed records after retry, partial completion, migration and clock changes. Reliability checks restoration, replay and reconciliation alerts. Greenlight assesses affected records and feasible containment. Use masked identifiers and isolated fixtures. Identify any step where data could not be reconciled.
