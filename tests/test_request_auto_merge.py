"""Exercise the disabled requester and the read-only checks for historical native merges."""

import base64
from copy import deepcopy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("request_native_merge", ROOT / "actions/native-auto-merge/request.py")
armer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(armer)
from eligibility import classify_change
from enrollment import load_policy
from protection import verify_qualification

REPO = "ForgingAlpha/fixture-site"
RID = 960093720  # A direct development route in the released route catalog.
BASE, HEAD, OTHER, ROOT_TREE, DOT_GITHUB_TREE = (digit * 40 for digit in "12345")
NODE = "PR_fixture9"
NUMBER = 9
PROOF_APP, REQUESTER = 762157, 90871243
PREFIX = f"repos/{REPO}"
PULL = f"{PREFIX}/pulls/{NUMBER}"
FILES = f"{PULL}/files?per_page=100"
RULES = f"{PREFIX}/rules/branches/dev?per_page=100"
TEAM_RULE, PROOF_RULE, CI_RULE = 25795345, 432, 433


def rule(kind, identity, parameters):
    return {"type": kind, "ruleset_id": identity, "ruleset_source_type": "Organization",
            "ruleset_source": "ForgingAlpha", "parameters": parameters}


def checks(identity, context, app):
    return rule("required_status_checks", identity, {
        "strict_required_status_checks_policy": True,
        "required_status_checks": [{"context": context, "integration_id": app}]})


class GitHub:
    """Only named metadata reads are available."""

    def __init__(self):
        self.repo = {"id": RID, "full_name": REPO, "default_branch": "dev", "archived": False,
                     "allow_auto_merge": True, "allow_merge_commit": True}
        self.pull = {"number": NUMBER, "node_id": NODE, "state": "open", "draft": False, "auto_merge": None,
                     "base": {"sha": BASE, "ref": "dev", "repo": self.repo},
                     "head": {"sha": HEAD, "ref": "feature/ordinary", "repo": self.repo},
                     "user": {"id": 101, "login": "author", "type": "User"}, "changed_files": 1}
        self.rows = {
            PREFIX: self.repo,
            FILES: [[{"filename": "src/parser.py", "status": "modified"}]],
            RULES: [[rule("pull_request", TEAM_RULE, {
                "required_approving_review_count": 1, "dismiss_stale_reviews_on_push": True,
                "required_reviewers": [{"reviewer": {"type": "Team", "id": 20299307}, "minimum_approvals": 1,
                                        "file_patterns": ["*"]}]})],
                    [checks(PROOF_RULE, "Exact human approval", PROOF_APP), checks(CI_RULE, "CI", 15368)]],
        }
        update = rule("update", 434, {"update_allows_fetch_and_merge": False})
        safety = {**rule("non_fast_forward", 435, {}), "ruleset_source_type": "Enterprise",
                  "ruleset_source": "fixture-enterprise"}
        self.rows[RULES].append([update, safety])
        self.reads = []
        for row in [row for page in self.rows[RULES] for row in page]:
            ident = row["ruleset_id"]
            self.rows[f"{PREFIX}/rulesets/{ident}?includes_parents=true"] = {
                "id": ident, "node_id": f"ruleset-{ident}", "enforcement": "active", "source": row["ruleset_source"],
                "source_type": row["ruleset_source_type"], "target": "branch",
                "conditions": {"ref_name": {"include": ["refs/heads/dev"], "exclude": []}},
                "updated_at": "2026-08-01T10:00:00.350Z", "rules": [{"type": row["type"], "parameters": row["parameters"]}]}
        fingerprint, _ = armer.snapshot(self, REPO, "dev", armer.effective_rules(self, REPO, "dev"))
        self.policy = {"repository_id": RID, "branch": "dev", "requester_id": REQUESTER, "proof_app_id": PROOF_APP,
                       "proof_context": "Exact human approval", "ordinary_paths": ["src/**", "package.json"],
                       "security_sources": True,
                       "ruleset_qualification": {"sha256": fingerprint, "observed_at": "2026-08-01T11:00:00Z"}}
        self.set_blob(json.dumps(self.policy).encode())
        self.reads = []

    def set_blob(self, data):
        blob = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        self.blob_path = f"{PREFIX}/git/blobs/{blob}"
        self.rows[self.blob_path] = {"sha": blob, "encoding": "base64", "size": len(data),
                                     "content": base64.b64encode(data).decode()}
        self.rows[f"{PREFIX}/git/commits/{BASE}"] = {"sha": BASE, "tree": {"sha": ROOT_TREE}}
        for oid, entry in ((ROOT_TREE, {"path": ".github", "type": "tree", "mode": "040000", "sha": DOT_GITHUB_TREE}),
                           (DOT_GITHUB_TREE, {"path": "native-auto-merge.json", "type": "blob",
                                              "mode": "100644", "sha": blob})):
            self.rows[f"{PREFIX}/git/trees/{oid}"] = {"sha": oid, "truncated": False, "tree": [entry]}

    def get(self, path, fresh=False):
        self.reads.append(path)
        return deepcopy(self.rows[path])

    def pages(self, path, fresh=False):
        return self.get(path, fresh)

    def classify(self):
        self.pull["user"] = {"id": 49699333, "type": "Bot", "login": "dependabot[bot]"}
        self.pull["head"]["ref"] = "dependabot/npm_and_yarn/security-fixture"
        s = armer.security
        summary = {"schema": s.SOURCE_SCHEMA, "repository": REPO, "pull_request": NUMBER, "source_head_sha": HEAD,
                   "source_base_sha": BASE, "profile": s.PROFILE, "ghsa_set": ["GHSA-2345-6789-cfgh"]}
        check = {"id": 8080, "name": s.SOURCE_CHECK, "app": {"id": s.TRUSTED_SECURITY_AUTOMATION_APP_ID, "slug": "trusted-security"},
                 "status": "completed", "head_sha": HEAD, "conclusion": "success",
                 "external_id": f"{s.SOURCE_SCHEMA}:{NUMBER}:{HEAD}", "output": {"summary": json.dumps(summary)}}
        self.rows[f"{PREFIX}/commits/{HEAD}/check-runs?filter=all&per_page=100"] = [{"check_runs": [check]}]
        return check, summary


class RequestTests(unittest.TestCase):
    def test_assess_and_request_are_disabled_before_any_api_access(self):
        for branch in ("dev", "staging", "main"):
            with self.subTest(branch=branch), tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / "output"
                env = {"GITHUB_BASE_REF": branch, "GITHUB_OUTPUT": str(output)}
                with patch.dict(os.environ, env, clear=True), patch.object(armer.security, "GhApi") as client:
                    with patch.object(sys, "argv", ["request.py", "assess"]):
                        armer.main()
                    self.assertEqual(output.read_text(), "eligible=false\n")
                    with patch.object(sys, "argv", ["request.py", "request"]), self.assertRaisesRegex(ValueError, "disabled"):
                        armer.main()
                    client.assert_not_called()

    def test_missing_enrollment_is_inert_and_blob_resolves_from_base(self):
        api = GitHub()
        api.rows[f"{PREFIX}/git/trees/{DOT_GITHUB_TREE}"]["tree"] = []
        self.assertIsNone(load_policy(api, REPO, BASE))
        self.assertIn(f"{PREFIX}/git/commits/{BASE}", api.reads)
        self.assertNotIn(f"{PREFIX}/git/commits/{HEAD}", api.reads)

    def test_rejects_changed_or_symlinked_enrollment(self):
        for variant in ("symlink", "truncated", "changed_bytes", "duplicate_field", "generic_proof_producer"):
            with self.subTest(variant=variant):
                api = GitHub()
                tree = api.rows[f"{PREFIX}/git/trees/{DOT_GITHUB_TREE}"]
                if variant == "symlink":
                    tree["tree"][0]["mode"] = "120000"
                elif variant == "truncated":
                    tree["truncated"] = True
                elif variant == "changed_bytes":
                    api.rows[api.blob_path]["content"] = "YQ=="
                elif variant == "duplicate_field":
                    api.set_blob(b'{"branch":"dev",' + json.dumps(api.policy).encode()[1:])
                else:
                    api.set_blob(json.dumps({**api.policy, "proof_app_id": 15368}).encode())
                with self.assertRaises(ValueError):
                    load_policy(api, REPO, BASE)

    def test_owner_qualification_is_required_for_redacted_active_rulesets(self):
        for variant in ("mutated-actor-revision", "lost-update-rule", "enterprise-revision", "case-drift",
                        "changed-selector", "replaced-object", "missing-page", "same-tick", "future", "no-anchor"):
            with self.subTest(variant=variant):
                api = GitHub()
                metadata = api.rows[f"{PREFIX}/rulesets/{PROOF_RULE}?includes_parents=true"]
                if variant == "mutated-actor-revision":
                    metadata["updated_at"] = "2026-08-02T10:00:00Z"
                elif variant == "lost-update-rule":
                    api.rows[RULES][2].pop(0)
                elif variant == "enterprise-revision":
                    api.rows[f"{PREFIX}/rulesets/435?includes_parents=true"]["updated_at"] = "2026-08-01T10:00:01Z"
                elif variant == "case-drift":
                    metadata["source"] = "forgingalpha"
                elif variant == "changed-selector":
                    metadata["conditions"]["ref_name"]["include"].append("main")
                elif variant == "replaced-object":
                    metadata["node_id"] = "replacement"
                elif variant == "missing-page":
                    metadata["rules"].append({"type": "deletion"})
                else:
                    if variant == "no-anchor":
                        del api.policy["ruleset_qualification"]
                    else:
                        api.policy["ruleset_qualification"]["observed_at"] = (
                            "2026-08-01T10:00:00.900Z" if variant == "same-tick" else "2099-01-01T00:00:00Z")
                    api.set_blob(json.dumps(api.policy).encode())
                with self.assertRaises(ValueError):
                    policy = load_policy(api, REPO, BASE)
                    verify_qualification(api, REPO, policy, armer.effective_rules(api, REPO, "dev"))

    def test_explicit_human_exemptions_are_confined_to_the_owner_qualified_rule(self):
        for ident, mode, allowed in ((434, "exempt", True), (CI_RULE, "pull_request", True),
                                     (CI_RULE, "always", False), (PROOF_RULE, "pull_request", False)):
            with self.subTest(ident=ident, mode=mode):
                api = GitHub()
                api.rows[f"{PREFIX}/rulesets/{ident}?includes_parents=true"]["bypass_actors"] = [
                    {"actor_type": "OrganizationAdmin", "bypass_mode": mode}]
                if allowed:
                    verify_qualification(api, REPO, api.policy, armer.effective_rules(api, REPO, "dev"))
                else:
                    with self.assertRaises(ValueError):
                        armer.snapshot(api, REPO, "dev", armer.effective_rules(api, REPO, "dev"))

    def test_snapshot_is_stable_across_provider_page_order(self):
        api = GitHub()
        api.rows[RULES].reverse()
        api.rows[RULES][0].reverse()
        verify_qualification(api, REPO, api.policy, armer.effective_rules(api, REPO, "dev"))
        self.assertFalse(any(p.startswith("orgs/") for p in api.reads))

    def test_hotfix_to_main_is_ineligible_even_with_a_security_attestation(self):
        api = GitHub()
        api.repo["default_branch"] = api.pull["base"]["ref"] = api.policy["branch"] = "main"
        for classified in (False, True):
            if classified:
                api.classify()
            for head in ("hotfix/x", "revert/x"):
                api.pull["head"]["ref"] = head
                with self.subTest(head=head, classified=classified), self.assertRaisesRegex(ValueError, "ordinary task"):
                    classify_change(api, REPO, api.pull, api.policy)

    def test_reserved_paths_are_case_insensitive_but_enrollment_is_exact(self):
        from enrollment import matches_ordinary_path
        policy = {"ordinary_paths": ["src/**", "AcTions/**", "SyStEm/**", "Workflow-Templates/**"]}
        self.assertTrue(matches_ordinary_path(policy, "src/component/module.py"))
        for path in ("Src/component/module.py", "src/ReAdMe.Md", "src/component/aGeNtS.mD",
                     "src/CoDeOwNeRs", "src/Renovate.JsOn", "src/Renovate-Dev.JsOn", "src/GOVERNING-SOURCE-BINDINGS.JSON",
                     "AcTions/script.py", "SyStEm/policy.json", "Workflow-Templates/ci.yml"):
            with self.subTest(path=path):
                self.assertFalse(matches_ordinary_path(policy, path))

    def test_classified_dependabot_source_is_eligible_without_ordinary_path_admission(self):
        api = GitHub()
        api.classify()
        api.rows[FILES] = [[{"filename": "package-lock.json", "status": "modified"}]]
        self.assertEqual(classify_change(api, REPO, api.pull, api.policy), "security-source")

    def test_unqualified_security_source_cannot_fall_back_to_ordinary(self):
        for variant in ("missing", "wrong-app", "wrong-base", "wrong-pr", "no-advisory", "wrong-head"):
            with self.subTest(variant=variant):
                api = GitHub()
                check, summary = api.classify()
                if variant == "missing":
                    api.rows[f"{PREFIX}/commits/{HEAD}/check-runs?filter=all&per_page=100"] = [{"check_runs": []}]
                elif variant == "wrong-app":
                    check["app"]["id"] = PROOF_APP
                elif variant == "wrong-head":
                    check["head_sha"] = OTHER
                else:
                    summary.update({"wrong-base": {"source_base_sha": OTHER}, "wrong-pr": {"pull_request": NUMBER + 1},
                                    "no-advisory": {"ghsa_set": []}}[variant])
                    check["output"]["summary"] = json.dumps(summary)
                with self.assertRaises((ValueError, armer.security.PolicyError)):
                    classify_change(api, REPO, api.pull, api.policy)

    def test_shared_workflow_is_passive_and_privilege_is_bound_to_protected_source(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/request-auto-merge.yml").read_text())
        self.assertEqual(set(workflow["on"]), {"workflow_call"})
        self.assertEqual(workflow.get("permissions"), {})
        self.assertFalse(workflow["on"]["workflow_call"])
        preflight, writer = workflow["jobs"]["assess"], workflow["jobs"]["request"]
        self.assertNotIn("environment", preflight)
        self.assertTrue(all(access == "read" for access in preflight["permissions"].values()))
        self.assertEqual(writer["needs"], "assess")
        self.assertIn("needs.assess.outputs.eligible == 'true'", writer["if"])
        self.assertEqual(writer["environment"], "native-merge-request")
        self.assertTrue(all(access == "read" for access in writer["permissions"].values()))
        source = next(step for step in preflight["steps"] if step.get("id") == "source")
        self.assertEqual(source["env"]["JOB_CONTEXT"], "${{ toJSON(job) }}")
        self.assertIn(".workflow_sha", source["run"])
        self.assertIn("request-auto-merge.yml@refs/heads/main", source["run"])
        self.assertIn("native-merge.yml@refs/heads/$DEFAULT_BRANCH", source["run"])
        for job, immutable_ref in ((preflight, "${{ steps.source.outputs.sha }}"),
                                   (writer, "${{ needs.assess.outputs.source }}")):
            checkouts = [step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@")]
            self.assertEqual(len(checkouts), 1)
            checkout = checkouts[0]
            self.assertRegex(checkout["uses"], r"^actions/checkout@[a-f0-9]{40}$")
            self.assertEqual(checkout["with"]["repository"], "ForgingAlpha/.github")
            self.assertEqual(checkout["with"]["ref"], immutable_ref)
            self.assertIs(checkout["with"]["persist-credentials"], False)
            for step in job["steps"]:
                self.assertNotIn("${{", step.get("run", ""))
            self.assertNotIn("github.event.pull_request.head", json.dumps(job))
        mint = next(step for step in writer["steps"] if step.get("id") == "requester")
        self.assertRegex(mint["uses"], r"^actions/create-github-app-token@[a-f0-9]{40}$")
        self.assertEqual(mint["with"]["private-key"], "${{ secrets.NATIVE_MERGE_REQUEST_PRIVATE_KEY }}")
        writable = {key for key, value in mint["with"].items() if value == "write"}
        self.assertEqual(writable, {"permission-contents", "permission-pull-requests"})
        self.assertFalse(any("administration" in key for key in mint["with"]))
        effect = writer["steps"][-1]
        self.assertEqual(effect["env"]["GH_TOKEN"], "${{ steps.requester.outputs.token }}")
        self.assertEqual(effect["env"]["REQUESTER_SLUG"], "${{ steps.requester.outputs.app-slug }}")
        self.assertEqual(effect["run"], "python3 -I -B actions/native-auto-merge/request.py request")
