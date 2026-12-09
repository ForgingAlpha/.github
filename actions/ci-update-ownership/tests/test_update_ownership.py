from __future__ import annotations

import copy
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "actions" / "ci-update-ownership" / "scripts" / "validate_update_ownership.py"
PRESET = ROOT / "renovate-config.json"
ACTION = ROOT / "actions" / "ci-update-ownership" / "action.yml"

spec = importlib.util.spec_from_file_location("update_ownership", SCRIPT)
assert spec and spec.loader
update_ownership = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update_ownership)


class UpdateOwnershipTest(unittest.TestCase):
    def setUp(self):
        self.policy = {
            "schema_version": 1,
            "normal_update_owner": "renovate",
            "base_branch": "dev",
            "runtime_profile": "node-24-site",
        }
        self.renovate = {
            "$schema": "https://docs.renovatebot.com/renovate-schema.json",
            "extends": [update_ownership.CENTRAL_PRESET],
            "baseBranchPatterns": ["dev"],
        }
        self.dependabot = {
            "version": 2,
            "updates": [
                {
                    "package-ecosystem": "npm",
                    "directory": "/",
                    "open-pull-requests-limit": 0,
                }
            ],
        }

    def test_central_preset_contract(self):
        update_ownership.validate_central_preset(update_ownership.load_json(PRESET))
        action = ACTION.read_text(encoding="utf-8")
        self.assertIn(".github/update-policy.json", action)
        self.assertIn("--repository-root .", action)
        self.assertIn("UPDATE_POLICY_DEFAULT_BRANCH: ${{ github.event.repository.default_branch }}", action)
        self.assertIn("renovate.json", action)
        self.assertIn(".github/dependabot.yml", action)
        self.assertNotIn("github.token", action)
        self.assertNotIn("secrets.", action)

    def test_weekly_preset_is_checked_by_required_ci(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        commands = [step for step in workflow["jobs"]["CI"]["steps"]
                    if "--central-preset" in step.get("run", "")]
        self.assertEqual(len(commands), 1)
        self.assertNotIn("if", commands[0])
        self.assertNotIn("continue-on-error", commands[0])
        self.assertIn("--weekly-preset renovate-weekly.json", commands[0]["run"])
        self.assertIn("--dev-preset renovate-dev.json", commands[0]["run"])
        valid = subprocess.run(["bash", "-c", commands[0]["run"]], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(valid.returncode, 0, valid.stderr)
        with tempfile.TemporaryDirectory() as directory:
            missing = subprocess.run([sys.executable, str(SCRIPT), "--central-preset", str(PRESET),
                                      "--weekly-preset", str(Path(directory) / "missing.json")], capture_output=True)
            self.assertNotEqual(missing.returncode, 0)

    def test_weekly_alias_has_one_direction_and_no_overrides(self):
        alias = update_ownership.load_json(ROOT / "renovate-weekly.json")
        update_ownership.validate_weekly_preset(alias)
        for overrides in ({"extends": []}, {"extends": [update_ownership.WEEKLY_PRESET]},
                          {"packageRules": []}, {"schedule": ["at any time"]}, {"automerge": True}):
            with self.subTest(overrides=overrides), self.assertRaises(update_ownership.OwnershipError):
                update_ownership.validate_weekly_preset(dict(alias, **overrides))
        central = update_ownership.load_json(PRESET)
        with self.assertRaises(update_ownership.OwnershipError):
            update_ownership.validate_central_preset(dict(central, extends=[update_ownership.WEEKLY_PRESET]))

    def test_weekly_consumer_can_split_only_one_named_package_per_rule(self):
        weekly = dict(self.renovate, extends=[update_ownership.WEEKLY_PRESET])
        rule = {"description": "Roll back the formatter independently", "matchManagers": ["npm"],
                "matchPackageNames": ["@scope/tool"], "matchUpdateTypes": ["minor", "patch", "digest"],
                "groupName": None}
        update_ownership.validate_renovate(weekly, "dev")
        update_ownership.validate_renovate(dict(weekly, packageRules=[rule]), "dev")
        update_ownership.validate_renovate(dict(self.renovate, packageRules=[rule]), "dev")
        with self.assertRaises(update_ownership.OwnershipError):
            update_ownership.validate_renovate(dict(weekly, extends=["local>other/repo:renovate-weekly"]), "dev")
        for key, value in (("matchManagers", ["npm", "cargo"]), ("matchPackageNames", ["*", "pkg"]),
                           ("matchPackageNames", ["/.*/"]), ("matchPackageNames", ["!pkg"]),
                           ("matchPackageNames", ["@some/*"]), ("matchPackageNames", []),
                           ("matchPackageNames", [True]), ("matchManagers", ["*"]), ("matchUpdateTypes", ["major"]),
                           ("groupName", "other"), ("description", " "), ("enabled", True), ("automerge", True),
                           ("minimumReleaseAge", "0 days"), ("schedule", ["at any time"])):
            with self.subTest(key=key, value=value), self.assertRaises(update_ownership.OwnershipError):
                update_ownership.validate_renovate(dict(weekly, packageRules=[dict(rule, **{key: value})]), "dev")

    def run_owned_action(self, root, default_branch="main", env_extra=None):
        step = yaml.safe_load(ACTION.read_text())["runs"]["steps"][0]
        env = dict(
            os.environ,
            GITHUB_ACTION_PATH=str(ACTION.parent),
            UPDATE_POLICY_DEFAULT_BRANCH=default_branch,
            PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
        )
        env.update(env_extra or {})
        return subprocess.run(
            ["bash", "-c", step["run"]], cwd=root, env=env,
            capture_output=True, text=True, timeout=15,
        )

    def test_repository_config_assigns_normal_and_security_owners(self):
        # Exercise REQ-018 through the same policy-selection path as required CI.
        workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
        job = workflow["jobs"]["CI"]
        selected = [step for step in job["steps"] if step.get("uses") == "./actions/ci-update-ownership"]
        self.assertEqual(len(selected), 1, "Required CI must consume the ownership declaration")
        for boundary in (job, selected[0]):
            self.assertNotIn("if", boundary)
            self.assertNotIn("continue-on-error", boundary)
        result = self.run_owned_action(ROOT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_dev_preset_exact_policy(self):
        dev = update_ownership.load_json(ROOT / "renovate-dev.json")
        update_ownership.validate_dev_preset(dev)
        rules = dev["packageRules"]
        self.assertEqual(rules[2]["matchUpdateTypes"], ["minor", "patch"])
        for changes in ({"automerge": True}, {"platformAutomerge": True}, {"osvVulnerabilityAlerts": True},
                        {"extends": [update_ownership.WEEKLY_PRESET]}, {"baseBranchPatterns": ["main", "dev"]},
                        {"vulnerabilityAlerts": {"enabled": 1}}, {"description": None}, {"extra": True},
                        {"ignorePaths": dev["ignorePaths"] + ["**/tests/**"]}, {"ignorePaths": []},
                        {"packageRules": rules[1:]}, {"packageRules": rules[::-1]},
                        {"packageRules": rules[:-1]}, {"packageRules": [rules[-1], *rules[:-1]]}):
            with self.subTest(changes=changes), self.assertRaises(update_ownership.OwnershipError):
                update_ownership.validate_dev_preset(dict(dev, **changes))
        for index, changes in ((0, {"enabled": 0}), (0, {"automerge": True}), (1, {"matchBaseBranches": ["main"]}),
                               (1, {"automergeType": "branch"}), (1, {"platformAutomerge": False}),
                               (1, {"automergeStrategy": "squash"}), (1, {"automerge": 1}),
                               (1, {"updateNotScheduled": False}), (1, {"description": {}}),
                               (2, {"matchManagers": ["npm"]}), (2, {"matchDatasources": ["github-tags"]}),
                               (2, {"matchDepTypes": ["action"]}), (2, {"matchDepTypes": ["workflow"]}),
                               (2, {"matchDepTypes": ["action", "workflow", "docker"]}),
                               (2, {"matchUpdateTypes": rules[2]["matchUpdateTypes"] + ["major"]}),
                               (2, {"matchUpdateTypes": ["minor", "patch", "pin"]}),
                               (2, {"matchUpdateTypes": ["minor", "patch", "digest"]}),
                               (2, {"matchUpdateTypes": ["minor", "patch", "pinDigest"]}),
                               (2, {"minimumReleaseAge": "1 day"}), (3, {"matchUpdateTypes": ["minor"]}),
                               (3, {"automerge": True}), (3, {"groupName": "weekly dependencies"}),
                               (4, {"matchManagers": ["github-actions", "dockerfile"]}),
                               (4, {"matchUpdateTypes": ["digest"]}), (4, {"matchUpdateTypes": ["pinDigest"]}),
                               (4, {"matchUpdateTypes": ["digest", "pinDigest", "pin"]}),
                               (4, {"enabled": False}), (4, {"automerge": True}), (4, {"groupName": "weekly dependencies"})):
            changed = copy.deepcopy(dev)
            changed["packageRules"][index].update(changes)
            with self.subTest(changes=changes), self.assertRaises(update_ownership.OwnershipError):
                update_ownership.validate_dev_preset(changed)

    def test_dev_wrapper_only_admits_documented_pauses(self):
        wrapper = {"extends": [update_ownership.DEV_PRESET]}
        for extra in ({}, {"$schema": "url"}, {"enabled": False}, {"dependencyDashboardApproval": True}):
            update_ownership.validate_renovate(dict(wrapper, **extra), "dev")
        for extra in ({"baseBranchPatterns": ["dev"]}, {"packageRules": []}, {"enabled": True}, {"enabled": 0},
                      {"dependencyDashboardApproval": False}, {"dependencyDashboardApproval": 1}, {"$schema": {}},
                      {"vulnerabilityAlerts": {"enabled": False}}, {"automerge": False}):
            with self.subTest(extra=extra), self.assertRaises(update_ownership.OwnershipError):
                update_ownership.validate_renovate(dict(wrapper, **extra), "dev")
        with self.assertRaisesRegex(update_ownership.OwnershipError, "default branch"):
            update_ownership.validate_renovate(wrapper, "main")

    def test_preset_selects_required_or_forbidden_dependabot_through_action(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".github").mkdir()
            for preset in update_ownership.ORG_PRESETS:
                (root / "renovate.json").write_text(json.dumps({"extends": [preset]}))
                single = self.run_owned_action(root, "dev")
                if preset == update_ownership.DEV_PRESET:
                    self.assertEqual(single.returncode, 0, single.stderr)
                    self.assertIn("single updater", single.stdout)
                else:
                    self.assertNotEqual(single.returncode, 0)
                    self.assertIn("requires a Dependabot", single.stderr)
                for suffix in ("yml", "yaml"):
                    inventory = root / (".github/dependabot." + suffix)
                    inventory.write_text(yaml.safe_dump(self.dependabot))
                    present = self.run_owned_action(root, "dev")
                    if preset == update_ownership.DEV_PRESET:
                        self.assertNotEqual(present.returncode, 0)
                        self.assertIn("two updaters", present.stderr)
                    else:
                        self.assertEqual(present.returncode, 0, present.stderr)
                        inventory.write_text("version: 2")
                        self.assertNotEqual(self.run_owned_action(root, "dev").returncode, 0)
                    inventory.unlink()
            (root / "renovate.json").write_text(json.dumps({"extends": [update_ownership.DEV_PRESET]}))
            policy = root / ".github/update-policy.json"
            policy.write_text(json.dumps(self.policy))
            self.assertEqual(self.run_owned_action(root, "dev").returncode, 0)
            policy.write_text(json.dumps(dict(self.policy, base_branch="main")))
            self.assertNotEqual(self.run_owned_action(root, "dev").returncode, 0)

    def test_github_must_be_a_regular_directory_before_reading_policy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "renovate.json").write_text(json.dumps({"extends": [update_ownership.DEV_PRESET]}))
            github = root / ".github"
            for kind in ("dangling symlink", "directory symlink", "file"):
                with self.subTest(kind=kind):
                    github.unlink(missing_ok=True)
                    if kind == "file":
                        github.touch()
                    else:
                        github.symlink_to(root if kind == "directory symlink" else root / "missing")
                    with self.assertRaisesRegex(update_ownership.OwnershipError, r"^\.github must be a regular directory$"):
                        update_ownership.validate_policy_file(github / "update-policy.json", "dev")
                    result = self.run_owned_action(root, "dev")
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(".github must be a regular directory", result.stderr)

    def test_optional_inventory_cannot_hide_an_ambiguous_or_unreadable_config(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            inventory = root / ".github/dependabot.yaml"
            inventory.parent.mkdir()
            inventory.symlink_to(root / "missing")
            with self.assertRaisesRegex(update_ownership.OwnershipError, "regular file"):
                update_ownership.dependabot_config(root, inventory.with_suffix(".yml"))
            inventory.unlink()
            inventory.touch()
            with self.assertRaisesRegex(update_ownership.OwnershipError, "must be"):
                update_ownership.dependabot_config(root, root / "dependabot.yml")
            inventory.with_suffix(".yml").touch()
            with self.assertRaisesRegex(update_ownership.OwnershipError, "ambiguous"):
                update_ownership.dependabot_config(root, inventory)

    def test_native_and_existing_wrappers_follow_the_hosted_default(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".github").mkdir()
            (root / ".github/dependabot.yml").write_bytes((ROOT / ".github/dependabot.yml").read_bytes())
            for branch in ("main", "dev"):
                for preset in (update_ownership.CENTRAL_PRESET, update_ownership.WEEKLY_PRESET):
                    for overrides in ({}, {"baseBranchPatterns": [branch]}):
                        with self.subTest(branch=branch, preset=preset, overrides=overrides):
                            (root / "renovate.json").write_text(json.dumps({"extends": [preset], **overrides}))
                            result = self.run_owned_action(root, default_branch=branch)
                            self.assertEqual(result.returncode, 0, result.stderr)
                (root / "renovate.json").write_text(json.dumps(dict(self.renovate, baseBranchPatterns=["other"])))
                self.assertNotEqual(self.run_owned_action(root, default_branch=branch).returncode, 0)
            (root / "renovate.json").unlink()
            self.assertNotEqual(self.run_owned_action(root).returncode, 0)

    def test_owned_action_rejects_malformed_or_conflicting_consumer_policy(self):
        policy = {"schema_version": 1, "normal_update_owner": "renovate", "base_branch": "main"}
        cases = [
            ("dangling-link", None),
            ("empty-object", {}),
            ("missing-owner", {key: value for key, value in policy.items() if key != "normal_update_owner"}),
            ("other-owner", dict(policy, normal_update_owner="dependabot")),
            ("wrong-base", dict(policy, base_branch="dev")),
            ("unknown-field", dict(policy, skip_validation=True)),
            ("invalid-profile", dict(policy, runtime_profile=None)),
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".github").mkdir()
            (root / "renovate.json").write_text(json.dumps(dict(self.renovate, baseBranchPatterns=["main"])))
            (root / ".github" / "dependabot.yml").write_text(yaml.safe_dump(self.dependabot))
            declaration = root / ".github" / "update-policy.json"
            declaration.write_text(json.dumps(policy))
            result = self.run_owned_action(root)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            for name, invalid in cases:
                with self.subTest(case=name):
                    if invalid is None:
                        declaration.unlink()
                        declaration.symlink_to(root / "missing-policy.json")
                    else:
                        declaration.unlink(missing_ok=True)
                        declaration.write_text(json.dumps(invalid))
                    result = self.run_owned_action(root)
                    self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn("Update ownership validation failed", result.stderr)

    def test_owned_action_isolates_python_startup_and_preserves_policy_refusal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "consumer"
            (root / ".github").mkdir(parents=True)
            policy = {"schema_version": 1, "normal_update_owner": "renovate", "base_branch": "main"}
            declaration = root / ".github/update-policy.json"
            declaration.write_text(json.dumps(policy))
            (root / "renovate.json").write_text(json.dumps(
                dict(self.renovate, baseBranchPatterns=["main"])))
            (root / ".github/dependabot.yml").write_text(yaml.safe_dump(self.dependabot))
            startup = Path(directory) / "startup"
            startup.mkdir()
            sentinel = Path(directory) / "startup-executed"
            (startup / "sitecustomize.py").write_text(
                "from pathlib import Path\nPath(" + repr(str(sentinel)) + ").touch()\n")
            result = self.run_owned_action(root, env_extra={"PYTHONPATH": str(startup)})
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse(sentinel.exists(), "consumer-controlled Python startup executed")
            declaration.write_text("invalid JSON")
            result = self.run_owned_action(root, env_extra={"PYTHONPATH": str(startup)})
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Update ownership validation failed", result.stderr)
            self.assertFalse(sentinel.exists())

    def test_runtime_profile_is_optional_only_for_the_update_gate(self):
        policy = {key: value for key, value in self.policy.items() if key != "runtime_profile"}
        self.assertEqual(update_ownership.validate_policy(policy), ("renovate", "dev", None))
        for invalid in (None, "", [], 7):
            with self.subTest(profile=invalid), self.assertRaises(update_ownership.OwnershipError):
                update_ownership.validate_policy(dict(policy, runtime_profile=invalid))

    def test_copyable_templates_preserve_security_only_dependabot(self):
        templates = sorted((ROOT / "templates" / "dependabot").glob("*.yml"))
        self.assertTrue(templates, "No dependency templates found")
        for template in templates:
            with self.subTest(template=template.name):
                update_ownership.validate_security_only_dependabot(
                    update_ownership.load_yaml(template)
                )

    def test_renovate_ownership_contract_passes(self):
        owner, base, profile = update_ownership.validate_policy(self.policy)
        self.assertEqual((owner, base, profile), ("renovate", "dev", "node-24-site"))
        update_ownership.validate_renovate(self.renovate, base)
        update_ownership.validate_security_only_dependabot(self.dependabot)

    def test_policy_rejects_another_normal_update_owner(self):
        with self.assertRaisesRegex(update_ownership.OwnershipError, "normal_update_owner must be renovate"):
            update_ownership.validate_policy(dict(self.policy, normal_update_owner="dependabot"))

    def test_local_renovate_policy_override_fails(self):
        # Even a local disable is an override of centrally owned policy.
        for key, value in (
            ("automerge", False),
            ("automerge", True),
            ("platformAutomerge", False),
        ):
            with self.subTest(key=key, value=value):
                config = copy.deepcopy(self.renovate)
                config[key] = value
                with self.assertRaisesRegex(update_ownership.OwnershipError, "forbidden policy overrides"):
                    update_ownership.validate_renovate(config, "dev")

    def test_wrong_preset_or_base_fails(self):
        config = copy.deepcopy(self.renovate)
        config["extends"] = ["config:recommended"]
        with self.assertRaisesRegex(update_ownership.OwnershipError, "must extend only"):
            update_ownership.validate_renovate(config, "dev")
        config = copy.deepcopy(self.renovate)
        config["baseBranchPatterns"] = ["main"]
        with self.assertRaisesRegex(update_ownership.OwnershipError, "baseBranchPatterns"):
            update_ownership.validate_renovate(config, "dev")
        update_ownership.validate_default_branch("dev", "dev")
        with self.assertRaisesRegex(update_ownership.OwnershipError, "must equal repository default branch"):
            update_ownership.validate_default_branch("dev", "main")

    def test_dependabot_normal_update_capacity_or_explicit_target_fails(self):
        config = copy.deepcopy(self.dependabot)
        config["updates"][0]["open-pull-requests-limit"] = 1
        with self.assertRaisesRegex(update_ownership.OwnershipError, "must have open-pull-requests-limit: 0"):
            update_ownership.validate_security_only_dependabot(config)
        config = copy.deepcopy(self.dependabot)
        config["updates"][0]["target-branch"] = "dev"
        with self.assertRaisesRegex(update_ownership.OwnershipError, "must omit target-branch"):
            update_ownership.validate_security_only_dependabot(config)

    def test_duplicate_dependabot_block_fails(self):
        config = copy.deepcopy(self.dependabot)
        config["updates"].append(copy.deepcopy(config["updates"][0]))
        with self.assertRaisesRegex(update_ownership.OwnershipError, "repeats update block"):
            update_ownership.validate_security_only_dependabot(config)

    def test_central_preset_keeps_runtime_projections_read_only(self):
        config = update_ownership.load_json(PRESET)
        projection_rule = next(rule for rule in config["packageRules"] if rule.get("matchManagers") == ["mise", "nodenv"])
        self.assertIs(projection_rule["enabled"], False)
        self.assertEqual(config["lockFileMaintenance"], {"enabled": False})

        for key, value in (("enabled", True), ("matchManagers", ["mise"]), ("matchManagers", ["mise", "npm"]), ("enabled", 0)):
            with self.subTest(key=key, value=value):
                changed = copy.deepcopy(config)
                changed["packageRules"][0][key] = value
                with self.assertRaises(update_ownership.OwnershipError):
                    update_ownership.validate_central_preset(changed)

    def test_central_preset_requires_scoped_rust_compiler_exclusions(self):
        valid = update_ownership.load_json(PRESET)
        image_managers = ["dockerfile", "docker-compose", "github-actions"]
        same_tag_pins = ["pin", "pinDigest", "digest"]
        for datasource, managers, update_types, altered_scope in (
            ("rust-version", [], None, {"matchManagers": ["github-actions", "rust-toolchain"]}),
            ("docker", image_managers, ["*"], {"matchPackageNames": ["/rust$/"]}),
            ("docker", image_managers, same_tag_pins, {"matchCurrentValue": "/.*/"}),
        ):
            exact_tag = update_types == same_tag_pins
            index = next(
                i for i, rule in enumerate(valid["packageRules"])
                if rule.get("matchDatasources") == [datasource] and ("matchCurrentValue" in rule) == exact_tag
            )
            rule = valid["packageRules"][index]
            self.assertEqual(rule.get("matchManagers"), managers or None)
            self.assertEqual(rule.get("matchUpdateTypes"), update_types)
            self.assertIs(rule["enabled"], exact_tag)
            missing = copy.deepcopy(valid)
            del missing["packageRules"][index]
            with self.subTest(datasource=datasource), self.assertRaisesRegex(
                update_ownership.OwnershipError, "missing required rules"
            ):
                update_ownership.validate_central_preset(missing)

            changes = [
                altered_scope, {"enabled": not exact_tag}, {"matchUpdateTypes": ["patch"]},
                {"matchDatasources": [datasource, "crate"]}, {"matchDepTypes": ["uses-with"]},
                {"matchUpdateTypes": [*(update_types or []), "replacement"]},
                {"matchManagers": [*managers, "kubernetes"]},
            ]
            if exact_tag:
                changes.extend([
                    {"matchUpdateTypes": same_tag_pins[:-1]}, {"matchJsonata": ["true"]},
                    {"schedule": ["* 0-5 * * 2"]}, {"groupName": "weekly dependencies"},
                    {"minimumReleaseAge": "3 days"},
                ])
            for manager in managers:
                changes.append({"matchManagers": [name for name in managers if name != manager]})
            for change in changes:
                with self.subTest(datasource=datasource, change=change):
                    changed = copy.deepcopy(valid)
                    changed["packageRules"][index].update(change)
                    with self.assertRaises(update_ownership.OwnershipError):
                        update_ownership.validate_central_preset(changed)

            required = ["matchDatasources", "enabled"]
            if datasource == "docker":
                required.extend(["matchManagers", "matchPackageNames", "matchUpdateTypes"])
            if exact_tag:
                required.extend(["matchCurrentValue", "matchJsonata", "schedule", "groupName"])
            for key in required:
                with self.subTest(datasource=datasource, exact_tag=exact_tag, removed=key):
                    changed = copy.deepcopy(valid)
                    del changed["packageRules"][index][key]
                    with self.assertRaises(update_ownership.OwnershipError):
                        update_ownership.validate_central_preset(changed)

            for position in (-1, len(valid["packageRules"])):
                with self.subTest(datasource=datasource, position=position):
                    changed = copy.deepcopy(valid)
                    rules = changed["packageRules"]
                    moved = rules.pop(index)
                    rules.insert(position, moved)
                    with self.assertRaises(update_ownership.OwnershipError):
                        update_ownership.validate_central_preset(changed)

    def test_rust_image_pin_rule_must_follow_weekly_batch_and_image_exclusion(self):
        config = update_ownership.load_json(PRESET)
        rules = config["packageRules"]
        pin = next(rule for rule in rules if "matchCurrentValue" in rule)
        weekly = next(rule for rule in rules if rule.get("groupSlug") == "weekly-dependencies")
        exclusion = next(rule for rule in rules if rule.get("matchDatasources") == ["docker"] and not rule["enabled"])
        for later in (weekly, exclusion):
            with self.subTest(rule=later["description"]):
                reordered = [rule for rule in rules if rule != later]
                reordered.insert(reordered.index(pin) + 1, later)
                with self.assertRaisesRegex(update_ownership.OwnershipError, "must precede the exact Rust image pin"):
                    update_ownership.validate_central_preset(dict(config, packageRules=reordered))

    def test_rust_compiler_image_tags(self):
        config = update_ownership.load_json(PRESET)
        rule = next(rule for rule in config["packageRules"] if "matchCurrentValue" in rule)
        pattern = re.compile(rule["matchCurrentValue"][1:-1])
        for tag in ("1.100.0", "1.100.0-slim-trixie", "1.100.0-alpine3.22"):
            with self.subTest(tag=tag):
                self.assertRegex(tag, pattern)
        for tag in ("", "1", "1.85", "latest", "slim", "alpine", "stable", "1.85-slim", "v1.85.0",
                    "1.85.0.1", "1.85.0-", "1.85.0--slim", "1.85.0-SLIM", "sha256:" + "a" * 64):
            with self.subTest(tag=tag):
                self.assertNotRegex(tag, pattern)

    def test_rust_compiler_image_package_names(self):
        config = update_ownership.load_json(PRESET)
        image_rule = next(rule for rule in config["packageRules"] if rule.get("matchDatasources") == ["docker"])
        pattern = re.compile(image_rule["matchPackageNames"][0][1:-1])
        namespaces = (
            "", "library/", "rustlang/", "amd64/", "arm32v7/", "arm64v8/",
            "i386/", "ppc64le/", "riscv64/", "s390x/",
        )
        for host in ("", "docker.io/", "index.docker.io/", "registry-1.docker.io/",
                     "mirror.gcr.io/", "public.ecr.aws/docker/"):
            for namespace in namespaces:
                with self.subTest(host=host, namespace=namespace):
                    self.assertRegex(host + namespace + "rust", pattern)
        for name in (
            "postgres", "debian", "ghcr.io/org/rust", "ghcr.io/library/rust", "rust-lang/rust", "rustfmt",
            "mirror.gcr.io/org/rust", "public.ecr.aws/other/library/rust", "registry.example/library/rust",
            "arm32v5/rust", "arm32v6/rust", "mips64le/rust",
        ):
            with self.subTest(name=name):
                self.assertNotRegex(name, pattern)

    def test_central_preset_permits_proposals_with_merging_disabled(self):
        config = update_ownership.load_json(PRESET)
        self.assertIs(config["automerge"], False)
        self.assertIs(config["platformAutomerge"], False)
        cooldowns = [rule for rule in config["packageRules"] if "minimumReleaseAge" in rule]
        self.assertEqual(len(cooldowns), 3)
        self.assertEqual(
            {rule["matchUpdateTypes"][0]: rule["minimumReleaseAge"] for rule in cooldowns},
            {"patch": "3 days", "minor": "7 days", "major": "30 days"},
        )
        update_ownership.validate_central_preset(config)

        # Descriptive prose and the order of non-overlapping cooldowns do not
        # change policy. Keep the two final ownership exclusions in place.
        config.pop("$schema")
        config["description"] = "Normal update proposals for human review and merge"
        for rule in config["packageRules"]:
            rule.pop("description", None)
        config["packageRules"][:4] = reversed(config["packageRules"][:4])
        update_ownership.validate_central_preset(config)

    def test_weekly_rule_owns_timing_and_grouping_for_all_managers(self):
        valid = update_ownership.load_json(PRESET)
        rules = valid["packageRules"]
        weekly = next(rule for rule in rules if rule.get("groupSlug") == "weekly-dependencies")
        self.assertEqual([rule for rule in rules if rule.get("groupName")], [weekly])
        ungrouped = [rule["matchUpdateTypes"] for rule in rules if "groupName" in rule and rule["groupName"] is None]
        self.assertCountEqual(ungrouped, [["major"], ["pin", "pinDigest", "digest"]])
        for key, value in (
            ("schedule", ["* * * * 2"]), ("matchUpdateTypes", ["patch"]),
            ("matchManagers", ["npm"]), ("updateNotScheduled", 0), ("updateNotScheduled", True),
            ("groupSlug", "other"), ("minimumReleaseAge", "0 days"), ("enabled", True),
            ("group", {"automerge": True}),
        ):
            with self.subTest(key=key, value=value), self.assertRaises(update_ownership.OwnershipError):
                config = copy.deepcopy(valid)
                config["packageRules"][rules.index(weekly)][key] = value
                update_ownership.validate_central_preset(config)
        for index, rule in enumerate(rules):
            if "groupName" in rule:
                for change in ("remove", "duplicate", "change group"):
                    with self.subTest(change=change, index=index), self.assertRaises(update_ownership.OwnershipError):
                        config = copy.deepcopy(valid)
                        if change == "remove":
                            config["packageRules"].pop(index)
                        elif change == "duplicate":
                            config["packageRules"].insert(index, rule)
                        else:
                            config["packageRules"][index]["groupName"] = "linting"
                        update_ownership.validate_central_preset(config)

    def test_central_preset_requires_explicit_boolean_merge_disables(self):
        valid = update_ownership.load_json(PRESET)
        for key in ("automerge", "platformAutomerge"):
            config = copy.deepcopy(valid)
            config.pop(key)
            with self.subTest(key=key, missing=True), self.assertRaises(update_ownership.OwnershipError):
                update_ownership.validate_central_preset(config)
            for value in (True, 0, 1, None, "false", [], {}):
                with self.subTest(key=key, value=value):
                    config = copy.deepcopy(valid)
                    config[key] = value
                    with self.assertRaises(update_ownership.OwnershipError):
                        update_ownership.validate_central_preset(config)

    def test_central_preset_rejects_merge_overrides_in_every_rule_scope(self):
        valid = update_ownership.load_json(PRESET)
        controls = {
            "automerge": True,
            "platformAutomerge": True,
            "automergeType": "branch",
            "automergeSchedule": ["at any time"],
            "automergeStrategy": "merge-commit",
            "autoApprove": True,
        }
        for key, value in controls.items():
            for scope in ("cooldown", "exclusion", "catch-all", "manager", "multiple-update-types"):
                with self.subTest(key=key, scope=scope):
                    config = copy.deepcopy(valid)
                    if scope == "cooldown":
                        config["packageRules"][1][key] = value
                    elif scope == "exclusion":
                        config["packageRules"][0][key] = value
                    else:
                        rule = {key: value}
                        if scope == "manager":
                            rule["matchManagers"] = ["npm"]
                        elif scope == "multiple-update-types":
                            rule["matchUpdateTypes"] = ["patch", "minor"]
                        # Insert before the final exclusions so their ordering
                        # cannot be the reason an unsafe rule fails.
                        config["packageRules"].insert(-2, rule)
                    with self.assertRaises(update_ownership.OwnershipError):
                        update_ownership.validate_central_preset(config)
            if key not in {"automerge", "platformAutomerge"}:
                config = copy.deepcopy(valid)
                config[key] = value
                with self.subTest(key=key, scope="root"), self.assertRaises(update_ownership.OwnershipError):
                    update_ownership.validate_central_preset(config)

        for key in ("automerge", "platformAutomerge"):
            config = copy.deepcopy(valid)
            config["packageRules"][1][key] = False
            with self.subTest(key=key, local_disable=True), self.assertRaises(update_ownership.OwnershipError):
                update_ownership.validate_central_preset(config)

    def test_central_preset_rejects_nested_and_inherited_overrides(self):
        valid = update_ownership.load_json(PRESET)
        mutations = [
            ("extends", ["config:recommended", ":automergeAll"]),
            ("npm", {"automerge": True}),
            ("patch", {"platformAutomerge": True}),
            ("vulnerabilityAlerts", {"enabled": False, "automerge": True}),
            ("lockFileMaintenance", {"enabled": False, "extends": [":automergeAll"]}),
        ]
        for key, value in mutations:
            with self.subTest(key=key):
                config = copy.deepcopy(valid)
                config[key] = value
                with self.assertRaises(update_ownership.OwnershipError):
                    update_ownership.validate_central_preset(config)
        for key, value in (
            ("extends", [":automergeAll"]),
            ("packageRules", [{"automerge": True}]),
            ("patch", {"automerge": True}),
        ):
            with self.subTest(rule_key=key):
                config = copy.deepcopy(valid)
                config["packageRules"][1][key] = value
                with self.assertRaises(update_ownership.OwnershipError):
                    update_ownership.validate_central_preset(config)

    def test_central_preset_rejects_missing_duplicate_and_weakened_cooldowns(self):
        valid = update_ownership.load_json(PRESET)
        for index in (1, 2, 3):
            for mutation in ("missing", "duplicate", "age", "restricted-matcher", "multiple-types"):
                with self.subTest(index=index, mutation=mutation):
                    config = copy.deepcopy(valid)
                    if mutation == "missing":
                        config["packageRules"].pop(index)
                    elif mutation == "duplicate":
                        config["packageRules"].insert(-2, copy.deepcopy(config["packageRules"][index]))
                    elif mutation == "age":
                        config["packageRules"][index]["minimumReleaseAge"] = "0 days"
                    elif mutation == "restricted-matcher":
                        config["packageRules"][index]["matchManagers"] = ["npm"]
                    else:
                        config["packageRules"][index]["matchUpdateTypes"] = ["patch", "minor", "major"]
                    with self.assertRaises(update_ownership.OwnershipError):
                        update_ownership.validate_central_preset(config)

    def test_central_preset_rejects_unadmitted_and_trailing_rules(self):
        valid = update_ownership.load_json(PRESET)
        for rule in (None, [], {}, {"enabled": True}, {"matchUpdateTypes": ["digest"], "automerge": True}):
            for insertion in (-2, len(valid["packageRules"])):
                with self.subTest(rule=rule, insertion=insertion):
                    config = copy.deepcopy(valid)
                    config["packageRules"].insert(insertion, rule)
                    with self.assertRaises(update_ownership.OwnershipError):
                        update_ownership.validate_central_preset(config)

    def test_central_preset_keeps_node_engine_on_runtime_profile_authority(self):
        valid = update_ownership.load_json(PRESET)
        matching = [
            rule
            for rule in valid["packageRules"]
            if rule.get("matchManagers") == ["npm"]
            and rule.get("matchDepTypes") == ["engines"]
            and rule.get("matchPackageNames") == ["node"]
        ]
        self.assertEqual(len(matching), 1)
        self.assertIs(matching[0]["enabled"], False)
        self.assertEqual(valid["packageRules"].index(matching[0]), len(valid["packageRules"]) - 2)

        mutations = []
        enabled = copy.deepcopy(valid)
        enabled["packageRules"][-2]["enabled"] = True
        mutations.append(enabled)
        missing = copy.deepcopy(valid)
        missing["packageRules"].pop(-2)
        mutations.append(missing)
        duplicate = copy.deepcopy(valid)
        duplicate["packageRules"].insert(-1, copy.deepcopy(duplicate["packageRules"][-2]))
        mutations.append(duplicate)
        early = copy.deepcopy(valid)
        early["packageRules"].insert(0, early["packageRules"].pop(-2))
        mutations.append(early)
        later_override = copy.deepcopy(valid)
        later_override["packageRules"].insert(
            -1,
            {
                "matchManagers": ["npm"],
                "matchDepTypes": ["engines"],
                "enabled": True,
            },
        )
        mutations.append(later_override)

        for config in mutations:
            with self.subTest(config=config), self.assertRaises(update_ownership.OwnershipError):
                update_ownership.validate_central_preset(config)

    def test_central_preset_keeps_first_party_actions_owned_by_human_main_merges(self):
        valid = update_ownership.load_json(PRESET)
        matching = [
            rule
            for rule in valid["packageRules"]
            if rule.get("matchManagers") == ["github-actions"]
            and rule.get("matchPackageNames") == ["ForgingAlpha/.github"]
        ]
        self.assertEqual(len(matching), 1)
        self.assertIs(matching[0]["enabled"], False)

        mutations = []
        enabled = copy.deepcopy(valid)
        enabled["packageRules"][-1]["enabled"] = True
        mutations.append(enabled)
        missing = copy.deepcopy(valid)
        missing["packageRules"].pop()
        mutations.append(missing)
        duplicate = copy.deepcopy(valid)
        duplicate["packageRules"].append(copy.deepcopy(duplicate["packageRules"][-1]))
        mutations.append(duplicate)
        early = copy.deepcopy(valid)
        early["packageRules"].insert(0, early["packageRules"].pop())
        mutations.append(early)
        later_override = copy.deepcopy(valid)
        later_override["packageRules"].append(
            {
                "matchManagers": ["github-actions"],
                "enabled": True,
            }
        )
        mutations.append(later_override)

        for config in mutations:
            with self.subTest(config=config), self.assertRaises(update_ownership.OwnershipError):
                update_ownership.validate_central_preset(config)

    def test_central_preset_rejects_weakened_pinning_cadence_and_bounds(self):
        valid = update_ownership.load_json(PRESET)
        mutations = {
            "extends": [],
            "dependencyDashboard": False,
            "timezone": "UTC",
            "schedule": ["before 4am on monday"],
            "prConcurrentLimit": 50,
            "prHourlyLimit": 20,
            "rebaseWhen": "never",
            "rangeStrategy": "auto",
            "pinDigests": False,
            "semanticCommits": "disabled",
            "internalChecksFilter": "flexible",
        }
        for key, value in mutations.items():
            with self.subTest(key=key):
                config = copy.deepcopy(valid)
                config[key] = value
                with self.assertRaises(update_ownership.OwnershipError):
                    update_ownership.validate_central_preset(config)

    def test_exactly_one_canonical_repository_config_is_required(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            canonical = root / "renovate.json"
            canonical.write_text(json.dumps(self.renovate), encoding="utf-8")
            update_ownership.validate_config_files(root, canonical)

            alternate = root / ".github" / "renovate.json5"
            alternate.parent.mkdir()
            alternate.write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(update_ownership.OwnershipError, "alternate Renovate config files"):
                update_ownership.validate_config_files(root, canonical)

    def test_absolute_renovate_path_through_symlinked_repository_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repo"
            root.mkdir()
            alias = root.with_name("alias")
            alias.symlink_to(root, target_is_directory=True)
            canonical = alias / "renovate.json"
            canonical.write_text(json.dumps(self.renovate))
            update_ownership.validate_config_files(alias, canonical)
            canonical.rename(root / "other.json")
            canonical.symlink_to(root / "other.json")
            with self.assertRaisesRegex(update_ownership.OwnershipError, "one regular file"):
                update_ownership.validate_config_files(alias, canonical)

    def test_every_official_alternate_config_name_is_rejected(self):
        for relative in update_ownership.ALTERNATE_RENOVATE_CONFIGS:
            with self.subTest(relative=relative), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                canonical = root / "renovate.json"
                canonical.write_text(json.dumps(self.renovate), encoding="utf-8")
                alternate = root / relative
                alternate.parent.mkdir(parents=True, exist_ok=True)
                alternate.write_text("{}", encoding="utf-8")
                with self.assertRaisesRegex(update_ownership.OwnershipError, relative.replace(".", r"\.")):
                    update_ownership.validate_config_files(root, canonical)

    def test_package_json_renovate_key_and_symlinked_canonical_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            canonical = root / "renovate.json"
            canonical.write_text(json.dumps(self.renovate), encoding="utf-8")
            (root / "package.json").write_text('{"renovate": {}}', encoding="utf-8")
            with self.assertRaisesRegex(update_ownership.OwnershipError, "package.json renovate"):
                update_ownership.validate_config_files(root, canonical)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "config-target.json"
            target.write_text(json.dumps(self.renovate), encoding="utf-8")
            canonical = root / "renovate.json"
            canonical.symlink_to(target)
            with self.assertRaisesRegex(update_ownership.OwnershipError, "one regular file"):
                update_ownership.validate_config_files(root, canonical)


if __name__ == "__main__":
    unittest.main()
