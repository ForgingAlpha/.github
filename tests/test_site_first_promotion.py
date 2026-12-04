"""Exercise the isolated site enrollment and the protected-dev first-release reader."""
import json
import os
from pathlib import Path
from subprocess import run
import sys
import unittest
from unittest.mock import patch

from four_section_fixture import KEY, MANIFEST, README, TRIO, details, documents

SCRIPTS = Path(__file__).resolve().parents[1] / "actions/ci-alphaapps-policy/scripts"
sys.path.insert(0, str(SCRIPTS.parent / "tests"))
import test_standalone_readme_intent as legacy


class SitePromotionFixture(unittest.TestCase):
    def setUp(self):
        self.f = legacy.StandaloneIntentTest()
        self.f.setUp()
        self.addCleanup(self.f.tearDown)
        self.f.git("rm", "-r", "docs")
        self.f.write("README.md", b"# Legacy site\n")

    def set_site(self, name, identity):
        self.site = {"id": identity, "full_name": name, "html_url": "https://github.com/" + name}
        self.f.env.update(GITHUB_REPOSITORY=name, GITHUB_REPOSITORY_ID=str(identity))
        self.f.git("remote", "set-url", "origin", self.site["html_url"])

    def enroll(self):
        for selection in [self.manifest[KEY], self.manifest["source_metadata"][TRIO[1]][KEY]]:
            selection["main"] = ["."]
        self.write_manifest()
        self.enrolled = self.f.commit()

    def write_manifest(self):
        self.f.write(MANIFEST, (json.dumps(self.manifest, indent=2) + "\n").encode())

    def merge(self, base, head, tree=None):
        return self.f.git("commit-tree", tree or head + "^{tree}", "-p", base, "-p", head, "-m", "merge")

    def pr(self, branch, base, source, head, *, tree=None):
        merge = self.merge(base, head, tree)
        self.f.git("checkout", "--detach", merge)
        self.f.git("update-ref", "refs/remotes/origin/" + branch, base)
        self.f.env.update(GITHUB_EVENT_NAME="pull_request", GITHUB_BASE_REF=branch, GITHUB_HEAD_REF=source,
                          GITHUB_SHA=merge, GITHUB_REF="refs/pull/7/merge")
        self.f.event = {"number": 7, "repository": self.site,
                        "pull_request": {"number": 7, "base": {"repo": self.site, "ref": branch, "sha": base},
                                         "head": {"repo": self.site, "ref": source, "sha": head}}}
        self.f.save_event()
        return merge

    def cli(self, success, reason):
        result = run([sys.executable, "-I", "-B", str(SCRIPTS / "validate_product_lifecycle_baseline.py")],
                     cwd=self.f.repo, env=os.environ | self.f.env, capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        self.assertIn(reason, result.stdout + result.stderr)

    def push(self, branch, before, after):
        ref = "refs/heads/" + branch
        self.f.git("update-ref", "refs/remotes/origin/" + branch, after)
        self.f.git("checkout", "--detach", after)
        self.f.event = {"repository": self.site, "ref": ref, "before": before, "after": after,
                        "created": False, "deleted": False, "forced": False}
        self.f.env.update(GITHUB_EVENT_NAME="push", GITHUB_REF=ref, GITHUB_SHA=after)
        self.f.save_event()


class SiteFirstPromotion(SitePromotionFixture):
    def setUp(self):
        super().setUp()
        self.set_site("ForgingAlpha/analyzingalpha-site", 1151414035)
        self.main = self.f.commit()
        self.f.write("README.md", README)
        self.f.write("docs/release-notes.md", b"# Release notes\n\nProject news.\n")
        for path, data in details().items():
            self.f.write(path, data)
        _, manifest = documents("dev")
        self.manifest = json.loads(json.dumps(manifest))
        self.write_manifest()
        self.dev = self.f.commit()
        self.enroll()

    def test_enrollment_pr_push_and_later_ordinary_main(self):
        adopted = self.pr("dev", self.dev, "task", self.enrolled)
        self.cli(True, "dev enrollment passed")
        self.push("dev", self.dev, adopted)
        self.cli(True, "dev enrollment passed")
        self.push("dev", self.dev, self.enrolled)
        self.cli(False, "must be the exact reviewed source tree")
        self.f.git("checkout", "--detach", adopted)
        self.pr("main", adopted, "dev", self.f.commit())
        self.cli(True, "approved-structure passed")

    def test_enrollment_rejects_other_bytes_or_missing_mirror(self):
        candidate = self.f.repo / MANIFEST
        candidate.write_bytes(candidate.read_bytes() + b"\n")
        self.pr("dev", self.dev, "task", self.f.commit())
        self.cli(False, "two identical main scopes")
        del self.manifest["source_metadata"][TRIO[1]][KEY]["main"]
        self.write_manifest()
        self.pr("dev", self.dev, "task", self.f.commit())
        self.cli(False, "two identical main scopes")
        self.write_manifest()
        self.f.write("product.js", b"// product\n")
        self.pr("dev", self.dev, "task", self.f.commit())
        self.cli(False, "only the root source manifest")

    def test_schema3_is_refused_for_schema5_site(self):
        self.set_site("ForgingAlpha/alphaapps-site", 1151008489)
        self.pr("dev", self.dev, "task", self.enrolled)
        self.cli(False, "requires the reviewed manifest schema")

    def test_enrollment_uses_site_identity_same_repo_and_trusted_action(self):
        self.pr("dev", self.dev, "task", self.enrolled)
        self.f.env["POLICY_ACTION_REF"] = "task"
        self.cli(False, "protected remote policy action")
        self.f.env["POLICY_ACTION_REF"] = "main"
        self.f.event["pull_request"]["head"]["repo"] = {"id": 101, "full_name": "other/site",
                                                        "html_url": "https://github.com/other/site"}
        self.f.save_event()
        self.cli(False, "same-repository pull request")
        self.site["id"] = 123
        self.f.env["GITHUB_REPOSITORY_ID"] = "123"
        self.pr("dev", self.dev, "task", self.enrolled)
        self.cli(False, "cannot enroll its own conversion")

    def test_release_requires_exact_legacy_base_protected_source_and_test_merge(self):
        self.f.git("update-ref", "refs/remotes/origin/dev", self.enrolled)
        self.pr("main", self.main, "dev", self.enrolled)
        self.cli(False, "inspected legacy main")
        # Only the inspected legacy commit is site-specific. Substitute this
        # fixture's seed for positive coverage without adding a runtime override.
        with patch.object(legacy.route, "LEGACY_SITE_MAIN", self.main):
            self.assertTrue(self.f.check())
            self.pr("main", self.main, "feature", self.enrolled)
            with self.assertRaisesRegex(ValueError, "current protected dev head"):
                self.f.check()
            self.pr("main", self.main, "dev", self.enrolled)
            self.f.git("update-ref", "refs/remotes/origin/dev", self.dev)
            with self.assertRaisesRegex(ValueError, "current protected dev head"):
                self.f.check()
            self.f.git("update-ref", "refs/remotes/origin/dev", self.enrolled)
            self.pr("main", self.main, "dev", self.enrolled, tree=self.dev + "^{tree}")
            with self.assertRaisesRegex(ValueError, "test merge differs"):
                self.f.check()
            self.f.git("checkout", "--detach", self.enrolled)
            self.f.env["GITHUB_SHA"] = self.enrolled
            with self.assertRaisesRegex(ValueError, "checked provider test merge"):
                self.f.check()
            self.push("main", self.main, self.merge(self.main, self.enrolled))
            with self.assertRaisesRegex(ValueError, "on push"):
                self.f.check()

    def test_release_requires_ancestry_and_complete_approved_snapshot(self):
        orphan = self.f.git("commit-tree", self.enrolled + "^{tree}", "-m", "unrelated history")
        with patch.object(legacy.route, "LEGACY_SITE_MAIN", self.main):
            self.f.git("update-ref", "refs/remotes/origin/dev", orphan)
            self.pr("main", self.main, "dev", orphan)
            with self.assertRaisesRegex(ValueError, "Git evidence unavailable"):
                self.f.check()
            for path, data, message in [
                ("component/docs/governing-source-bindings.json", b'{}', "unexpected governing manifest"),
                ("component/README.md", README, "unregistered governing scope"),
                ("component/docs/requirements.md", b'# Requirements', "unregistered governing source"),
                ("README.md", README.replace(b"original observations", b"changed observations"), "digest"),
            ]:
                with self.subTest(path=path):
                    self.f.git("checkout", "--detach", self.enrolled)
                    self.f.write(path, data)
                    head = self.f.commit()
                    self.f.git("update-ref", "refs/remotes/origin/dev", head)
                    self.pr("main", self.main, "dev", head)
                    with self.assertRaisesRegex(ValueError, message):
                        self.f.check()
            self.f.git("checkout", "--detach", self.enrolled)
            self.manifest["source_metadata"][TRIO[1]]["status"] = "provisional"
            self.write_manifest()
            head = self.f.commit()
            self.f.git("update-ref", "refs/remotes/origin/dev", head)
            self.pr("main", self.main, "dev", head)
            with self.assertRaisesRegex(ValueError, "requires approved"):
                self.f.check()


class Schema5SiteFirstPromotion(SitePromotionFixture):
    SITES = (("ForgingAlpha/alphaapps-site", 1151008489), ("ForgingAlpha/turnkeyleads-site", 960093720))

    def prepare_history(self, *, architecture_status="approved", architecture_id="urn:example:architecture",
                        wrong_digest=False):
        self.set_site(*self.SITES[0])
        intent = b"---\nstatus: approved\nid: urn:example:intent\n---\n# Intent\n\nRecord observations.\n"
        digest_field = f"intent_sha256: {'0' * 64}\n" if wrong_digest else ""
        requirements = ("---\nstatus: approved\nid: urn:example:requirements\nintent: urn:example:intent\n"
                        f"{digest_field}---\n# Requirements\n\nPreserve original values.\n").encode()
        architecture = (f"---\nstatus: {architecture_status}\nid: {architecture_id}\n"
                        "requirements: urn:example:requirements\n"
                        "---\n# Architecture\n\nThe recorder owns history.\n").encode()
        self.f.write("docs/intent.md", intent)
        self.f.write("docs/requirements.md", requirements)
        self.f.write("docs/architecture.md", architecture)
        self.main = self.f.commit()
        self.f.git("update-ref", "refs/remotes/origin/main", self.main)
        self.f.git("rm", "-r", "docs")
        self.f.write("README.md", README)
        for path, data in details().items():
            self.f.write(path, data)
        meta, manifest = documents("dev")
        del meta[TRIO[1]]["readme_intent_scopes"]
        self.manifest = {
            "schema_version": 5, KEY: {"dev": ["."]}, "source_metadata": meta,
            "details": [{"id": row["id"], "path": row["path"], "sha256": row["sha256"],
                         "owners": [edge["path"] for edge in row["upstream"]]}
                        for row in manifest["sources"] if row["path"] not in TRIO],
        }
        self.write_manifest()
        self.dev = self.f.commit()
        self.enroll()
        # Substitute the fixture's legacy main. Identity and route selection
        # still use the actual protected catalog and provider event.
        pins = legacy.route.SCHEMA5_SITE_TRANSITIONS
        self.assertEqual(set(pins), set(self.SITES))
        self.enterContext(patch.dict(pins, {site: self.main for site in self.SITES}))

    def promotion(self, base, head):
        self.f.git("update-ref", "refs/remotes/origin/dev", head)
        self.pr("main", base, "dev", head)

    def test_enrollment_push_and_promotion_for_both_sites(self):
        self.prepare_history()
        for site in self.SITES:
            with self.subTest(site=site):
                self.set_site(*site)
                adopted = self.pr("dev", self.dev, "task", self.enrolled)
                self.assertTrue(self.f.check())
                self.push("dev", self.dev, adopted)
                self.assertTrue(self.f.check())
                self.promotion(self.main, adopted)
                self.assertTrue(self.f.check())

    def test_swapped_id_unlisted_site_and_changed_main_refuse(self):
        self.prepare_history()
        for site in [(self.SITES[0][0], self.SITES[1][1]), ("ForgingAlpha/unlisted", 1420939261)]:
            with self.subTest(site=site):
                self.set_site(*site)
                self.promotion(self.main, self.enrolled)
                with self.assertRaisesRegex(ValueError, "cannot enroll its own conversion"):
                    self.f.check()
        self.set_site(*self.SITES[0])
        other_main = self.f.git("commit-tree", self.main + "^{tree}", "-p", self.main, "-m", "same tree")
        self.promotion(other_main, self.enrolled)
        with self.assertRaisesRegex(ValueError, "^first site release requires the inspected legacy main "
                                                "and the current protected dev head$"):
            self.f.check()

    def test_dev_readme_and_manifest_can_advance_before_enrollment(self):
        self.prepare_history()
        self.f.git("checkout", "--detach", self.dev)
        self.f.write("README.md", README.replace(b"original observations", b"field observations"))
        self.manifest = json.loads((self.f.repo / MANIFEST).read_bytes())
        self.manifest["details"].reverse()
        self.write_manifest()
        updated_dev = self.f.commit()
        self.enroll()
        adopted = self.pr("dev", updated_dev, "task", self.enrolled)
        self.assertTrue(self.f.check())
        self.push("dev", updated_dev, adopted)
        self.assertTrue(self.f.check())
        self.promotion(self.main, adopted)
        self.assertTrue(self.f.check())

    def test_release_requires_mirrored_manifest(self):
        self.prepare_history()
        del self.manifest["source_metadata"][TRIO[1]][KEY]["main"]
        self.write_manifest()
        self.promotion(self.main, self.f.commit())
        with self.assertRaisesRegex(ValueError, "^root Requirements must mirror the protected four-section scopes$"):
            self.f.check()

    def test_enrollment_requires_inspected_legacy_main(self):
        self.prepare_history()
        other_main = self.f.git("commit-tree", self.main + "^{tree}", "-p", self.main, "-m", "same tree")
        self.f.git("update-ref", "refs/remotes/origin/main", other_main)
        self.pr("dev", self.dev, "task", self.enrolled)
        with self.assertRaisesRegex(ValueError, "^first site transition requires the inspected legacy main$"):
            self.f.check()

    def test_release_refuses_site_reassigned_to_staged_route(self):
        self.prepare_history()
        self.promotion(self.main, self.enrolled)
        with patch.object(legacy.route.checking_baseline().merge_flow(), "assigned_route", return_value="staged"):
            with self.assertRaisesRegex(ValueError, "^first site promotion requires the assigned direct release route$"):
                self.f.check()

    def test_changed_legacy_identity_refuses(self):
        self.prepare_history(architecture_id="urn:other:architecture")
        self.promotion(self.main, self.enrolled)
        with self.assertRaisesRegex(ValueError, "preserve approved legacy governing metadata: architecture"):
            self.f.check()

    def test_provisional_legacy_definition_refuses(self):
        self.prepare_history(architecture_status="provisional")
        self.promotion(self.main, self.enrolled)
        with self.assertRaisesRegex(ValueError, "^first site transition must preserve approved legacy "
                                                "governing metadata: architecture$"):
            self.f.check()

    def test_wrong_legacy_parent_digest_refuses(self):
        self.prepare_history(wrong_digest=True)
        self.promotion(self.main, self.enrolled)
        with self.assertRaisesRegex(ValueError, "upstream governing digest"):
            self.f.check()
