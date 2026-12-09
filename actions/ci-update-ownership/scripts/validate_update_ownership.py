#!/usr/bin/env python3
"""Require zero-limit Dependabot inventory for renovate-config and renovate-weekly.

Repositories using renovate-dev must omit the Dependabot config.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any

import yaml

CENTRAL_PRESET = "local>ForgingAlpha/.github:renovate-config"
WEEKLY_PRESET = "local>ForgingAlpha/.github:renovate-weekly"
DEV_PRESET = "local>ForgingAlpha/.github:renovate-dev"
DEV_IGNORED_DIRS = ("node_modules", "bower_components", "vendor", "examples")
ORG_PRESETS = (CENTRAL_PRESET, WEEKLY_PRESET, DEV_PRESET)
ROUTINE_TYPES = ["minor", "patch", "digest"]
REQUIRED_POLICY_KEYS = {"schema_version", "normal_update_owner", "base_branch"}
ALLOWED_POLICY_KEYS = REQUIRED_POLICY_KEYS | {"runtime_profile"}
ALLOWED_RENOVATE_KEYS = {"$schema", "extends", "baseBranchPatterns"}
ALTERNATE_RENOVATE_CONFIGS = (
    "renovate.jsonc",
    "renovate.json5",
    ".github/renovate.json",
    ".github/renovate.jsonc",
    ".github/renovate.json5",
    ".gitlab/renovate.json",
    ".gitlab/renovate.jsonc",
    ".gitlab/renovate.json5",
    ".renovaterc",
    ".renovaterc.json",
    ".renovaterc.jsonc",
    ".renovaterc.json5",
)


class OwnershipError(ValueError):
    """Raised when update ownership is missing, overlapping, or unsafe."""


def load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise OwnershipError(f"could not read valid JSON from {path}: {error}") from error
    if not isinstance(value, dict):
        raise OwnershipError(f"{path} must contain a JSON object")
    return value


def load_yaml(path: Path) -> dict[str, Any]:
    try:
        value = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as error:
        raise OwnershipError(f"could not read valid YAML from {path}: {error}") from error
    if not isinstance(value, dict):
        raise OwnershipError(f"{path} must contain a YAML object")
    return value


def validate_policy(policy: dict[str, Any]) -> tuple[str, str, str | None]:
    if not REQUIRED_POLICY_KEYS <= set(policy) or set(policy) - ALLOWED_POLICY_KEYS:
        raise OwnershipError("update policy requires schema_version, normal_update_owner, base_branch, and only optional runtime_profile")
    if policy["schema_version"] != 1:
        raise OwnershipError("update policy schema_version must be 1")
    owner = policy["normal_update_owner"]
    if owner != "renovate":
        raise OwnershipError("normal_update_owner must be renovate; Renovate owns normal version updates")
    base = policy["base_branch"]
    if not isinstance(base, str) or not base or base.startswith("refs/") or "/" in base:
        raise OwnershipError("base_branch must be a simple branch name")
    profile = policy.get("runtime_profile")
    if "runtime_profile" in policy and (not isinstance(profile, str) or not profile):
        raise OwnershipError("runtime_profile, when supplied, must name the centrally assigned profile")
    return owner, base, profile


def admitted_preset(config: dict[str, Any]) -> str | None:
    return next((preset for preset in ORG_PRESETS if config.get("extends") == [preset]), None)


def validate_dev_wrapper(config: dict[str, Any]) -> None:
    if set(config) - {"extends", "$schema", "enabled", "dependencyDashboardApproval"}:
        raise OwnershipError("renovate-dev wrapper contains forbidden policy overrides")
    if (not isinstance(config.get("$schema", ""), str) or config.get("enabled", False) is not False
            or config.get("dependencyDashboardApproval", True) is not True):
        raise OwnershipError("renovate-dev permits only a schema string, enabled: false and dependencyDashboardApproval: true")


def validate_renovate(config: dict[str, Any], base: str) -> str:
    preset = admitted_preset(config)
    if not preset:
        raise OwnershipError(f"repository Renovate config must extend only one of {', '.join(ORG_PRESETS)}")
    if preset == DEV_PRESET:
        if base != "dev":
            raise OwnershipError("renovate-dev requires dev as the repository default branch")
        validate_dev_wrapper(config)
        return preset
    unexpected = set(config) - ALLOWED_RENOVATE_KEYS - {"packageRules"}
    if unexpected:
        raise OwnershipError(f"repository Renovate config contains forbidden policy overrides: {', '.join(sorted(unexpected))}")
    if "packageRules" in config:
        validate_independent_updates(config["packageRules"])
    if "baseBranchPatterns" in config and config["baseBranchPatterns"] != [base]:
        raise OwnershipError(f"repository Renovate baseBranchPatterns must be exactly [{base!r}]")
    return preset


def validate_independent_updates(rules: Any) -> None:
    if not isinstance(rules, list):
        raise OwnershipError("weekly split exceptions must be an array of package rules")
    for rule in rules:
        keys = {"description", "matchManagers", "matchPackageNames", "matchUpdateTypes", "groupName"}
        if not isinstance(rule, dict) or set(rule) != keys:
            raise OwnershipError("a weekly split exception may only ungroup one named package and manager")
        for field, literal in (("matchManagers", r"[a-z][a-z0-9-]*"),
                               ("matchPackageNames", r"[@A-Za-z0-9][A-Za-z0-9@._:/+-]*")):
            names = rule[field]
            if not isinstance(names, list) or len(names) != 1:
                raise OwnershipError(f"a weekly split exception needs exactly one {field} entry")
            if not isinstance(names[0], str) or not re.fullmatch(literal, names[0]):
                raise OwnershipError(f"a weekly split exception needs a literal {field} entry")
        if rule["matchUpdateTypes"] != ROUTINE_TYPES or rule["groupName"] is not None:
            raise OwnershipError("weekly split exceptions must only ungroup minor, patch and digest updates")
        if not isinstance(rule["description"], str) or not rule["description"].strip():
            raise OwnershipError("document the independent test or rollback reason in the split exception")


def validate_default_branch(base: str, default_branch: str) -> None:
    if base != default_branch:
        raise OwnershipError(
            f"update policy base_branch {base!r} must equal repository default branch {default_branch!r}"
        )


def validate_config_files(repository_root: Path, canonical_path: Path) -> None:
    root = repository_root.resolve()
    canonical = (canonical_path.parent.resolve() / canonical_path.name
                 if canonical_path.is_absolute() else root / canonical_path)
    if canonical != root / "renovate.json" or not canonical.is_file() or canonical.is_symlink():
        raise OwnershipError("canonical renovate.json must be one regular file at the repository root")
    alternates = [relative for relative in ALTERNATE_RENOVATE_CONFIGS if os.path.lexists(root / relative)]
    if alternates:
        raise OwnershipError(
            "alternate Renovate config files are forbidden because Renovate uses only the first match: "
            + ", ".join(alternates)
        )
    package_json = root / "package.json"
    if os.path.lexists(package_json):
        package = load_json(package_json)
        if "renovate" in package:
            raise OwnershipError("deprecated package.json renovate configuration is forbidden")


def validate_security_only_dependabot(config: dict[str, Any]) -> None:
    if config.get("version") != 2:
        raise OwnershipError("Dependabot config version must be 2")
    updates = config.get("updates")
    if not isinstance(updates, list) or not updates:
        raise OwnershipError("security-only Dependabot config must retain update blocks for alert remediation")
    identities: set[tuple[str, tuple[str, ...]]] = set()
    for index, raw_update in enumerate(updates):
        if not isinstance(raw_update, dict):
            raise OwnershipError(f"Dependabot update block {index} must be an object")
        ecosystem = raw_update.get("package-ecosystem")
        if not isinstance(ecosystem, str) or not ecosystem:
            raise OwnershipError(f"Dependabot update block {index} has no package ecosystem")
        directories = raw_update.get("directories")
        directory = raw_update.get("directory")
        if directories is None and isinstance(directory, str):
            directories = [directory]
        if not isinstance(directories, list) or not directories or not all(isinstance(item, str) and item for item in directories):
            raise OwnershipError(f"Dependabot update block {ecosystem} must name one or more directories")
        identity = (ecosystem, tuple(directories))
        if identity in identities:
            raise OwnershipError(f"Dependabot repeats update block {ecosystem} {directories}")
        identities.add(identity)
        if raw_update.get("open-pull-requests-limit") != 0:
            raise OwnershipError(f"Dependabot {ecosystem} normal version updates must have open-pull-requests-limit: 0")
        if "target-branch" in raw_update:
            raise OwnershipError(
                f"Dependabot {ecosystem} must omit target-branch so this block customizes default-branch security updates"
            )


def validate_central_preset(config: dict[str, Any]) -> None:
    expected_values = {
        "extends": ["config:recommended"],
        "automerge": False,
        "platformAutomerge": False,
        "dependencyDashboard": True,
        "timezone": "America/New_York",
        "schedule": ["at any time"],
        "prConcurrentLimit": 5,
        "prHourlyLimit": 2,
        "rebaseWhen": "behind-base-branch",
        "rangeStrategy": "pin",
        "pinDigests": True,
        "semanticCommits": "enabled",
    }
    # Admit only the centrally owned policy shapes. A new Renovate option or
    # rule requires a corresponding policy review and validator change; unknown
    # manager blocks, presets, and nested overrides must not bypass this gate.
    allowed_keys = set(expected_values) | {
        "$schema", "description", "internalChecksFilter", "vulnerabilityAlerts",
        "osvVulnerabilityAlerts", "lockFileMaintenance", "packageRules",
    }
    unexpected = set(config) - allowed_keys
    if unexpected:
        raise OwnershipError(f"central Renovate preset contains unadmitted options: {', '.join(sorted(unexpected))}")
    for key in ("$schema", "description"):
        if key in config and not isinstance(config[key], str):
            raise OwnershipError(f"central Renovate preset {key} must be a string")
    mismatches = {
        key: {"expected": expected, "actual": config.get(key)}
        for key, expected in expected_values.items()
        if type(config.get(key)) is not type(expected) or config.get(key) != expected
    }
    if mismatches:
        raise OwnershipError(f"central Renovate preset policy values differ: {mismatches}")
    if config.get("internalChecksFilter") != "strict":
        raise OwnershipError("central Renovate preset must use strict internal checks")
    for key in ("vulnerabilityAlerts", "lockFileMaintenance"):
        setting = config.get(key)
        if not isinstance(setting, dict) or set(setting) != {"enabled"} or setting["enabled"] is not False:
            raise OwnershipError(f"central Renovate preset must disable {key} without overrides")
    if config.get("osvVulnerabilityAlerts") is not False:
        raise OwnershipError("central Renovate preset must disable vulnerability remediation")
    rules = config.get("packageRules")
    if not isinstance(rules, list):
        raise OwnershipError("central Renovate preset must define package rules")
    rust_images = {
        "matchManagers": ["dockerfile", "docker-compose", "github-actions"],
        "matchDatasources": ["docker"],
        "matchPackageNames": [
            r"/^(?:(?:(?:index|registry-1)\.)?docker\.io\/|mirror\.gcr\.io\/|public\.ecr\.aws\/docker\/)?"
            r"(?:(?:library|rustlang|amd64|arm32v7|arm64v8|i386|ppc64le|riscv64|s390x)\/)?rust$/"
        ],
    }
    admitted_rules = {
        update_type: {"matchUpdateTypes": [update_type], "minimumReleaseAge": age}
        for update_type, age in {"patch": "3 days", "minor": "7 days", "major": "30 days"}.items()
    }
    admitted_rules.update({
        "runtime projections": {"matchManagers": ["mise", "nodenv"], "enabled": False},
        "separate majors": {"matchUpdateTypes": ["major"], "groupName": None},
        "weekly batch": {
            "matchUpdateTypes": ROUTINE_TYPES,
            "groupName": "weekly dependencies",
            "groupSlug": "weekly-dependencies",
            "schedule": ["* 0-5 * * 2"],
            "updateNotScheduled": False,
        },
        "Rust toolchain": {
            "matchDatasources": ["rust-version"],
            "enabled": False,
        },
        # Match at the update stage so exact-tag digests still reach lookup.
        # A tagless image has no currentValue, even for a negated matcher.
        "Rust compiler image": {
            **rust_images,
            "matchUpdateTypes": ["*"],
            "enabled": False,
        },
        "exact Rust image pin": {
            **rust_images,
            "matchCurrentValue": r"/^[0-9]+\.[0-9]+\.[0-9]+(?:-[a-z0-9]+(?:[.-][a-z0-9]+)*)?$/",
            "matchUpdateTypes": ["pin", "pinDigest", "digest"],
            "matchJsonata": ["newValue = currentValue"],
            "groupName": None,
            "schedule": ["at any time"],
            "enabled": True,
        },
        "Node engine": {
            "matchManagers": ["npm"],
            "matchDepTypes": ["engines"],
            "matchPackageNames": ["node"],
            "enabled": False,
        },
        "first-party Action": {
            "matchManagers": ["github-actions"],
            "matchPackageNames": ["ForgingAlpha/.github"],
            "enabled": False,
        },
    })
    observed: list[str] = []
    for index, rule in enumerate(rules):
        if not isinstance(rule, dict):
            raise OwnershipError(f"central package rule {index} must be an object")
        if "description" in rule and not isinstance(rule["description"], str):
            raise OwnershipError(f"central package rule {index} description must be a string")
        policy = {key: value for key, value in rule.items() if key != "description"}
        matches = [
            name for name, expected in admitted_rules.items()
            if policy == expected and all(type(policy[key]) is type(value) for key, value in expected.items())
        ]
        if not matches:
            raise OwnershipError(f"central package rule {index} is not an admitted cooldown, batch rule, or ownership exclusion")
        name = matches[0]
        if name in observed:
            raise OwnershipError(f"central Renovate preset repeats the {name} rule")
        observed.append(name)
    missing = set(admitted_rules) - set(observed)
    if missing:
        raise OwnershipError(f"central Renovate preset is missing required rules: {', '.join(sorted(missing))}")
    for name in ("weekly batch", "Rust compiler image"):
        if observed.index(name) > observed.index("exact Rust image pin"):
            raise OwnershipError(f"{name} rule must precede the exact Rust image pin rule")
    if observed[-1] != "first-party Action":
        raise OwnershipError("first-party Action exclusion must be the final package rule")
    if observed[-2] != "Node engine":
        raise OwnershipError("Node engine exclusion must immediately precede the final first-party Action rule")


def validate_weekly_preset(config: dict[str, Any]) -> None:
    if set(config) - {"$schema", "description", "extends"} or config.get("extends") != [CENTRAL_PRESET]:
        raise OwnershipError("renovate-weekly must extend only the canonical preset without overrides")
    for field in ("$schema", "description"):
        if field in config and not isinstance(config[field], str):
            raise OwnershipError(f"weekly Renovate preset {field} must be a string")


def validate_dev_preset(config: dict[str, Any]) -> None:
    keys = {"$schema", "description", "extends", "baseBranchPatterns", "ignorePaths", "vulnerabilityAlerts", "packageRules"}
    if (set(config) != keys or config["extends"] != [CENTRAL_PRESET] or config["baseBranchPatterns"] != ["dev"]
            or config["$schema"] != "https://docs.renovatebot.com/renovate-schema.json"
            or not isinstance(config["description"], str)):
        raise OwnershipError("renovate-dev must inherit the central preset, target only dev and use its exact option set")
    if config["ignorePaths"] != [f"**/{directory}/**" for directory in DEV_IGNORED_DIRS]:
        raise OwnershipError("renovate-dev must ignore only installed modules, vendor and example directories")
    alerts = config["vulnerabilityAlerts"]
    if not isinstance(alerts, dict) or set(alerts) != {"enabled"} or alerts["enabled"] is not True:
        raise OwnershipError("renovate-dev must enable GitHub vulnerability alerts without overrides")
    expected = [
        {"matchBaseBranches": ["!/^dev$/"], "enabled": False, "automerge": False},
        {"matchBaseBranches": ["/^dev$/"], "automerge": True, "automergeType": "pr",
         "automergeStrategy": "merge-commit", "updateNotScheduled": True},
        {"matchManagers": ["github-actions"], "matchDepTypes": ["action", "workflow"],
         "matchUpdateTypes": ["minor", "patch"], "minimumReleaseAge": "3 days"},
        {"matchUpdateTypes": ["replacement"], "automerge": False, "groupName": None},
        {"matchManagers": ["github-actions"], "matchUpdateTypes": ["digest", "pinDigest"],
         "automerge": False, "groupName": None},
    ]
    rules = config["packageRules"]
    if not isinstance(rules, list) or len(rules) != len(expected):
        raise OwnershipError("renovate-dev requires the non-dev guard, dev PR merge, Actions age, replacement and Actions digest review rules")
    for rule, policy in zip(rules, expected):
        if (not isinstance(rule, dict) or set(rule) != set(policy) | {"description"}
                or not isinstance(rule["description"], str)
                or any(type(rule[key]) is not type(value) or rule[key] != value for key, value in policy.items())):
            raise OwnershipError("renovate-dev package rule differs from the required policy or rule order")


def regular_file_present(path: Path) -> bool:
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return False
    except OSError as error:
        raise OwnershipError(f"could not inspect {path}: {error}") from error
    if not stat.S_ISREG(mode):
        raise OwnershipError(f"{path} must be a regular file when supplied")
    return True


def validate_github_directory(directory: Path) -> None:
    if os.path.lexists(directory) and (directory.is_symlink() or not directory.is_dir()):
        raise OwnershipError(".github must be a regular directory")


def dependabot_config(root: Path, path: Path) -> Path | None:
    directory = root / ".github"
    validate_github_directory(directory)
    names = ("dependabot.yml", "dependabot.yaml")
    if path.name not in names or path.parent.resolve() != directory.resolve():
        raise OwnershipError("Dependabot configuration must be .github/dependabot.yml or .github/dependabot.yaml")
    present = [directory / name for name in names if regular_file_present(directory / name)]
    if len(present) > 1:
        raise OwnershipError("ambiguous Dependabot configuration: both dependabot.yml and dependabot.yaml exist")
    return present[0] if present else None


def validate_updater_selection(preset: str | None, dependabot: Path | None) -> None:
    if preset == DEV_PRESET and dependabot is not None:
        raise OwnershipError(f"renovate-dev and {dependabot.name} select two updaters. "
                             f"Remove {dependabot} and keep Dependabot alerts enabled in repository settings")
    if preset in (CENTRAL_PRESET, WEEKLY_PRESET) and dependabot is None:
        raise OwnershipError(f"{preset} requires a Dependabot configuration with open-pull-requests-limit: 0")


def validate_policy_file(path: Path, default_branch: str) -> None:
    if path.parent.name == ".github":
        validate_github_directory(path.parent)
    if not regular_file_present(path):
        return
    _owner, base, _profile = validate_policy(load_json(path))
    validate_default_branch(base, default_branch)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--policy", type=Path)
    parser.add_argument("--renovate", type=Path)
    parser.add_argument("--dependabot", type=Path, default=Path(".github/dependabot.yml"))
    parser.add_argument("--central-preset", type=Path)
    parser.add_argument("--weekly-preset", type=Path)
    parser.add_argument("--dev-preset", type=Path)
    parser.add_argument("--repository-root", type=Path)
    parser.add_argument("--default-branch")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        if args.central_preset or args.weekly_preset or args.dev_preset:
            if not args.central_preset:
                raise OwnershipError("derived preset validation requires its inherited central preset")
            validate_central_preset(load_json(args.central_preset))
            if args.weekly_preset:
                validate_weekly_preset(load_json(args.weekly_preset))
            if args.dev_preset:
                validate_dev_preset(load_json(args.dev_preset))
            print("✓ Central Renovate preset validation passed")
            return 0
        if not args.policy or not args.renovate or not args.repository_root or not args.default_branch:
            raise OwnershipError(
                "repository-root, default-branch, policy and renovate paths are required for consumer validation"
            )
        base = args.default_branch
        validate_policy_file(args.repository_root / args.policy, base)
        validate_config_files(args.repository_root, args.renovate)
        preset = validate_renovate(load_json(args.repository_root / args.renovate), base)
        dependabot = dependabot_config(args.repository_root, args.repository_root / args.dependabot)
        validate_updater_selection(preset, dependabot)
        ownership = "Renovate is the single updater"
        if dependabot is not None:
            validate_security_only_dependabot(load_yaml(dependabot))
            ownership = "Renovate normal updates; Dependabot security only"
        print(f"✓ Update ownership validation passed ({ownership}; base {base})")
        return 0
    except OwnershipError as error:
        print("✗ Update ownership validation failed", file=sys.stderr)
        print(f"  WHAT: {error}", file=sys.stderr)
        print("  WHY: dependency update ownership must be unambiguous.", file=sys.stderr)
        print("  HOW: omit Dependabot inventory for renovate-dev. Keep zero-limit inventory for renovate-config and renovate-weekly.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
