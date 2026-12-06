# Architecture and threat model

The API runs as one process with a synchronous SQLite writer. Requests are validated before entering the writer. Each call has `expected_sequence`; accepted events with a larger sequence are inserted into `pending_events` and are not treated as processed. A later contiguous event drains the buffer in order. Finalization marks unresolved buffered events `FAILED_GAP`.

A transaction persists the interaction, all deterministic rule findings, the audit entry, and any escalation. Hash input is canonical JSON containing call, sequence, interaction hash, rule version, and findings. The chain is per call and begins with 64 zeroes. SQLite triggers reject ordinary UPDATE/DELETE operations on processed interactions, violations, and audit entries. Verification recomputes every entry, cross-checks the stored interaction payload and findings, and checks sequence continuity and links.

The trust model covers application-level mistakes, duplicate delivery, out-of-order delivery, and accidental audit edits. It does not cover a database administrator who can alter schema/triggers, replace the SQLite file, or change the policy file without deployment controls. A production design should use immutable/off-host audit export, access control, key management, and a shared queue or database-backed lease for multiple workers.
