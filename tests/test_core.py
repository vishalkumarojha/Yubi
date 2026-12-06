import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from src.database import AuditStore, ConflictError
from src.engine import RuleEngine


def event(seq=1, **overrides):
    value = {
        "call_id": "call-1",
        "sequence_no": seq,
        "turn_type": "user",
        "transcript_text": "Hello",
        "tool_calls": [],
        "metadata": {},
    }
    value.update(overrides)
    return value


@pytest.fixture
def policy_path():
    return "policies/rules.yaml"


@pytest.fixture
def store(tmp_path, policy_path):
    return AuditStore(tmp_path / "audit.sqlite3", RuleEngine.from_yaml(policy_path))


def test_all_applicable_rules_scan_transcript_and_nested_tool_arguments(store):
    result = store.ingest(event(
        turn_type="agent",
        transcript_text="Use SSN 123-45-6789",
        tool_calls=[{"name": "check", "arguments": {"email": "a@example.com"}}],
    ))
    ids = {item["rule_id"] for item in result["violations"]}
    assert {"PII_SSN", "PII_EMAIL"} <= ids
    assert result["escalation"] is True


def test_contextual_disclosure_only_applies_to_triggering_agent_action(store):
    ordinary = store.ingest(event(turn_type="agent", transcript_text="Here is your balance"))
    assert ordinary["violations"] == []
    assert ordinary["escalation"] is False

    recommendation = store.ingest(event(
        seq=1,
        call_id="call-2",
        turn_type="agent",
        transcript_text="This investment is suitable for you.",
        metadata={"action": "investment_recommendation"},
    ))
    assert {v["rule_id"] for v in recommendation["violations"]} == {
        "REQUIRED_INVESTMENT_DISCLOSURE"
    }


def test_out_of_order_events_are_buffered_then_processed_contiguously(store):
    third = store.ingest(event(3, transcript_text="third"))
    assert third["status"] == "buffered"
    assert third["processed_sequences"] == []

    first = store.ingest(event(1, transcript_text="first"))
    assert first["status"] == "processed"
    assert first["processed_sequences"] == [1]

    second = store.ingest(event(2, transcript_text="second"))
    assert second["processed_sequences"] == [2, 3]
    assert [row["sequence_no"] for row in store.audit_trail("call-1")["entries"]] == [1, 2, 3]
    assert store.verify_audit("call-1")["valid"] is True


def test_permanently_missing_sequence_is_explicitly_failed_on_finalize(store):
    store.ingest(event(3, transcript_text="gap three"))
    store.ingest(event(5, transcript_text="gap five"))
    result = store.finalize_call("call-1")
    assert result["status"] == "failed_gap"
    assert result["missing_sequences"] == [1, 2, 4]
    repeated = store.finalize_call("call-1")
    assert repeated["status"] == "failed_gap"
    assert repeated["missing_sequences"] == [1, 2, 4]
    pending = store.pending_events("call-1")
    assert {row["state"] for row in pending} == {"FAILED_GAP"}
    retry = store.ingest(event(3, transcript_text="gap three"))
    assert retry["status"] == "failed_gap"


def test_in_memory_store_keeps_schema_across_connections(tmp_path, policy_path):
    store = AuditStore(":memory:", RuleEngine.from_yaml(policy_path))
    result = store.ingest(event(transcript_text="memory"))
    assert result["status"] == "processed"
    assert store.verify_audit("call-1")["valid"] is True


def test_invalid_policy_state_is_rejected_instead_of_crashing(store):
    with pytest.raises(ValueError, match="metadata"):
        store.ingest(event(metadata={"policy_state": ["unsupported"]}))


def test_duplicate_payload_is_idempotent_under_concurrent_submissions(store):
    payload = event(transcript_text="same event")
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(store.ingest, [payload] * 32))
    assert {r["status"] for r in results} == {"processed"}
    assert len(store.audit_trail("call-1")["entries"]) == 1
    assert store.count_rows("audit_entries") == 1


def test_same_sequence_with_different_content_is_conflict(store):
    store.ingest(event(1, transcript_text="original"))
    with pytest.raises(ConflictError):
        store.ingest(event(1, transcript_text="different"))


def test_audit_records_are_protected_and_corruption_is_detected(store):
    store.ingest(event(transcript_text="audit me"))
    with pytest.raises(sqlite3.IntegrityError):
        store.raw_execute("UPDATE audit_entries SET call_id='tampered' WHERE id=1")
    with pytest.raises(sqlite3.IntegrityError):
        store.raw_execute("DELETE FROM audit_entries WHERE id=1")

    store.raw_execute("DROP TRIGGER audit_entries_no_update")
    store.raw_execute("UPDATE audit_entries SET curr_hash='0' WHERE id=1")
    assert store.verify_audit("call-1")["valid"] is False


def test_interactions_and_violations_are_append_only_and_verified(store):
    store.ingest(event(transcript_text="SSN 123-45-6789"))
    with pytest.raises(sqlite3.IntegrityError):
        store.raw_execute("UPDATE interactions SET payload_json='{}' WHERE id=1")
    with pytest.raises(sqlite3.IntegrityError):
        store.raw_execute("DELETE FROM violations WHERE id=1")
    store.raw_execute("DROP TRIGGER interactions_no_update")
    store.raw_execute("UPDATE interactions SET payload_json='{}' WHERE id=1")
    assert store.verify_audit("call-1")["valid"] is False


def test_audit_verifier_detects_missing_last_record(store):
    store.ingest(event(transcript_text="first"))
    store.ingest(event(2, transcript_text="second"))
    store.raw_execute("DROP TRIGGER audit_entries_no_delete")
    store.raw_execute("DELETE FROM audit_entries WHERE sequence_no=2")
    verification = store.verify_audit("call-1")
    assert verification["valid"] is False
    assert any("expected 2" in error for error in verification["errors"])


def test_unknown_high_risk_state_escalates_but_unmatched_turn_does_not(store):
    unmatched = store.ingest(event(transcript_text="Thanks"))
    assert unmatched["escalation"] is False
    unknown = store.ingest(event(
        call_id="call-unknown",
        metadata={"policy_state": "unsupported"},
    ))
    assert unknown["escalation"] is True
    assert unknown["violations"][0]["rule_id"] == "UNKNOWN_HIGH_RISK_STATE"


def test_denied_tool_is_evaluated_as_a_pre_action_violation(store):
    result = store.preflight(event(
        turn_type="tool",
        tool_calls=[{"name": "transfer_funds", "arguments": {"amount": 10}}],
    ))
    assert result["allowed"] is False
    assert result["violations"][0]["rule_id"] == "TOOL_DENIED_TRANSFER"
