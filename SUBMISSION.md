Submission Header: Problem 4: AI Voice Agent Safety & Invariant Verification

Candidate Name: Vishal Kumar Ojha

Selected Problem: Problem 4 – AI Voice Agent Safety & Invariant Verification

GitHub Repository: https://github.com/vishalkumarojha/Yubi

Submission Branch: feature/voice-audit-framework-20261205-1843

Final Target Commit SHA: 472db7312ecac599866a980ee81811e13cda5bc5

1. Problem Definition
Voice-agent transcripts and tool calls can expose sensitive data, omit required disclosures, or invoke unsafe tools. The system provides a deterministic, replayable evaluation boundary. It does not claim to detect every conceivable safety violation.

2. Solution Approach with use case
A financial-services contact centre submits ordered conversation turns. YAML rules inspect transcript text, nested tool arguments, contextual disclosure actions, denied tools, and unsupported high-risk states. Critical/high findings enter a review queue. An optional LLM is intentionally disabled by default.

3. User Interface Design wherever applicable
The MVP is an HTTP API for agent integrations and compliance automation. Preflight evaluates a proposed tool event before execution. Audit, violation, pending-event, escalation, health, finalization, and review endpoints support operators without adding an unverified dashboard.

4. System Architecture & Technical Approach
FastAPI validates Pydantic input. A single-process synchronous SQLite writer uses WAL for readers, transactions for atomic persistence, and uniqueness constraints for idempotency. Each call has a durable expected sequence. Out-of-order events remain buffered until the next contiguous sequence arrives. SHA-256 hashes of canonical payloads form an append-only, trigger-protected audit chain.

5. Invariants, Concurrency & Edge Conditions
Tests cover rule coverage, nested PII, contextual disclosure, 3-1-2 arrival, permanent gaps, finalization, duplicate concurrent submissions, conflicting duplicates, tamper detection, denied-tool preflight, and ordinary unmatched turns. A finalized gap marks buffered events FAILED_GAP rather than silently succeeding. SQLite does not provide unrestricted concurrent writes; production workers require a shared ordering mechanism.

6. Empirical Benchmarks & Performance Metrics
A measured WSL run used 1,000 synthetic calls, three turns per call, and 3,000 ingestion events. It measured 98.306 calls/s, 294.918 events/s, p50 104.748 ms, p95 126.105 ms, p99 174.768 ms, 382.602 MiB peak RSS, and zero processing failures. Against labelled synthetic events, precision was 1.0, recall 1.0, and event false-positive rate was 0.0 across 513 labelled positive events. The environment was Python 3.14.4, SQLite 3.46.1, 12 reported CPUs, and WSL2 Linux. These are local measurements, not production capacity claims.

7. Trade-Off Analysis & Scalability Limits
SQLite keeps the submission reproducible and dependency-light but limits this MVP to one process writing one database. The benchmark is deterministic and labelled but cannot represent real speech, policy ambiguity, network latency, or adversarial distributions. Authentication and multilingual semantic classification are out of scope.

8. AI Assistance Audit Log
During implementation review, the initial generated design treated sorting currently stored rows as sufficient for out-of-order ingestion and proposed an in-memory lock as concurrency control. Tests exposed that neither handles permanently missing events or multiple workers. The implementation was corrected to use durable buffering, expected-sequence tracking, explicit finalization, transactional constraints, and documented single-process scope. The initial API-only Docker sketch also could not execute and terminate an evaluator; it was replaced with health-checked API and one-shot evaluator services.
