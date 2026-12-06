Submission Header: Problem 4: AI Voice Agent Safety & Invariant Verification

Candidate Name: Vishal Kumar Ojha

Institution & Roll Identifier: VIT Bhopal University | 23BHI10067

GitHub Repository: https://github.com/vishalkumarojha/Yubi

Submission Branch: feature/voice-audit-framework-20261205-1843

Target Commit Hash: 0e631801be8cc03018f2442f4526a857ccd6b650

1. Problem Definition
Voice-agent transcripts and tool calls can expose sensitive data, omit required disclosures, or invoke unsafe tools. This system provides a deterministic, replayable evaluation boundary. It does not claim to detect every conceivable safety violation.

2. Solution Approach with usecase
A financial-services contact centre submits ordered conversation turns. Canonical hashing provides idempotency. A versioned YAML policy engine checks transcript text, nested tool arguments, contextual disclosure actions, denied tools, and unsupported high-risk states. Events arriving out of order are durably buffered until contiguous; unresolved events become FAILED_GAP on explicit finalization. Critical/high findings enter a human-review queue. LLM classification is optional and disabled by default. This prioritizes reproducibility and inspectable policy behavior over semantic coverage.

3. User Interface Design wherever applicable
The MVP exposes an HTTP API for agent integrations and compliance automation. Preflight evaluates a proposed tool event before execution. Audit, violation, pending-event, escalation, health, finalization, and review endpoints support operators without an unverified dashboard.

4. System Architecture & Technical Approach
FastAPI validates Pydantic input. A single-process synchronous SQLite writer uses WAL for readers, transactions for atomic persistence, and uniqueness constraints for idempotency. Each call stores an expected sequence and pending events. A contiguous-drain algorithm processes each eligible event exactly once. SHA-256 hashes of canonical audit payloads form a per-call chain from a genesis hash. SQLite triggers protect processed interactions, violations, and audit entries from ordinary UPDATE/DELETE operations; verification cross-checks stored payloads and findings.

5. Invariants, Concurrency & Edge Conditions
Tests cover all configured rule evaluation, nested PII, contextual disclosure, 3-1-2 arrival, sparse and permanent gaps, repeated finalization, duplicate concurrent HTTP submissions, conflicting duplicates, in-memory SQLite, tamper detection, denied-tool preflight, malformed metadata, and ordinary unmatched turns. Accepted events are durably processed, buffered, or explicitly failed. SQLite does not provide unrestricted concurrent writes; the single-process writer scope is explicit.

6. Empirical Benchmarks & Performance Metrics
A measured WSL in-process run used 10,000 synthetic calls, three turns per call, and 30,000 ingestion events. It measured 94.657 calls/s, 283.971 events/s, p50 110.860 ms, p95 126.866 ms, p99 156.899 ms, 832.047 MiB peak RSS, and zero processing failures. Against labelled synthetic events, precision was 1.0, recall 1.0, and event false-positive rate was 0.0 across 4,943 labelled positive events. The Docker one-command evaluator path (5,000 calls, concurrency 32) completed in 118 seconds including image build, tests, and container startup; it measured 49.419 calls/s, 148.258 events/s, p50 197.722 ms, p95 340.990 ms, p99 397.875 ms, 63.781 MiB peak RSS, zero failures, and the same detection scores. Environment: Python 3.14.4 in WSL2 and Python 3.12.16 in Docker, SQLite 3.46.1, 12 reported CPUs, seed 42, deterministic rules. These are local synthetic measurements, not production capacity claims.

7. Trade-Off Analysis & Scalability Limits
• Trade-offs: SQLite for reproducibility vs. horizontal scaling; synchronous FastAPI for write ordering vs. async throughput; deterministic rules for auditability vs. LLM semantic coverage.
• 10× Bottlenecks: (a) SQLite write contention → PostgreSQL with advisory locks; (b) single-process ingestion → stateless workers plus Redis Streams partitioned by call_id; (c) LLM latency → batch asynchronous classification with local model caching; (d) audit-chain verification → Merkle-tree aggregation for O(log n) checks.
• Known Limitations: no authentication/authorization (trusted-network assumption); single-writer SQLite; LLM disabled by default; synthetic labelled evaluation only; no regulatory certification. Production requires API keys/RBAC/mTLS, PostgreSQL, a durable queue, calibrated domain rule packs, and legal review.

8. AI Assistance Audit Log
• Tools: OpenCode (Big Pickle), Python 3.14 on WSL2, Docker Compose; no external LLM runtime is enabled by the application itself.
• Documented Flaw: AI-generated benchmark code imported the POSIX-only `resource` module unconditionally and used default temporary-directory cleanup. The README advertised Windows execution, but importing the benchmark raised ModuleNotFoundError on Windows; after a successful Windows run, SQLite still held `audit.sqlite3`, so cleanup raised PermissionError.
• Why Wrong: `resource` does not exist on Windows, and SQLite file handles are not released until connections close. A platform-specific assumption in a cross-platform harness is a correctness defect, not a cosmetic one.
• Diagnosis: reproduced with Python 3.14.9 on Windows and Python 3.14.4 in WSL2; the Linux run passed and masked the failure.
• Fix: guarded the import, added `peak_memory_mb()` returning null where the module is unavailable, and created the temporary directory with `ignore_cleanup_errors=True`.
• Regression Test: `tests/test_benchmark.py::test_peak_memory_is_optional_without_posix_resource`; the full suite (23 tests) now runs on both Windows and Linux.
