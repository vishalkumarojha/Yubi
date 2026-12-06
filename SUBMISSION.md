Submission Header: Problem 4: AI Voice Agent Safety & Invariant Verification

Candidate Name: [PLACEHOLDER — YOUR FULL NAME]
Institution & Roll Identifier: [PLACEHOLDER — COLLEGE | ROLL NUMBER]
GitHub Repository Link: https://github.com/vishalkumarojha/Yubi
Target Commit Hash: [PLACEHOLDER — EXACT SHA FROM git rev-parse HEAD]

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
A measured WSL run used 10,000 synthetic calls, three turns per call, and 30,000 ingestion events. It measured 94.657 calls/s, 283.971 events/s, p50 110.860 ms, p95 126.866 ms, p99 156.899 ms, 832.047 MiB peak RSS, and zero processing failures. Against labelled synthetic events, precision was 1.0, recall 1.0, and event false-positive rate was 0.0 across 4,943 labelled positive events. Environment: Python 3.14.4, SQLite 3.46.1, 12 reported CPUs, WSL2 Linux, seed 42, deterministic rules, and three turns per call. These are local synthetic measurements, not production capacity claims.

7. Trade-Off Analysis & Scalability Limits
Limitations are: (1) no authentication/authorization; production requires API keys, RBAC, and mTLS; (2) a single-process SQLite writer; production requires PostgreSQL, a durable queue, and cross-worker ordering; (3) deterministic rules only, with LLM disabled; semantic certainty still requires calibrated human review; (4) synthetic labelled evaluation only, not real transcript or telephony capacity; and (5) no regulatory certification; domain rule packs and legal review remain necessary.

At 10× scale (1M calls/day), bottlenecks are: (a) SQLite write contention → migrate to PostgreSQL with advisory locks; (b) single-process ingestion → stateless workers + Redis Streams with per-call_id partitioning; (c) LLM latency → batch async classification with local model caching; (d) audit chain verification → Merkle tree aggregation for O(log n) verification.

8. AI Assistance Audit Log
AI tools used: Hermes Agent with GPT-5.6-luna and an independent review subagent; no external LLM runtime is enabled by the application. The initial generated design incorrectly treated sorting currently stored rows as sufficient for out-of-order ingestion and proposed an in-memory lock as concurrency control. Tests and review showed that this cannot handle permanent gaps or multiple workers. The fix added durable buffering, expected-sequence tracking, explicit finalization, transactional constraints, and documented single-process scope. An API-only Docker sketch also could not run and terminate an evaluator; it was replaced with health-checked API and one-shot evaluator services.
