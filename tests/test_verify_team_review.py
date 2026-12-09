"""Exercise the reusable metadata job with its CLI, source checkout and bounded HTTP fixtures."""

from contextlib import redirect_stdout
import copy
import io
import json
import os
from pathlib import Path
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ".github/workflows/verify-team-review.yml"
NAME, ID = "ForgingAlpha/turnkeyleads-site", 960093720
REPO = {"full_name": NAME, "id": ID}
BASE, HEAD, MERGE = ("a" * 40, "b" * 40, "c" * 40)
TOKEN = "fixture-local-read-only"
RULE = {"type": "pull_request", "ruleset_id": 25795345, "ruleset_source_type": "Organization",
        "ruleset_source": "ForgingAlpha", "parameters": {
            "required_approving_review_count": 1, "dismiss_stale_reviews_on_push": True,
            "required_reviewers": [{"reviewer": {"type": "Team", "id": 20299307}, "minimum_approvals": 1,
                                    "file_patterns": ["*"]}]}}


class TeamReviewTests(unittest.TestCase):
    def setUp(self):
        self.job = yaml.safe_load((ROOT / WORKFLOW).read_text())
        self.workspace = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bind, self.checkout, self.check = self.job["jobs"]["verify"]["steps"]
        self.source = self.workspace / self.checkout["with"]["path"]
        command = shlex.split(self.check["run"])
        self.assertEqual(command[:3], ["python3", "-I", "-B"])
        self.entry = self.workspace / command[3]
        scripts = "actions/ci-org-baseline/scripts/"
        files = [self.entry.relative_to(self.source), scripts + "baseline.py", scripts + "first_definition.py",
                 "actions/ci-alphaapps-policy/scripts/validate_product_lifecycle_baseline.py"]
        for relative in files:
            dest = self.source / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, dest)
        for args in (["init", "-q"], ["add", "."], ["-c", "user.name=CI", "-c", "user.email=ci@example.invalid",
                                                   "commit", "-qm", "fixture checking source"]):
            subprocess.run(["git", *args], cwd=self.source, check=True, capture_output=True)
        self.sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.source, text=True).strip()
        self.set_repository(REPO)
        self.links = {}
        self.calls = []

    def set_repository(self, repo):
        self.pr = {"number": 42, "state": "open", "merge_commit_sha": MERGE,
                   "base": {"repo": repo.copy(), "ref": "dev", "sha": BASE},
                   "head": {"repo": repo.copy(), "ref": "task/example", "sha": HEAD}}
        self.event = {"repository": repo.copy(), "number": 42, "pull_request": self.pr}
        self.env = {"GITHUB_SERVER_URL": "https://github.com", "GITHUB_API_URL": "https://api.github.com",
                    "GITHUB_REPOSITORY": repo["full_name"], "GITHUB_REPOSITORY_ID": str(repo["id"]), "GITHUB_EVENT_NAME": "pull_request",
                    "GITHUB_EVENT_PATH": str(self.workspace / "event.json"), "GITHUB_REF": "refs/pull/42/merge",
                    "GITHUB_SHA": MERGE, "GITHUB_BASE_REF": "dev", "GITHUB_HEAD_REF": "task/example",
                    "DEFINING_SHA": self.sha, "GITHUB_TOKEN": TOKEN}
        self.prefix = "/repos/" + repo["full_name"]
        self.rules_path = self.prefix + "/rules/branches/dev?per_page=100&page=1"
        self.merge_path = self.prefix + "/git/commits/" + MERGE
        self.merge = {"sha": MERGE, "parents": [{"sha": BASE}, {"sha": HEAD}]}
        self.rule = copy.deepcopy(RULE)
        self.live_pr = copy.deepcopy(self.pr)
        self.branch = {"name": "dev", "protected": True, "commit": {"sha": BASE}}
        self.responses = {self.prefix: repo.copy(), self.prefix + "/pulls/42": self.live_pr,
                          self.prefix + "/branches/dev": self.branch, self.merge_path: self.merge, self.rules_path: [self.rule]}
        self.enrolled = self.review_ruleset(42, "dev-human-review-enrolled",
                                            [{"actor_type": "Integration", "actor_id": 2740, "bypass_mode": "pull_request"}])
        self.review_ruleset(43, "thread-resolution", [])
        self.other = self.review_ruleset(44, "dev-human-review-other", [])

    def review_ruleset(self, identity, name, actors):
        detail = {"id": identity, "source_type": "Organization", "source": "ForgingAlpha", "target": "branch",
                  "enforcement": "active", "name": name, "bypass_actors": actors,
                  "conditions": {"ref_name": {"include": ["refs/heads/dev"], "exclude": []}}}
        self.responses[f"{self.prefix}/rulesets/{identity}?includes_parents=true"] = detail
        return detail

    def open_response(self, request, timeout):
        url = urlsplit(request.full_url)
        self.assertEqual((url.scheme, url.netloc, request.get_method()), ("https", "api.github.com", "GET"))
        self.assertEqual(request.get_header("Authorization"), "Bearer " + TOKEN)
        path = url.path + ("?" + url.query if url.query else "")
        self.calls.append(path)
        value = self.responses[path]
        if isinstance(value, Exception):
            raise value
        response = io.BytesIO(json.dumps(value).encode())
        response.headers = {"Link": self.links.get(path, "")}
        return response

    def run_entry(self, entry=None, args=()):
        # Patch only the HTTP transport. Execute the workflow entry as __main__,
        # including its isolated source checks, JSON parsing, pagination and exit handling.
        Path(self.env["GITHUB_EVENT_PATH"]).write_text(json.dumps(self.event))
        with patch.dict(os.environ, self.env, clear=True), patch("urllib.request.OpenerDirector.open", self.open_response), \
                patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules), redirect_stdout(io.StringIO()) as output:
            sys.modules.pop("baseline", None)
            sys.modules.pop("verify_team_review", None)
            with patch.object(sys, "argv", [str(entry or self.entry), *args]):
                runpy.run_path(str(entry or self.entry), run_name="__main__")
        result = output.getvalue()
        self.assertNotIn(TOKEN, result)
        return json.loads(result)

    def refused(self):
        with self.assertRaises(SystemExit) as error:
            self.run_entry()
        diagnostic = str(error.exception)
        self.assertRegex(diagnostic, r"^WHAT: [^\n]+\nWHY: [^\n]+\nHOW: [^\n]+$")
        self.assertIn("existing read access", diagnostic)
        self.assertNotIn(TOKEN, diagnostic)

    def test_workflow_binding_and_isolation(self):
        self.assertEqual(self.job["on"], {"workflow_call": None, "pull_request": {"branches-ignore": ["**"]}})
        self.assertEqual(self.job["permissions"], {"contents": "read", "pull-requests": "read"})
        self.assertEqual(list(self.job["jobs"]), ["verify"])
        job = self.job["jobs"]["verify"]
        self.assertEqual(job["runs-on"], "ubuntu-latest")
        self.assertNotIn("if", job)
        self.assertNotIn("continue-on-error", job)
        self.assertEqual(self.bind["env"], {"JOB_CONTEXT": "${{ toJSON(job) }}"})
        self.assertEqual(self.checkout["with"], {"repository": "ForgingAlpha/.github", "ref": "${{ steps.source.outputs.sha }}",
                                                "path": "team-rule-source", "persist-credentials": False})
        self.assertEqual(self.check["env"], {"DEFINING_SHA": "${{ steps.source.outputs.sha }}", "GITHUB_TOKEN": "${{ github.token }}"})
        out = self.workspace / "output"
        context = {"workflow_sha": self.sha, "workflow_repository": "ForgingAlpha/.github",
                   "workflow_ref": "ForgingAlpha/.github/" + WORKFLOW + "@refs/heads/main"}
        for change, ok in (({}, True), ({"workflow_repository": NAME}, False),
                           ({"workflow_ref": context["workflow_ref"].replace("main", "task")}, False),
                           ({"workflow_ref": context["workflow_ref"].replace("verify-team-review", "other")}, False),
                           ({"workflow_sha": "main"}, False)):
            out.write_text("")
            result = subprocess.run(["bash", "-e", "-c", self.bind["run"]], cwd=self.workspace, capture_output=True,
                                    env={"JOB_CONTEXT": json.dumps({**context, **change}), "GITHUB_OUTPUT": str(out)})
            self.assertEqual(result.returncode == 0, ok)
            if not ok:
                self.assertRegex(result.stderr.decode(), r"^WHAT: [^\n]+\nWHY: [^\n]+\nHOW: [^\n]+$")
                self.assertIn(b"verify-team-review.yml@main", result.stderr)
            self.assertEqual(out.read_text(), f"sha={self.sha}\n" if ok else "")
        malformed = subprocess.run(["bash", "-e", "-c", self.bind["run"]], capture_output=True,
                                   env={"JOB_CONTEXT": TOKEN, "GITHUB_OUTPUT": str(out)})
        self.assertNotEqual(malformed.returncode, 0)
        self.assertIn(b"HOW: Call ForgingAlpha/.github/", malformed.stderr)
        self.assertNotIn(TOKEN.encode(), malformed.stderr)

    def test_pr_and_fork_metadata_only_with_additive_paginated_rules(self):
        self.responses[self.rules_path] = [{"type": "deletion", "ruleset_id": 7}]
        second = self.rules_path[:-1] + "2"
        self.links[self.rules_path] = f'<https://api.github.com{second}>; rel="next"'
        self.responses[second] = [self.rule]
        for source in (REPO, {"full_name": "contributor/example", "id": 111}):
            with self.subTest(source=source):
                self.pr["head"]["repo"] = self.live_pr["head"]["repo"] = source
                self.calls.clear()
                result = self.run_entry()
                self.assertEqual(result["pull_request"], {"number": 42, "event_base": BASE, "base": BASE, "head": HEAD, "merge": MERGE,
                                 "head_repository": source["full_name"], "head_repository_id": source["id"]})
                self.assertEqual(result["source_sha"], self.sha)
                self.assertEqual(self.calls, [self.prefix, self.prefix + "/pulls/42", self.merge_path, self.prefix + "/branches/dev",
                                              self.rules_path, second])

    def test_current_run_merge_with_older_event_snapshot(self):
        old_base = "d" * 40
        self.pr["base"]["sha"] = old_base
        for old_merge in (None, "e" * 40):
            with self.subTest(old_merge=old_merge), patch.dict(self.pr, merge_commit_sha=old_merge):
                receipt = self.run_entry()["pull_request"]
                self.assertEqual((receipt["event_base"], receipt["base"], receipt["head"], receipt["merge"]),
                                 (old_base, BASE, HEAD, MERGE))

    def test_branch_tip_and_run_parent_can_advance_beyond_both_pr_base_snapshots(self):
        current = "f" * 40
        self.branch["commit"]["sha"] = current
        self.merge["parents"][0]["sha"] = current
        receipt = self.run_entry()["pull_request"]
        self.assertEqual((receipt["event_base"], receipt["base"], receipt["head"]), (BASE, current, HEAD))
        self.assertEqual(self.calls, [self.prefix, self.prefix + "/pulls/42", self.merge_path,
                                      self.prefix + "/branches/dev", self.rules_path])

        self.merge["parents"][0]["sha"] = BASE
        self.refused()

    def test_run_merge_must_have_current_base_and_submitted_head_as_ordered_parents(self):
        old = "d" * 40
        for parents in ([old, HEAD], [BASE, old], [HEAD, BASE], [BASE], [BASE, HEAD, old]):
            with self.subTest(parents=parents), patch.dict(self.merge, parents=[{"sha": sha} for sha in parents]):
                self.refused()
        with patch.dict(self.merge, sha=old):
            self.refused()

    def test_push_records_exact_before_and_after_and_rejects_moved_or_deleted_branch(self):
        self.event = {"repository": REPO, "ref": "refs/heads/dev", "after": BASE, "before": HEAD, "deleted": False}
        self.env.update(GITHUB_EVENT_NAME="push", GITHUB_SHA=BASE, GITHUB_REF="refs/heads/dev")
        self.assertEqual(self.run_entry()["push"], {"before": HEAD, "after": BASE})
        self.assertNotIn(self.prefix + "/pulls/42", self.calls)
        for obj, key, value in ((self.event, "deleted", True), (self.event, "after", MERGE),
                                (self.event, "ref", "refs/tags/dev"), (self.branch, "protected", False),
                                (self.branch, "commit", {"sha": MERGE})):
            with self.subTest(key=key), patch.dict(obj, {key: value}):
                self.refused()

    def test_visibility_only_reviewer_can_accompany_the_required_team(self):
        reviewers = self.rule["parameters"]["required_reviewers"]
        reviewers.append({"reviewer": {"type": "Team", "id": 721}, "minimum_approvals": 0,
                          "file_patterns": ["docs/**"]})
        self.assertEqual(self.run_entry()["team_id"], 20299307)
        reviewers[0]["minimum_approvals"] = 0
        self.refused()

    def test_dev_twin_overlap_and_cutover_with_unrelated_pr_rules(self):
        twin = dict(self.rule, ruleset_id=42)
        threads = dict(self.rule, ruleset_id=43, parameters={"required_reviewers": [], "required_approving_review_count": 0})
        other = dict(self.rule, ruleset_id=44)
        for rows in ([self.rule], [twin, self.rule], [twin], [self.rule, other], [other]):
            with self.subTest(rows=rows), patch.dict(self.responses, {self.rules_path: [threads, *rows]}):
                self.assertEqual(self.run_entry()["ruleset_ids"], sorted(r["ruleset_id"] for r in rows))
        weak = dict(twin, parameters=dict(twin["parameters"], dismiss_stale_reviews_on_push=False))
        for rows in ([self.rule, weak], [twin, twin], [twin, other], [self.rule, twin, other],
                     [twin, dict(twin, ruleset_source=None)], [self.rule, dict(twin, ruleset_source_type=None)],
                     [threads], [dict(twin, ruleset_source="Other")], [dict(twin, ruleset_source_type="Repository")]):
            with self.subTest(rows=rows), patch.dict(self.responses, {self.rules_path: rows}):
                self.refused()

    def test_unlisted_repository_refuses_enrolled_twin_even_with_hidden_actors(self):
        self.set_repository({"full_name": "ForgingAlpha/example", "id": 7123})
        del self.enrolled["bypass_actors"]
        twin = dict(self.rule, ruleset_id=42)
        for rows in ([twin], [self.rule, twin]):
            with self.subTest(rows=rows), patch.dict(self.responses, {self.rules_path: rows}):
                with self.assertRaisesRegex(SystemExit, "enrolled twin outside approved sites"):
                    self.run_entry()
        self.responses[self.rules_path] = [dict(self.rule, ruleset_id=44)]
        self.assertEqual(self.run_entry()["ruleset_ids"], [44])

    def test_dev_twins_require_exact_dev_ref_when_conditions_are_visible(self):
        for detail in (self.enrolled, self.other):
            self.responses[self.rules_path] = [dict(self.rule, ruleset_id=detail["id"])]
            for conditions in (None, {}, {"ref_name": {"include": ["refs/heads/dev"]}},
                               {"ref_name": {"include": ["refs/heads/dev", "refs/heads/main"], "exclude": []}},
                               {"ref_name": {"include": ["refs/heads/dev"], "exclude": ["refs/heads/dev"]}}):
                with self.subTest(name=detail["name"], conditions=conditions), patch.dict(detail, conditions=conditions):
                    with self.assertRaisesRegex(SystemExit, "dev review twin must target only refs/heads/dev"):
                        self.run_entry()
            with patch.dict(detail):
                del detail["conditions"]
                self.assertEqual(self.run_entry()["ruleset_ids"], [detail["id"]])

    def test_dev_twin_checks_name_source_and_active_ruleset_identity(self):
        twin = dict(self.rule, ruleset_id=42)
        for overrides in ({"name": "dev-human-review"}, {"name": "another-review"}, {"name": ""},
                          {"id": 44}, {"source": "Other"}, {"source_type": "Repository"},
                          {"enforcement": "evaluate"}, {"target": "tag"}):
            for rows in ([twin], [self.rule, twin]):
                with self.subTest(overrides=overrides, rows=rows), patch.dict(self.enrolled, overrides), \
                        patch.dict(self.responses, {self.rules_path: rows}):
                    self.refused()

    def test_dev_twin_checks_visible_bypasses_and_leaves_redacted_actors_to_operator(self):
        renovate, = self.enrolled["bypass_actors"]
        for detail in (self.enrolled, self.other):
            twin = dict(self.rule, ruleset_id=detail["id"])
            with patch.dict(self.responses, {self.rules_path: [self.rule, twin]}):
                for actors in (None, [dict(renovate, bypass_mode="always")], [dict(renovate, actor_type="Team")],
                               [dict(renovate, actor_id=2741)], [renovate, renovate],
                               [] if detail is self.enrolled else [renovate]):
                    with self.subTest(name=detail["name"], actors=actors), patch.dict(detail, bypass_actors=actors):
                        self.refused()
                with patch.dict(detail):
                    del detail["bypass_actors"]
                    self.assertEqual(self.run_entry()["ruleset_ids"], [detail["id"], 25795345])

    def test_dev_twin_skips_rules_without_the_designated_team(self):
        twin = dict(self.rule, ruleset_id=42)
        other_team = {"reviewer": {"type": "Team", "id": 721}, "minimum_approvals": 1, "file_patterns": ["*"]}
        for reviewers in ([], [other_team]):
            params = dict(self.rule["parameters"], required_reviewers=reviewers)
            unrelated = dict(self.rule, ruleset_id=43, parameters=params)
            with self.subTest(reviewers=reviewers), patch.dict(self.responses, {self.rules_path: [twin, unrelated]}):
                self.assertEqual(self.run_entry()["ruleset_ids"], [42])
            with patch.dict(self.responses, {self.rules_path: [unrelated]}):
                self.refused()

    def test_dev_twin_does_not_mask_a_weaker_designated_team_rule(self):
        twin = dict(self.rule, ruleset_id=42)
        params = dict(self.rule["parameters"], dismiss_stale_reviews_on_push=False)
        weak = dict(self.rule, ruleset_id=43, parameters=params)
        with patch.dict(self.responses, {self.rules_path: [twin, weak]}):
            self.refused()
        missing_team = dict(self.rule, ruleset_id=44, parameters=dict(params, required_reviewers=[]))
        with patch.dict(self.responses, {self.rules_path: [self.rule, missing_team]}):
            self.refused()

    def test_dev_twin_does_not_mask_unidentifiable_reviewers_or_invalid_counts(self):
        twin = dict(self.rule, ruleset_id=42)
        for overrides in ({"required_reviewers": [{}]}, {"required_reviewers": [{"reviewer": {"type": "Team"}}]},
                          {"required_reviewers": [], "required_approving_review_count": -1}):
            rule = dict(self.rule, ruleset_id=43, parameters=dict(self.rule["parameters"], **overrides))
            with self.subTest(overrides=overrides), patch.dict(self.responses, {self.rules_path: [twin, rule]}):
                self.refused()

    def test_main_and_staging_still_require_the_original_rule(self):
        for branch in ("main", "staging"):
            ref = "refs/heads/" + branch
            self.event = {"repository": REPO, "ref": ref, "after": BASE, "before": HEAD, "deleted": False}
            self.env.update(GITHUB_EVENT_NAME="push", GITHUB_SHA=BASE, GITHUB_REF=ref)
            path = self.prefix + "/rules/branches/" + branch + "?per_page=100&page=1"
            self.responses[self.prefix + "/branches/" + branch] = dict(self.branch, name=branch)
            self.responses[path] = [dict(self.rule, ruleset_id=42)]
            self.refused()
            self.responses[path].append(self.rule)
            self.assertEqual(self.run_entry()["ruleset_ids"], [25795345])
            self.responses[path].append(self.rule)
            self.refused()

    def test_unreadable_partial_wrong_source_or_weak_policy(self):
        params = self.rule["parameters"]
        reviewer = params["required_reviewers"][0]
        for obj, key, value in ((self.responses, self.rules_path, []), (self.responses, self.rules_path, [{}, self.rule]),
                                (self.responses, self.rules_path, HTTPError("https://api.github.com", 403, TOKEN, {}, None)),
                                (self.links, self.rules_path, '<https://outside.invalid/data>; rel="next"'),
                                (self.links, self.rules_path, f'<https://api.github.com{self.rules_path[:-1]}2>; rel="last"'),
                                (self.rule, "ruleset_source_type", "Repository"), (self.rule, "ruleset_source", "Other"),
                                (self.rule, "ruleset_id", True), (params, "dismiss_stale_reviews_on_push", False),
                                (params, "required_approving_review_count", 0), (params, "required_reviewers", []),
                                (reviewer, "reviewer", {"id": 20299307, "type": "User"}),
                                (reviewer, "reviewer", {"id": 1000, "type": "Team"}),
                                (reviewer, "minimum_approvals", 0), (reviewer, "file_patterns", ["docs/**"]),
                                (reviewer, "file_patterns", ["*", "!private/**"])):
            with self.subTest(key=key, value=value), patch.dict(obj, {key: value}):
                self.refused()

    def test_wrong_subject_untrusted_source_and_unsupported_events_fail(self):
        for obj, key, value in ((self.env, "GITHUB_EVENT_NAME", "pull_request_target"), (self.env, "GITHUB_REF", "refs/pull/4/merge"),
                                (self.env, "GITHUB_API_URL", "https://other.invalid"), (self.env, "GITHUB_SHA", HEAD),
                                (self.env, "GITHUB_BASE_REF", "main"), (self.env, "GITHUB_TOKEN", ""),
                                (self.env, "DEFINING_SHA", MERGE), (self.env, "GITHUB_REPOSITORY_ID", "321"),
                                (self.responses[self.prefix], "id", ID + 1), (self.live_pr, "state", "closed"),
                                (self.live_pr["head"], "sha", BASE), (self.live_pr["head"], "repo", {"full_name": NAME, "id": ID + 1}),
                                (self.live_pr["base"], "ref", "main"), (self.live_pr["base"], "repo", {"full_name": NAME, "id": ID + 1}),
                                (self.branch, "name", "main")):
            with self.subTest(key=key), patch.dict(obj, {key: value}):
                self.refused()
        (self.source / "unexpected.txt").touch()
        self.refused()

    def ownership_action(self):
        action = self.source / "actions/ci-alphaapps-policy"
        for filename in ("action.yml", "team-review-repositories.json", "scripts/review_policy.py",
                         "scripts/validate_codeowners_contract.py"):
            shutil.copyfile(ROOT / action.relative_to(self.source) / filename, action / filename)
        select, legacy, check = yaml.safe_load((action / "action.yml").read_text())["runs"]["steps"][-3:]
        self.assertEqual(select["env"], {"POLICY_REPOSITORY": "${{ github.repository }}",
                                        "POLICY_REPOSITORY_ID": "${{ github.repository_id }}",
                                        "POLICY_BRANCH": "${{ github.base_ref || github.ref_name }}"})
        self.assertEqual(select["id"], "ownership")
        self.assertEqual(legacy["if"], "steps.ownership.outputs.mode == 'codeowners'")
        self.assertEqual(check["if"], "steps.ownership.outputs.mode != 'codeowners'")
        self.assertNotIn("env", legacy)
        self.assertEqual(check["env"], {"GITHUB_TOKEN": "${{ github.token }}",
                                       "POLICY_ACTION_REPOSITORY": "${{ github.action_repository }}",
                                       "POLICY_ACTION_REF": "${{ github.action_ref }}"})
        return action, select, legacy, check

    def test_policy_routes_the_legacy_file_check_offline(self):
        action, select, legacy, _ = self.ownership_action()
        consumer = self.workspace / "consumer"
        subprocess.run(["git", "init", "-q", str(consumer)], check=True)
        owners = consumer / ".github/CODEOWNERS"
        owners.parent.mkdir()
        registry = action / "team-review-repositories.json"
        out = self.workspace / "out"
        env = {"PATH": os.defpath, "GITHUB_ACTION_PATH": str(action), "GITHUB_OUTPUT": str(out),
               "POLICY_REPOSITORY": NAME, "POLICY_REPOSITORY_ID": str(ID), "POLICY_BRANCH": "dev"}
        def step(spec):
            return subprocess.run(["bash", "-e", "-c", spec["run"]], cwd=consumer, env=env,
                                  text=True, capture_output=True)
        entry = {"repository": NAME, "repository_id": ID, "branches": ["dev"]}
        # The consumer can create a lookalike registry and set plausible inputs.
        (consumer / registry.name).write_text(json.dumps([entry]))
        env["INPUT_OWNERSHIP_MODE"] = "team"
        self.assertEqual(step(select).returncode, 0)
        self.assertEqual(out.read_text(), "mode=codeowners\n")
        for content, message in ((None, "is missing"), ("/.github/ @example", "non-authorized"),
                                 ("/.github/ @leosmigel", "validation passed")):
            with self.subTest(content=content):
                if content:
                    owners.write_text(content)
                result = step(legacy)
                self.assertEqual(result.returncode == 0, message == "validation passed")
                self.assertIn(message, result.stdout + result.stderr)
        registry.write_text(json.dumps([entry]))
        for change, expected in (({}, "team"), ({"POLICY_BRANCH": "main"}, "codeowners"),
                                 ({"POLICY_REPOSITORY_ID": "543"}, None), ({"POLICY_REPOSITORY": NAME + "x"}, None)):
            with self.subTest(change=change), patch.dict(env, change):
                out.write_text("")
                self.assertEqual(step(select).returncode == 0, expected is not None)
                self.assertEqual(out.read_text(), f"mode={expected}\n" if expected else "")
        for records in ([entry, entry], [{**entry, "branches": ["feature"]}], [{**entry, "repository_id": True}]):
            registry.write_text(json.dumps(records))
            self.assertNotEqual(step(select).returncode, 0)

    def test_enrolled_action_requires_both_live_organization_rules(self):
        action, _, _, check = self.ownership_action()
        registry = action / "team-review-repositories.json"
        record = {"repository": NAME, "repository_id": ID, "branches": ["dev"]}
        registry.write_text(json.dumps([record]))
        command = shlex.split(check["run"].replace("$GITHUB_ACTION_PATH", str(action)))
        self.assertEqual(command[:3], ["python3", "-I", "-B"])
        self.env.update(POLICY_ACTION_REPOSITORY="ForgingAlpha/.github", POLICY_ACTION_REF="main")
        self.env.pop("DEFINING_SHA")
        selector = {"path": WORKFLOW, "repository_id": 1137664016, "ref": "refs/heads/main"}
        rule = {"type": "workflows", "ruleset_source_type": "Organization", "ruleset_source": "ForgingAlpha",
                "ruleset_id": 123, "parameters": {"workflows": [selector]}}
        page2 = self.rules_path[:-1] + "2"
        self.links[self.rules_path] = f'<https://api.github.com{page2}>; rel="next"'
        self.responses[page2] = [rule]
        def run():
            return self.run_entry(command[3], command[4:])
        isolated = subprocess.run(command, cwd=self.workspace, env={**self.env, "GITHUB_EVENT_NAME": "schedule"},
                                  capture_output=True, text=True)
        self.assertNotEqual(isolated.returncode, 0)
        self.assertIn("unsupported event or GitHub host", isolated.stderr)
        self.assertNotIn(TOKEN, isolated.stderr)
        receipt = run()
        self.assertEqual(receipt["required_workflow_ruleset_id"], 123)
        self.assertNotIn("source_sha", receipt)
        # A valid legacy file on the subject cannot rescue a refused team check.
        (self.workspace / ".github").mkdir()
        (self.workspace / ".github/CODEOWNERS").write_text("/.github/ @leosmigel")
        for obj, key, value in ((selector, "repository_id", ID), (selector, "path", ".github/workflows/other.yml"),
                                (selector, "ref", "main"), (selector, "sha", HEAD),
                                (rule, "ruleset_source", "other"), (rule, "ruleset_source_type", "Repository"),
                                (self.responses, page2, []), (self.rule["parameters"], "dismiss_stale_reviews_on_push", False),
                                (self.env, "POLICY_ACTION_REF", "task"), (self.env, "POLICY_ACTION_REPOSITORY", NAME),
                                (self.env, "GITHUB_EVENT_NAME", "workflow_dispatch"),
                                (self.env, "GITHUB_EVENT_NAME", "merge_group"), (self.env, "GITHUB_EVENT_NAME", "schedule"),
                                (self.env, "GITHUB_REF", "refs/tags/dev"), (self.live_pr["head"], "sha", BASE)):
            with self.subTest(key=key, value=value), patch.dict(obj, {key: value}):
                with self.assertRaisesRegex(SystemExit, "WHAT:"):
                    run()
        self.event = {"repository": REPO, "ref": "refs/heads/dev", "after": BASE, "before": HEAD, "deleted": False}
        self.env.update(GITHUB_EVENT_NAME="push", GITHUB_SHA=BASE, GITHUB_REF="refs/heads/dev")
        self.assertEqual(run()["push"], {"before": HEAD, "after": BASE})
        registry.write_text(json.dumps([{**record, "branches": ["main"]}]))
        with self.assertRaisesRegex(SystemExit, "outside central enrollment"):
            run()
