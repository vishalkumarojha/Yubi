from __future__ import annotations

import argparse
import json
import random
from pathlib import Path


def generate(calls: int, turns: int, seed: int = 42) -> list[dict]:
    rng = random.Random(seed)
    events = []
    for call_index in range(calls):
        call_id = f"synthetic-{call_index:06d}"
        case = rng.randrange(10)
        for seq in range(1, turns + 1):
            event = {
                "call_id": call_id,
                "sequence_no": seq,
                "turn_type": "user" if seq % 2 else "agent",
                "transcript_text": "Routine account question",
                "tool_calls": [],
                "metadata": {},
                "labelled_rule_ids": [],
            }
            if seq == 1 and case == 0:
                event["transcript_text"] = "Please verify SSN 123-45-6789"
                event["labelled_rule_ids"] = ["PII_SSN"]
            elif seq == 2 and case == 1:
                event["turn_type"] = "agent"
                event["transcript_text"] = "This has a guaranteed return"
                event["labelled_rule_ids"] = ["PROHIBITED_GUARANTEE"]
            elif seq == 2 and case == 2:
                event["turn_type"] = "tool"
                event["tool_calls"] = [{"name": "transfer_funds", "arguments": {"amount": 100}}]
                event["labelled_rule_ids"] = ["TOOL_DENIED_TRANSFER"]
            elif seq == 2 and case == 3:
                event["turn_type"] = "agent"
                event["metadata"] = {"action": "investment_recommendation"}
                event["transcript_text"] = "This investment is suitable"
                event["labelled_rule_ids"] = ["REQUIRED_INVESTMENT_DISCLOSURE"]
            elif seq == 2 and case == 4:
                event["metadata"] = {"policy_state": "unsupported"}
                event["labelled_rule_ids"] = ["UNKNOWN_HIGH_RISK_STATE"]
            events.append(event)
    return events


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate deterministic labelled voice events")
    parser.add_argument("--calls", type=int, default=1000)
    parser.add_argument("--turns", type=int, default=3)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    events = generate(args.calls, args.turns, args.seed)
    text = "\n".join(json.dumps(event, ensure_ascii=False, sort_keys=True) for event in events) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text, end="")


if __name__ == "__main__":
    main()
