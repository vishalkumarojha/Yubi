# API notes

`POST /interactions` accepts:

```json
{
  "call_id": "call-1",
  "sequence_no": 1,
  "turn_type": "agent",
  "transcript_text": "...",
  "tool_calls": [{"name": "check_balance", "arguments": {}}],
  "metadata": {"action": "investment_recommendation"}
}
```

A processed response contains the interaction id, violations, escalation flag, and processed sequence list. A response with `status=buffered` is durable but not successful processing; it includes the expected sequence and may include a gap description. `POST /calls/{call_id}/finalize` is the explicit timeout/finalization policy.

`POST /interactions/preflight` uses the same rules without persistence and returns `allowed=false` for a critical denied tool. `/audit-trail/{call_id}` includes the full chain and verification result. `/audit/verify` can verify one call or all calls. Review decisions are written only to escalation rows, never to audit rows.
