"""Exercise the published action, its provider bindings and the shared route decisions."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / "actions/ci-merge-flow"
STEP = yaml.safe_load((ACTION / "action.yml").read_text())["runs"]["steps"][0]
SPEC = importlib.util.spec_from_file_location("merge_flow", ACTION / "scripts/check_merge_flow.py")
GUARD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(GUARD)
SITE = "ForgingAlpha/site"
SOURCE_ID = "1137664016"
CONSUMER_ID = "960093720"
HEAD = "1" * 40
BASE = "2" * 40


class MergeFlowBehaviorTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.action = self.root / "actions/ci-merge-flow"
        shutil.copytree(ACTION, self.action)
        verifier = self.root / "actions/security-patch/scripts/security_patch.py"
        verifier.parent.mkdir(parents=True)
        verifier.write_text("""import json, os, sys
from pathlib import Path
Path('verifier.json').write_text(json.dumps(sys.argv[1:]))
sys.exit(int(os.environ['VERIFIER_STATUS']))
""")
        gh = self.root / "gh"
        gh.write_text("""#!/usr/bin/env python3
import json, sys
from pathlib import Path
assert sys.argv[1] == 'api'
path = sys.argv[2]
with Path('queries').open('a') as handle: print(path, file=handle)
result = json.loads(Path('api.json').read_text()).get(path)
if not result: sys.exit(1)
print(json.dumps(result))
""")
        gh.chmod(0o755)

    def run_action(self, route="direct", target="main", head="dev", repo=SITE, repo_id=CONSUMER_ID,
                   source=None, source_id=None, changes=(), mutate=None, verifier=1, emergency_main=()):
        source = source if source is not None else repo
        source_id = source_id if source_id is not None else repo_id
        context = {"github.token": "fixture-token", "github.event.pull_request.number": "7"}
        for side, ref, name, rid, sha in (("base", target, repo, repo_id, BASE),
                                           ("head", head, source, source_id, HEAD)):
            for key, value in (("ref", ref), ("repo.full_name", name), ("repo.id", rid), ("sha", sha)):
                context[f"github.event.pull_request.{side}.{key}"] = value
        env = {k: context[v.removeprefix("${{ ").removesuffix(" }}")] for k, v in STEP["env"].items()}
        env.update(GITHUB_ACTION_PATH=str(self.action), GITHUB_REPOSITORY=repo, GITHUB_REPOSITORY_ID=repo_id,
                   PATH=f"{self.root}:{os.environ['PATH']}", VERIFIER_STATUS=str(verifier))
        env.update(changes)
        assignments = {k: [] for k in GUARD.ROUTES}
        assignments["emergency-main"] = list(emergency_main)
        if route:
            assignments[route] = [int(repo_id)]
        (self.action / "routes.json").write_text(json.dumps(assignments))
        live = {side: {"repo": {"full_name": name, "id": int(rid)}, "ref": ref, "sha": sha}
                for side, name, rid, ref, sha in (("base", repo, repo_id, target, BASE),
                                                   ("head", source, source_id, head, HEAD))}
        live.update(state="open", number=7, user={"login": "forgingalpha-agent-credential[bot]", "type": "Bot",
                                                  "id": 301467149})
        prefix = "repos/" + repo
        rows = {f"{prefix}/pulls/7": live}
        for ref, sha in ((target, BASE), (head, HEAD), ("dev", HEAD)):
            rows[f"{prefix}/branches/{ref}"] = {"name": ref, "protected": True, "commit": {"sha": sha}}
        if mutate:
            mutate(rows)
        (self.root / "api.json").write_text(json.dumps(rows))
        for name in ("queries", "verifier.json"):
            (self.root / name).unlink(missing_ok=True)
        result = subprocess.run(["bash", "-c", STEP["run"]], env=env, cwd=self.root, capture_output=True,
                                text=True, timeout=6)
        proof = self.root / "verifier.json"
        return result, json.loads(proof.read_text()) if proof.exists() else []

    def expect(self, allowed, **case):
        result, proof = self.run_action(**case)
        self.assertEqual(result.returncode == 0, allowed, result.stdout + result.stderr)
        return proof

    def test_tasks_and_ordinary_releases(self):
        self.expect(True)
        self.expect(False, route="staged", head="staging")
        for route in ("direct", "staged", "development"):
            self.expect(True, route=route, target="dev", head="feature/go", source="contributor/site", source_id="45")
            for head in GUARD.PERSISTENT:
                with self.subTest(route=route, head=head):
                    self.expect(False, route=route, target="dev", head=head)
        self.expect(False, route="development", target="main")
        self.expect(False, route="development", target="staging")
        self.expect(False, route="direct", target="staging")
        self.expect(False, route="staged", head="dev", target="main", verifier=0)
        self.expect(False, route="staged", head="dev", target="staging", verifier=0)
        # Source equality alone does not authorize occupancy or repair of staging.
        self.expect(False, route="staged", head="release/verified-snapshot", target="staging")
        self.expect(False, route=None)
        self.expect(False, route="direct", target="anything", head="task")

    def test_promotion_binds_live_repository_refs_and_protected_tips(self):
        pr = f"repos/{SITE}/pulls/7"
        for change in (lambda r: r[pr]["head"].update(ref="other"),
                       lambda r: r[pr]["head"]["repo"].update(id=41),
                       lambda r: r[pr]["base"].update(sha=HEAD),
                       lambda r: r[pr].update(state="closed"),
                       lambda r: r[f"repos/{SITE}/branches/dev"].update(protected=False),
                       lambda r: r[f"repos/{SITE}/branches/main"]["commit"].update(sha=HEAD)):
            with self.subTest(change=change):
                self.expect(False, mutate=change)
        self.expect(False, source="contributor/site", source_id="22")
        self.expect(False, source="contributor/site", source_id=CONSUMER_ID)
        self.expect(False, source=SITE, source_id="22")

    def test_hotfix_binds_live_author_open_pr_and_protected_main(self):
        pr = f"repos/{SITE}/pulls/7"
        main = f"repos/{SITE}/branches/main"
        enrolled = [int(CONSUMER_ID)]
        for route in ("direct", "staged"):
            for head in ("hotfix/x", "revert/x", "hotfix/INC-42/v1.2_fix"):
                with self.subTest(route=route, head=head):
                    self.assertEqual(self.expect(True, route=route, head=head, emergency_main=enrolled), [])
                    self.assertEqual((self.root / "queries").read_text().splitlines(), [pr, main])
            for change in (lambda rows: rows[pr].pop("user"),
                           lambda rows: rows[pr].update(user={"login": "human", "type": "User", "id": 42}),
                           lambda rows: rows[pr]["user"].update(id=42),
                           lambda rows: rows[pr]["user"].update(login="other[bot]"),
                           lambda rows: rows[pr]["user"].update(type="User"),
                           lambda rows: rows[pr]["head"].update(sha=BASE),
                           lambda rows: rows[pr].update(state="closed"),
                           lambda rows: rows[main]["commit"].update(sha=HEAD),
                           lambda rows: rows[main].update(protected=False)):
                with self.subTest(route=route, change=change):
                    self.expect(False, route=route, head="hotfix/x", mutate=change, emergency_main=enrolled)
            self.expect(False, route=route, head="hotfix/x", source="fork/site", source_id="45", verifier=0,
                        emergency_main=enrolled)

    def test_hotfix_names_and_development_targets(self):
        for route in ("direct", "staged"):
            with self.subTest(route=route, target="staging"):
                self.assertEqual(self.expect(False, route=route, target="staging", head="hotfix/x", verifier=0,
                                             emergency_main=[int(CONSUMER_ID)]), [])
            with self.assertRaisesRegex(ValueError, "assigned release route"):
                GUARD.operation(route, "main", "main", True)
            for head in ("feature/x", "hotfix", "hotfix/", "revert//x", "hotfix/x/", "Hotfix/x", "revert/x+y"):
                with self.subTest(route=route, head=head):
                    self.assertEqual(GUARD.operation(route, "main", head, True, emergency_allowed=True),
                                     "verify-projection")
        for route in ("direct", "staged", "development"):
            for head in ("hotfix/x", "backmerge/x"):
                self.assertEqual(GUARD.operation(route, "dev", head, True), "task")
            with self.assertRaisesRegex(ValueError, "nonpersistent"):
                GUARD.operation(route, "dev", "main", True)
        with self.assertRaisesRegex(ValueError, "production route has not been activated"):
            GUARD.operation("development", "main", "hotfix/x", True)
        self.assertEqual(GUARD.operation("main-only", "main", "hotfix/x", True), "task")

    def test_native_dependabot_pr_follows_the_adopted_route(self):
        head = "dependabot/npm_and_yarn/example-2"
        for route in ("development", "direct", "staged"):
            with self.subTest(route=route):
                result, proof = self.run_action(route=route, target="main", head=head, verifier=0)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Apply the fix in a PR against dev", result.stderr)
                self.assertEqual(proof, [])
                self.expect(True, route=route, target="dev", head=head)
        self.expect(True, route="main-only", target="main", head=head)

    def test_security_projection_uses_exact_existing_verifier(self):
        expected = ["verify-ci-admission", "--repository", SITE, "--pull-request", "7", "--target-branch", "main"]
        for route in ("direct", "staged"):
            for head in ("task", "hotfix/x", "revert/x"):
                with self.subTest(route=route, head=head):
                    self.assertEqual(self.expect(True, route=route, head=head, verifier=0), expected)
                    self.assertEqual(self.expect(False, route=route, head=head, verifier=1), expected)
        self.assertFalse(self.expect(False, target="staging", head="task", verifier=0))

    def test_emergency_enrollment_is_per_repository_and_limited_to_release_routes(self):
        catalog = {"main-only": [1], "development": [2], "direct": [3, 4], "staged": [5], "emergency-main": [3, 5]}
        route_file = self.action / "routes.json"
        route_file.write_text(json.dumps(catalog))
        with patch.object(GUARD, "ACTION", self.action):
            for identity, expected in ((3, "hotfix"), (4, "verify-projection"), (5, "hotfix")):
                self.assertEqual(GUARD.admission(identity, "main", "revert/site", True)[1], expected)
            for invalid in ([1], [2], [99], [3, 3], [True], ["3"], {"3": True}, None):
                route_file.write_text(json.dumps(catalog | {"emergency-main": invalid}))
                with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "invalid emergency-main"):
                    GUARD.admission(3, "main", "hotfix/site", True)

    def test_main_only_source_identity_and_branch(self):
        subject = dict(route="main-only", repo="ForgingAlpha/.github", repo_id=SOURCE_ID)
        self.expect(True, **subject, head="feature/change")
        self.expect(True, **subject, head="feature/change", source="contributor/.github", source_id="22")
        for ref in ("main", "dev", "staging", "bad..ref", "bad ref"):
            self.expect(False, **subject, head=ref)
        for target in ("dev", "staging"):
            self.expect(False, **subject, target=target, head="feature")
        for key in ("BASE_REPOSITORY", "BASE_REPOSITORY_ID", "GITHUB_REPOSITORY", "GITHUB_REPOSITORY_ID"):
            self.expect(False, **subject, head="task", changes={key: "wrong"})
        for name, rid in (("ForgingAlpha/.github", "99"), ("contributor/x", SOURCE_ID), ("owner/..", "22")):
            self.expect(False, **subject, head="task", source=name, source_id=rid)
        for ref in ("task/$(touch${IFS}SENTINEL)", "task/`touch${IFS}SENTINEL`"):
            self.expect(True, **subject, head=ref)
            self.assertFalse((self.root / "SENTINEL").exists())

    def test_published_assignments_and_dispatch(self):
        self.assertEqual(json.loads((ACTION / "routes.json").read_bytes())["emergency-main"], [])
        self.assertEqual(GUARD.assigned_route(1137664016), "main-only")
        self.assertEqual(GUARD.assigned_route(960093720), "direct")
        for identity in (1459389966, 1459393022):
            self.assertEqual(GUARD.assigned_route(identity), "development")
        with self.assertRaises(ValueError):
            GUARD.assigned_route(99)
        self.assertEqual(STEP["if"], "${{ github.event_name == 'pull_request' }}")
        self.assertNotIn("inputs", yaml.safe_load((ACTION / "action.yml").read_bytes()))
