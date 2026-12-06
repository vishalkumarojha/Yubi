import asyncio

import httpx
import pytest

from src.app import create_app


def payload(call_id="api-call", sequence_no=1, **extra):
    value = {
        "call_id": call_id,
        "sequence_no": sequence_no,
        "turn_type": "user",
        "transcript_text": "hello",
        "tool_calls": [],
        "metadata": {},
    }
    value.update(extra)
    return value


@pytest.fixture
def app(tmp_path):
    return create_app(tmp_path / "api.sqlite3", "policies/rules.yaml")


@pytest.mark.asyncio
async def test_api_buffers_and_drains_out_of_order_events(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/interactions", json=payload(sequence_no=3))
        assert response.status_code == 200
        assert response.json()["status"] == "buffered"
        await client.post("/interactions", json=payload(sequence_no=1))
        response = await client.post("/interactions", json=payload(sequence_no=2))
        assert response.json()["processed_sequences"] == [2, 3]

        audit = await client.get("/audit-trail/api-call")
        assert audit.status_code == 200
        body = audit.json()
        assert body["verification"]["valid"] is True
        assert [entry["sequence_no"] for entry in body["entries"]] == [1, 2, 3]


@pytest.mark.asyncio
async def test_api_preflight_blocks_denied_tool_without_persisting(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/interactions/preflight", json=payload(
            turn_type="tool",
            tool_calls=[{"name": "wire_money", "arguments": {"amount": 100}}],
        ))
        assert response.status_code == 200
        assert response.json()["allowed"] is False
        assert (await client.get("/audit-trail/api-call" )).json()["entries"] == []


@pytest.mark.asyncio
async def test_api_finalize_marks_missing_event_explicitly(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        await client.post("/interactions", json=payload(call_id="gap", sequence_no=3))
        response = await client.post("/calls/gap/finalize")
        assert response.json()["status"] == "failed_gap"
        assert response.json()["missing_sequences"] == [1, 2]


@pytest.mark.asyncio
async def test_api_concurrent_duplicate_requests_are_idempotent(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        responses = await asyncio.gather(*[
            client.post("/interactions", json=payload(call_id="dupe", sequence_no=1))
            for _ in range(16)
        ])
        assert all(response.status_code == 200 for response in responses)
        audit = await client.get("/audit-trail/dupe")
        assert len(audit.json()["entries"]) == 1
        assert audit.json()["verification"]["valid"] is True


@pytest.mark.asyncio
async def test_api_health_and_review_endpoints(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        health = await client.get("/health")
        assert health.status_code == 200
        await client.post("/interactions", json=payload(
            call_id="review", turn_type="agent", transcript_text="SSN 123-45-6789"
        ))
        escalation = (await client.get("/escalations")).json()[0]
        reviewed = await client.post(f"/escalations/{escalation['id']}/review", json={
            "status": "CONFIRMED", "reviewer": "tester", "rationale": "verified"
        })
        assert reviewed.status_code == 200
        assert reviewed.json()["status"] == "CONFIRMED"
