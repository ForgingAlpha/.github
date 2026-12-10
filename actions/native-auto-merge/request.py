"""Refuse native merge requests and retain the read-only ruleset snapshot command."""

import argparse
import json
import os
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eligibility import security
from enrollment import require
from protection import effective_rules, snapshot


def main():
    parser = argparse.ArgumentParser()
    operations = parser.add_subparsers(dest="operation", required=True)
    operations.add_parser("assess")
    operations.add_parser("request")
    inspect = operations.add_parser("ruleset-snapshot", help="read the visible ruleset fingerprint for owner qualification")
    inspect.add_argument("repository")
    inspect.add_argument("branch", choices=("main", "dev"))
    args = parser.parse_args()
    mode = args.operation
    if mode == "ruleset-snapshot":
        require(re.fullmatch(r"ForgingAlpha/[A-Za-z0-9_.-]+", args.repository), "unexpected repository")
        api = security.GhApi()
        rows = effective_rules(api, args.repository, args.branch)
        digest, newest = snapshot(api, args.repository, args.branch, rows)
        print(json.dumps({"sha256": digest, "latest_ruleset_update": newest.isoformat(),
                          "ruleset_ids": sorted({r["ruleset_id"] for r in rows})}))
        return
    require(mode != "request", "GitHub native auto-merge is disabled on all branches")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        print("eligible=false", file=out)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
        sys.exit(f"Native auto-merge request stopped: {exc}")
