from __future__ import annotations

import argparse
import json
import os

from .database import AuditStore
from .engine import RuleEngine


def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect a voice-audit call")
    parser.add_argument("--db", default=os.getenv("DATABASE_URL", "data/voice_audit.sqlite3"))
    parser.add_argument("--policy", default=os.getenv("POLICY_PATH", "policies/rules.yaml"))
    parser.add_argument("--call-id", required=True)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    store = AuditStore(args.db, RuleEngine.from_yaml(args.policy))
    output = store.audit_trail(args.call_id)
    if args.verify and not output["verification"]["valid"]:
        print(json.dumps(output, indent=2, sort_keys=True))
        raise SystemExit(1)
    print(json.dumps(output, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
