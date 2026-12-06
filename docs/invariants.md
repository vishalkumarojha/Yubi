# Invariants

1. Every accepted event is either durably processed, buffered, or explicitly `FAILED_GAP` after finalization.
2. Only the contiguous expected sequence is processed. Events arriving 3, 1, 2 produce audit entries 1, 2, 3; a permanent gap cannot silently succeed.
3. The `(call_id, sequence_no)` and content-hash uniqueness constraints prevent conflicting or duplicate processing. The process writer lock makes concurrent same-process requests deterministic.
4. Every configured applicable rule is evaluated for each processed event. This establishes rule-evaluation completeness, not perfect detection effectiveness.
5. Audit verification recomputes every canonical SHA-256 entry, checks genesis, previous links, and sequence continuity.
6. Audit UPDATE and DELETE operations are rejected by SQLite triggers.
7. Critical/high deterministic findings and unsupported high-risk states create pending escalation work. Unmatched ordinary turns do not.
8. Tool preflight blocks denied critical tools without persisting an execution event.

Tests in `tests/test_core.py` and `tests/test_api.py` exercise these invariants, including deliberately corrupted audit state and actual concurrent duplicate submissions.
