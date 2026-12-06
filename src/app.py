from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from .database import AuditStore, ConflictError
from .engine import RuleEngine


class ToolCall(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    arguments: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] | None = None


class InteractionInput(BaseModel):
    call_id: str = Field(min_length=1, max_length=128)
    sequence_no: int = Field(ge=1)
    turn_type: str = Field(pattern="^(user|agent|tool|system)$")
    transcript_text: str | None = Field(default=None, max_length=10000)
    tool_calls: list[ToolCall] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ReviewInput(BaseModel):
    status: str = Field(pattern="^(REVIEWED|DISMISSED|CONFIRMED)$")
    reviewer: str = Field(min_length=1, max_length=128)
    rationale: str = Field(min_length=1, max_length=2000)


def create_app(db_path: str | Path = "data/voice_audit.sqlite3", policy_path: str | Path = "policies/rules.yaml") -> FastAPI:
    engine = RuleEngine.from_yaml(policy_path)
    store = AuditStore(db_path, engine)
    app = FastAPI(title="Voice Audit Framework", version="0.1.0")
    app.state.store = store

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "rule_version": engine.version, "llm_enabled": False,
                "database_writer_model": "single-process"}

    @app.post("/interactions")
    def ingest(interaction: InteractionInput) -> dict[str, Any]:
        try:
            return store.ingest(interaction.model_dump(mode="json"))
        except ConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/interactions/preflight")
    def preflight(interaction: InteractionInput) -> dict[str, Any]:
        try:
            return store.preflight(interaction.model_dump(mode="json"))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/calls/{call_id}/finalize")
    def finalize(call_id: str) -> dict[str, Any]:
        try:
            return store.finalize_call(call_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"unknown call: {call_id}") from exc

    @app.get("/pending/{call_id}")
    def pending(call_id: str) -> list[dict[str, Any]]:
        return store.pending_events(call_id)

    @app.get("/audit-trail/{call_id}")
    def audit(call_id: str) -> dict[str, Any]:
        return store.audit_trail(call_id)

    @app.get("/audit/verify")
    def verify(call_id: str | None = None) -> dict[str, Any]:
        return store.verify_audit(call_id)

    @app.get("/violations")
    def violations(severity: str | None = Query(default=None), call_id: str | None = Query(default=None)) -> list[dict[str, Any]]:
        return store.list_violations(severity, call_id)

    @app.get("/escalations")
    def escalations(status: str | None = Query(default=None)) -> list[dict[str, Any]]:
        return store.list_escalations(status)

    @app.post("/escalations/{escalation_id}/review")
    def review(escalation_id: int, review_input: ReviewInput) -> dict[str, Any]:
        try:
            return store.review_escalation(
                escalation_id, review_input.status, review_input.reviewer, review_input.rationale
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="unknown escalation") from exc

    return app


app = create_app(
    os.getenv("DATABASE_URL", "data/voice_audit.sqlite3"),
    os.getenv("POLICY_PATH", "policies/rules.yaml"),
)
