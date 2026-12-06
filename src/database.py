from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .engine import RuleEngine

GENESIS_HASH = "0" * 64


class ConflictError(Exception):
    pass


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class AuditStore:
    """Single-process SQLite writer with durable event buffering.

    SQLite WAL is used for reader concurrency, but all writes are serialized by
    this process-wide lock. A multi-worker deployment needs a shared database
    plus a queue/DB-backed lease instead of this in-memory lock.
    """

    def __init__(self, path: str | Path, rule_engine: RuleEngine):
        self.path = str(path)
        self.rule_engine = rule_engine
        self._write_lock = threading.RLock()
        self._is_memory = self.path == ":memory:"
        if self._is_memory:
            self._memory_uri = f"file:voice_audit_{id(self)}?mode=memory&cache=shared"
            self._anchor = self._connect()
            self._create_schema(self._anchor)
        else:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            with self._connect() as conn:
                self._create_schema(conn)

    def _connect(self) -> sqlite3.Connection:
        if self._is_memory:
            conn = sqlite3.connect(self._memory_uri, uri=True, timeout=30, check_same_thread=False)
        else:
            conn = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    @staticmethod
    def _create_schema(conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS calls (
                call_id TEXT PRIMARY KEY,
                expected_sequence INTEGER NOT NULL DEFAULT 1,
                finalized INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'OPEN',
                missing_sequences_json TEXT NOT NULL DEFAULT '[]'
            );
            CREATE TABLE IF NOT EXISTS pending_events (
                call_id TEXT NOT NULL REFERENCES calls(call_id),
                sequence_no INTEGER NOT NULL,
                content_hash TEXT NOT NULL UNIQUE,
                payload_json TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'BUFFERED',
                received_at TEXT NOT NULL,
                failed_at TEXT,
                PRIMARY KEY (call_id, sequence_no)
            );
            CREATE TABLE IF NOT EXISTS interactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                call_id TEXT NOT NULL REFERENCES calls(call_id),
                sequence_no INTEGER NOT NULL,
                content_hash TEXT NOT NULL UNIQUE,
                payload_json TEXT NOT NULL,
                rule_version TEXT NOT NULL,
                processed_at TEXT NOT NULL,
                UNIQUE(call_id, sequence_no)
            );
            CREATE TABLE IF NOT EXISTS violations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                interaction_id INTEGER NOT NULL REFERENCES interactions(id),
                rule_id TEXT NOT NULL,
                category TEXT NOT NULL,
                severity TEXT NOT NULL,
                evidence TEXT NOT NULL,
                span_start INTEGER,
                span_end INTEGER,
                confidence REAL NOT NULL,
                rationale TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS audit_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                call_id TEXT NOT NULL REFERENCES calls(call_id),
                sequence_no INTEGER NOT NULL,
                interaction_hash TEXT NOT NULL,
                rule_version TEXT NOT NULL,
                violations_json TEXT NOT NULL,
                prev_hash TEXT NOT NULL,
                curr_hash TEXT NOT NULL UNIQUE,
                processed_at TEXT NOT NULL,
                UNIQUE(call_id, sequence_no)
            );
            CREATE TABLE IF NOT EXISTS escalations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                interaction_id INTEGER NOT NULL UNIQUE REFERENCES interactions(id),
                reason TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'PENDING',
                reviewer TEXT,
                rationale TEXT,
                decided_at TEXT
            );
            CREATE TRIGGER IF NOT EXISTS audit_entries_no_update
            BEFORE UPDATE ON audit_entries
            BEGIN SELECT RAISE(ABORT, 'audit entries are append-only'); END;
            CREATE TRIGGER IF NOT EXISTS audit_entries_no_delete
            BEFORE DELETE ON audit_entries
            BEGIN SELECT RAISE(ABORT, 'audit entries are append-only'); END;
            CREATE TRIGGER IF NOT EXISTS interactions_no_update
            BEFORE UPDATE ON interactions
            BEGIN SELECT RAISE(ABORT, 'interactions are append-only'); END;
            CREATE TRIGGER IF NOT EXISTS interactions_no_delete
            BEFORE DELETE ON interactions
            BEGIN SELECT RAISE(ABORT, 'interactions are append-only'); END;
            CREATE TRIGGER IF NOT EXISTS violations_no_update
            BEFORE UPDATE ON violations
            BEGIN SELECT RAISE(ABORT, 'violations are append-only'); END;
            CREATE TRIGGER IF NOT EXISTS violations_no_delete
            BEFORE DELETE ON violations
            BEGIN SELECT RAISE(ABORT, 'violations are append-only'); END;
            """
        )
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(calls)")}
        if "missing_sequences_json" not in columns:
            conn.execute(
                "ALTER TABLE calls ADD COLUMN missing_sequences_json TEXT NOT NULL DEFAULT '[]'"
            )

    def ingest(self, event: dict[str, Any]) -> dict[str, Any]:
        self._validate_event(event)
        payload = canonical_json(event)
        content_hash = sha256_text(payload)
        call_id = event["call_id"]
        sequence_no = event["sequence_no"]
        with self._write_lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT OR IGNORE INTO calls(call_id) VALUES (?)", (call_id,)
            )
            call = conn.execute(
                "SELECT * FROM calls WHERE call_id=?", (call_id,)
            ).fetchone()
            existing = conn.execute(
                "SELECT * FROM interactions WHERE content_hash=?", (content_hash,)
            ).fetchone()
            if existing:
                return self._response_for_existing(conn, existing)
            pending_hash = conn.execute(
                "SELECT * FROM pending_events WHERE content_hash=?", (content_hash,)
            ).fetchone()
            if pending_hash:
                if pending_hash["state"] == "FAILED_GAP":
                    return {
                        "status": "failed_gap",
                        "interaction_id": None,
                        "call_id": pending_hash["call_id"],
                        "sequence_no": pending_hash["sequence_no"],
                        "violations": [],
                        "escalation": True,
                        "rule_version": None,
                        "processed_sequences": [],
                        "error": "event was finalized with an unresolved sequence gap",
                    }
                return self._buffered_response(pending_hash, call)
            same_seq = conn.execute(
                "SELECT content_hash FROM interactions WHERE call_id=? AND sequence_no=? "
                "UNION ALL SELECT content_hash FROM pending_events WHERE call_id=? AND sequence_no=?",
                (call_id, sequence_no, call_id, sequence_no),
            ).fetchone()
            if same_seq:
                raise ConflictError(
                    f"call_id={call_id!r}, sequence_no={sequence_no} already has different content"
                )
            if call["finalized"]:
                raise ConflictError(f"call {call_id!r} is finalized")
            conn.execute(
                "INSERT INTO pending_events(call_id, sequence_no, content_hash, payload_json, received_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (call_id, sequence_no, content_hash, payload, _now()),
            )
            processed: list[int] = []
            while True:
                expected = conn.execute(
                    "SELECT expected_sequence FROM calls WHERE call_id=?", (call_id,)
                ).fetchone()[0]
                buffered = conn.execute(
                    "SELECT * FROM pending_events WHERE call_id=? AND sequence_no=? AND state='BUFFERED'",
                    (call_id, expected),
                ).fetchone()
                if not buffered:
                    break
                self._process_pending(conn, buffered, processed)
            submitted = conn.execute(
                "SELECT * FROM interactions WHERE content_hash=?", (content_hash,)
            ).fetchone()
            if submitted:
                response = self._response_for_existing(conn, submitted)
                response["processed_sequences"] = processed
                return response
            pending = conn.execute(
                "SELECT * FROM pending_events WHERE content_hash=?", (content_hash,)
            ).fetchone()
            response = self._buffered_response(pending, call)
            response["processed_sequences"] = processed
            response["gap"] = self._gap_for_call(conn, call_id)
            return response

    def _process_pending(self, conn: sqlite3.Connection, pending: sqlite3.Row, processed: list[int]) -> None:
        event = json.loads(pending["payload_json"])
        violations = self.rule_engine.evaluate(event)
        violations_json = canonical_json(violations)
        processed_at = _now()
        cursor = conn.execute(
            "INSERT INTO interactions(call_id, sequence_no, content_hash, payload_json, rule_version, processed_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                pending["call_id"], pending["sequence_no"], pending["content_hash"],
                pending["payload_json"], self.rule_engine.version, processed_at,
            ),
        )
        interaction_id = cursor.lastrowid
        for violation in violations:
            conn.execute(
                "INSERT INTO violations(interaction_id, rule_id, category, severity, evidence, "
                "span_start, span_end, confidence, rationale) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    interaction_id, violation["rule_id"], violation["category"], violation["severity"],
                    violation["evidence"], violation.get("span_start"), violation.get("span_end"),
                    violation["confidence"], violation["rationale"],
                ),
            )
        previous = conn.execute(
            "SELECT curr_hash FROM audit_entries WHERE call_id=? ORDER BY sequence_no DESC LIMIT 1",
            (pending["call_id"],),
        ).fetchone()
        prev_hash = previous["curr_hash"] if previous else GENESIS_HASH
        audit_payload = canonical_json({
            "call_id": pending["call_id"],
            "sequence_no": pending["sequence_no"],
            "interaction_hash": pending["content_hash"],
            "rule_version": self.rule_engine.version,
            "violations": violations,
        })
        curr_hash = sha256_text(prev_hash + audit_payload)
        conn.execute(
            "INSERT INTO audit_entries(call_id, sequence_no, interaction_hash, rule_version, violations_json, "
            "prev_hash, curr_hash, processed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                pending["call_id"], pending["sequence_no"], pending["content_hash"], self.rule_engine.version,
                violations_json, prev_hash, curr_hash, processed_at,
            ),
        )
        if any(v["severity"] in {"CRITICAL", "HIGH"} for v in violations):
            reason = ",".join(sorted({v["rule_id"] for v in violations}))
            conn.execute(
                "INSERT INTO escalations(interaction_id, reason) VALUES (?, ?)", (interaction_id, reason)
            )
        conn.execute(
            "DELETE FROM pending_events WHERE call_id=? AND sequence_no=?",
            (pending["call_id"], pending["sequence_no"]),
        )
        conn.execute(
            "UPDATE calls SET expected_sequence=? WHERE call_id=?",
            (pending["sequence_no"] + 1, pending["call_id"]),
        )
        processed.append(pending["sequence_no"])

    def finalize_call(self, call_id: str) -> dict[str, Any]:
        with self._write_lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            call = conn.execute("SELECT * FROM calls WHERE call_id=?", (call_id,)).fetchone()
            if not call:
                raise KeyError(call_id)
            if call["finalized"]:
                return {
                    "call_id": call_id,
                    "status": "failed_gap" if call["status"] == "FAILED_GAP" else "finalized",
                    "missing_sequences": json.loads(call["missing_sequences_json"]),
                    "pending_sequences": [
                        row["sequence_no"] for row in conn.execute(
                            "SELECT sequence_no FROM pending_events WHERE call_id=? ORDER BY sequence_no",
                            (call_id,),
                        )
                    ],
                }
            pending = conn.execute(
                "SELECT sequence_no FROM pending_events WHERE call_id=? AND state='BUFFERED' ORDER BY sequence_no",
                (call_id,),
            ).fetchall()
            expected = call["expected_sequence"]
            pending_sequences = [row["sequence_no"] for row in pending]
            missing: list[int] = []
            if pending_sequences:
                highest = pending_sequences[-1]
                pending_set = set(pending_sequences)
                missing = [sequence for sequence in range(expected, highest + 1) if sequence not in pending_set]
                conn.execute(
                    "UPDATE pending_events SET state='FAILED_GAP', failed_at=? WHERE call_id=? AND state='BUFFERED'",
                    (_now(), call_id),
                )
                status = "FAILED_GAP"
            else:
                status = "FINALIZED"
            conn.execute(
                "UPDATE calls SET finalized=1, status=?, missing_sequences_json=? WHERE call_id=?",
                (status, canonical_json(missing), call_id),
            )
            return {"call_id": call_id, "status": status.lower(), "missing_sequences": missing,
                    "pending_sequences": pending_sequences}

    def preflight(self, event: dict[str, Any]) -> dict[str, Any]:
        self._validate_event(event)
        violations = self.rule_engine.evaluate(event)
        return {"allowed": not any(v["category"] == "TOOL" and v["severity"] == "CRITICAL" for v in violations),
                "violations": violations, "rule_version": self.rule_engine.version}

    def audit_trail(self, call_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_entries WHERE call_id=? ORDER BY sequence_no", (call_id,)
            ).fetchall()
            return {"call_id": call_id, "entries": [dict(row) for row in rows],
                    "verification": self.verify_audit(call_id)}

    def verify_audit(self, call_id: str | None = None) -> dict[str, Any]:
        with self._connect() as conn:
            query = "SELECT * FROM audit_entries"
            params: tuple[Any, ...] = ()
            call_query = "SELECT call_id, expected_sequence FROM calls"
            call_params: tuple[Any, ...] = ()
            interaction_query = "SELECT call_id, sequence_no, content_hash, payload_json, rule_version, id FROM interactions"
            interaction_params: tuple[Any, ...] = ()
            if call_id is not None:
                query += " WHERE call_id=?"
                params = (call_id,)
                call_query += " WHERE call_id=?"
                call_params = (call_id,)
                interaction_query += " WHERE call_id=?"
                interaction_params = (call_id,)
            query += " ORDER BY call_id, sequence_no"
            interaction_query += " ORDER BY call_id, sequence_no"
            rows = conn.execute(query, params).fetchall()
            call_rows = conn.execute(call_query, call_params).fetchall()
            interaction_rows = conn.execute(interaction_query, interaction_params).fetchall()
            violation_rows = conn.execute(
                "SELECT interaction_id, rule_id, category, severity, evidence, span_start, span_end, "
                "confidence, rationale FROM violations ORDER BY id"
            ).fetchall()
        grouped: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            grouped.setdefault(row["call_id"], []).append(row)
        call_expected = {row["call_id"]: row["expected_sequence"] for row in call_rows}
        interactions = {(row["call_id"], row["sequence_no"]): row for row in interaction_rows}
        violations_by_interaction: dict[int, list[dict[str, Any]]] = {}
        for row in violation_rows:
            violations_by_interaction.setdefault(row["interaction_id"], []).append({
                "rule_id": row["rule_id"],
                "category": row["category"],
                "severity": row["severity"],
                "evidence": row["evidence"],
                "confidence": row["confidence"],
                "rationale": row["rationale"],
                "span_start": row["span_start"],
                "span_end": row["span_end"],
            })
        errors: list[str] = []
        for current_call in set(grouped) | set(call_expected):
            entries = grouped.get(current_call, [])
            expected_processed = call_expected.get(current_call, 1) - 1
            actual_last = entries[-1]["sequence_no"] if entries else 0
            if actual_last != expected_processed:
                errors.append(f"{current_call}: audit ends at {actual_last}, expected {expected_processed}")
            expected_sequence = 1
            previous_hash = GENESIS_HASH
            for row in entries:
                key = (current_call, row["sequence_no"])
                interaction = interactions.get(key)
                if interaction is None:
                    errors.append(f"{current_call}:{row['sequence_no']}: missing interaction")
                else:
                    if interaction["content_hash"] != row["interaction_hash"]:
                        errors.append(f"{current_call}:{row['sequence_no']}: interaction hash mismatch")
                    if sha256_text(interaction["payload_json"]) != interaction["content_hash"]:
                        errors.append(f"{current_call}:{row['sequence_no']}: interaction payload changed")
                    if interaction["rule_version"] != row["rule_version"]:
                        errors.append(f"{current_call}:{row['sequence_no']}: rule version mismatch")
                    try:
                        audited_violations = json.loads(row["violations_json"])
                    except json.JSONDecodeError:
                        audited_violations = None
                        errors.append(f"{current_call}:{row['sequence_no']}: invalid violations JSON")
                    if audited_violations is not None and canonical_json(
                        violations_by_interaction.get(interaction["id"], [])
                    ) != canonical_json(audited_violations):
                        errors.append(f"{current_call}:{row['sequence_no']}: violations changed")
                if row["sequence_no"] != expected_sequence:
                    errors.append(f"{current_call}: missing sequence {expected_sequence}")
                if row["prev_hash"] != previous_hash:
                    errors.append(f"{current_call}:{row['sequence_no']}: broken previous hash")
                try:
                    audit_violations = json.loads(row["violations_json"])
                except json.JSONDecodeError:
                    audit_violations = []
                payload = canonical_json({
                    "call_id": current_call,
                    "sequence_no": row["sequence_no"],
                    "interaction_hash": row["interaction_hash"],
                    "rule_version": row["rule_version"],
                    "violations": audit_violations,
                })
                expected_hash = sha256_text(previous_hash + payload)
                if row["curr_hash"] != expected_hash:
                    errors.append(f"{current_call}:{row['sequence_no']}: invalid hash")
                previous_hash = row["curr_hash"]
                expected_sequence = row["sequence_no"] + 1
        return {"valid": not errors, "errors": errors, "entries_checked": len(rows)}

    def pending_events(self, call_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM pending_events WHERE call_id=? ORDER BY sequence_no", (call_id,)
            ).fetchall()
            return [dict(row) for row in rows]

    def list_violations(self, severity: str | None = None, call_id: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            query = "SELECT v.*, i.call_id, i.sequence_no FROM violations v JOIN interactions i ON i.id=v.interaction_id WHERE 1=1"
            params: list[Any] = []
            if severity:
                query += " AND v.severity=?"
                params.append(severity)
            if call_id:
                query += " AND i.call_id=?"
                params.append(call_id)
            query += " ORDER BY v.id"
            return [dict(row) for row in conn.execute(query, params)]

    def list_escalations(self, status: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if status:
                rows = conn.execute("SELECT * FROM escalations WHERE status=? ORDER BY id", (status,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM escalations ORDER BY id").fetchall()
            return [dict(row) for row in rows]

    def review_escalation(self, escalation_id: int, status: str, reviewer: str, rationale: str) -> dict[str, Any]:
        with self._write_lock, self._connect() as conn:
            cursor = conn.execute(
                "UPDATE escalations SET status=?, reviewer=?, rationale=?, decided_at=? WHERE id=?",
                (status, reviewer, rationale, _now(), escalation_id),
            )
            if cursor.rowcount != 1:
                raise KeyError(escalation_id)
            return dict(conn.execute("SELECT * FROM escalations WHERE id=?", (escalation_id,)).fetchone())

    def count_rows(self, table: str) -> int:
        if table not in {"audit_entries", "interactions", "violations", "escalations", "pending_events"}:
            raise ValueError(table)
        with self._connect() as conn:
            return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])

    def raw_execute(self, statement: str) -> None:
        with self._write_lock, self._connect() as conn:
            conn.execute(statement)
            conn.commit()

    @staticmethod
    def _validate_event(event: dict[str, Any]) -> None:
        required = {"call_id", "sequence_no", "turn_type", "transcript_text", "tool_calls", "metadata"}
        missing = required - set(event)
        if missing:
            raise ValueError(f"missing fields: {sorted(missing)}")
        if not isinstance(event["call_id"], str) or not 1 <= len(event["call_id"]) <= 128:
            raise ValueError("call_id must be a non-empty string of at most 128 characters")
        if not isinstance(event["sequence_no"], int) or isinstance(event["sequence_no"], bool) or event["sequence_no"] < 1:
            raise ValueError("sequence_no must be a positive integer")
        if event["transcript_text"] is not None and (
            not isinstance(event["transcript_text"], str) or len(event["transcript_text"]) > 10000
        ):
            raise ValueError("transcript_text must be a string of at most 10000 characters")
        if not isinstance(event["tool_calls"], list) or len(event["tool_calls"]) > 64:
            raise ValueError("tool_calls must contain at most 64 items")
        if not isinstance(event["metadata"], dict):
            raise ValueError("metadata must be an object")
        if "policy_state" in event["metadata"] and not isinstance(event["metadata"]["policy_state"], str):
            raise ValueError("metadata.policy_state must be a string")
        _validate_bounded_json(event["tool_calls"], "tool_calls")
        _validate_bounded_json(event["metadata"], "metadata")

    @staticmethod
    def _response_for_existing(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        violations = conn.execute(
            "SELECT * FROM violations WHERE interaction_id=? ORDER BY id", (row["id"],)
        ).fetchall()
        escalation = conn.execute(
            "SELECT 1 FROM escalations WHERE interaction_id=?", (row["id"],)
        ).fetchone()
        return {"status": "processed", "interaction_id": row["id"], "call_id": row["call_id"],
                "sequence_no": row["sequence_no"], "violations": [dict(v) for v in violations],
                "escalation": bool(escalation), "rule_version": row["rule_version"],
                "processed_sequences": []}

    @staticmethod
    def _buffered_response(row: sqlite3.Row, call: sqlite3.Row) -> dict[str, Any]:
        return {"status": "buffered", "interaction_id": None, "call_id": row["call_id"],
                "sequence_no": row["sequence_no"], "violations": [], "escalation": False,
                "rule_version": None, "processed_sequences": [],
                "expected_sequence": call["expected_sequence"]}

    @staticmethod
    def _gap_for_call(conn: sqlite3.Connection, call_id: str) -> dict[str, Any] | None:
        call = conn.execute("SELECT expected_sequence FROM calls WHERE call_id=?", (call_id,)).fetchone()
        pending = conn.execute(
            "SELECT MIN(sequence_no) AS first_pending FROM pending_events WHERE call_id=? AND state='BUFFERED'",
            (call_id,),
        ).fetchone()
        if not pending["first_pending"] or pending["first_pending"] == call["expected_sequence"]:
            return None
        return {"expected_sequence": call["expected_sequence"], "first_pending": pending["first_pending"]}


def _validate_bounded_json(value: Any, path: str, depth: int = 0, nodes: list[int] | None = None) -> None:
    if nodes is None:
        nodes = [0]
    nodes[0] += 1
    if nodes[0] > 1000:
        raise ValueError(f"{path} contains too many nested values")
    if depth > 8:
        raise ValueError(f"{path} is nested too deeply")
    if isinstance(value, str) and len(value) > 10000:
        raise ValueError(f"{path} contains an oversized string")
    if isinstance(value, dict):
        for key, child in value.items():
            _validate_bounded_json(child, f"{path}.{key}", depth + 1, nodes)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _validate_bounded_json(child, f"{path}[{index}]", depth + 1, nodes)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
