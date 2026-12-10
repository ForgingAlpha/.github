#!/usr/bin/env python3
"""Check coverage for detected dependency surfaces.

Only renovate-dev covers surfaces without a Dependabot config. A config alongside
renovate-dev is an error. The renovate-config and renovate-weekly presets require a
Dependabot inventory even when no surfaces are detected. ci-update-ownership enforces the zero limit.
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import re
import shlex
import subprocess
import sys
import tokenize
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import yaml

# Use the ownership policy from the defining action checkout.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ci-update-ownership/scripts"))
from validate_update_ownership import (
    DEV_IGNORED_DIRS, DEV_PRESET, OwnershipError, admitted_preset, dependabot_config, load_json,
    validate_config_files, validate_renovate, validate_updater_selection,
)

IGNORED_DIRS = {
    ".git",
    ".venv",
    "__pycache__",
    "_build",
    "build",
    "deps",
    "dist",
    "node_modules",
    "target",
}
UNMANAGED_RE = re.compile(
    r"^\s*#\s*alphaapps-dependabot-unmanaged:\s+"
    r"(?P<ecosystem>[a-z0-9_-]+)\s+"
    r"(?P<directory>/\S*)\s+-\s+"
    r"(?P<reason>.+?)\s*$"
)
MANIFESTS = {
    "Cargo.toml": ("cargo", "Cargo manifest"),
    "package.json": ("npm", "npm manifest"),
    "mix.exs": ("mix", "Mix project"),
    "requirements.txt": ("pip", "Python dependency manifest"),
    "pyproject.toml": ("pip", "Python dependency manifest"),
    "Pipfile": ("pip", "Python dependency manifest"),
}
# Basename portion of pip_requirements' default managerFilePatterns (JavaScript \w is ASCII).
RENOVATE_PIP_FILE = re.compile(r"[\w-]*requirements(?:[-._]\w+)?\.(?:txt|pip)", re.ASCII)
PIP_REQUIREMENTS_KIND = "pip requirements file"
PIP_INCLUDE = re.compile(r"^\s*(?:-[rc]|--(?:requirement|constraint)(?:\s+|=))(?P<value>.*)$")
# Renovate's github-actions manager also discovers action.yaml and actions outside actions/.
RENOVATE_ACTION_FILE = re.compile(
    r"(?:^|/)(?:(?:workflow-templates|\.(?:github|gitea|forgejo)/(?:workflows|actions))/.+\.ya?ml|action\.ya?ml)$"
)
ACTION_SHA = re.compile(r"(?!\.{1,2}/|\$/|docker://|ForgingAlpha/\.github/)[^\s@]+/[^\s@]+@[0-9a-fA-F]{40}")
# Renovate accepts a bare ref, or a leading version token followed by explanatory text.
PIN_COMMENT = re.compile(
    r"[ \t]* #\s*(?!ratchet:exclude\s*$)(?:\S+\s*$|"
    r"(?:(?:renovate\s*:\s*)?(?:pin\s+|tag\s*=\s*)?|ratchet:[\w-]+/(?:[.\w-]+/)*[.\w-]+)?"
    r"@?(?:[\w-]*[-/])?v?[0-9])"
)


@dataclass(frozen=True)
class Surface:
    ecosystem: str
    directory: str
    kind: str
    path: str


@dataclass(frozen=True)
class UpdateBlock:
    ecosystem: str
    directories: tuple[str, ...]


@dataclass(frozen=True)
class UnmanagedSurface:
    ecosystem: str
    directory: str
    reason: str


def normalize_directory(directory: str) -> str:
    if not directory:
        return "/"
    normalized = directory.replace("\\", "/")
    if not normalized.startswith("/"):
        normalized = f"/{normalized}"
    if len(normalized) > 1:
        normalized = normalized.rstrip("/")
    return normalized


def manifest_directory(path: str) -> str:
    parent = Path(path).parent.as_posix()
    if parent == ".":
        return "/"
    return normalize_directory(parent)


def tracked_files(root: Path) -> list[str]:
    try:
        result = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=root,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except (FileNotFoundError, subprocess.CalledProcessError):
        files: list[str] = []
        for current_root, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(
                dirname
                for dirname in dirnames
                if dirname not in IGNORED_DIRS
            )
            for filename in sorted(filenames):
                path = Path(current_root) / filename
                if not path.is_file():
                    continue
                files.append(path.relative_to(root).as_posix())
        return sorted(files)

    return sorted(
        path.decode("utf-8")
        for path in result.stdout.split(b"\0")
        if path
    )


def detect_surfaces(root: Path, *, renovate_dev: bool = False) -> list[Surface]:
    surfaces = []
    for path in tracked_files(root):
        filename = Path(path).name
        if path.startswith(".github/workflows/") and path.endswith((".yml", ".yaml")):
            surfaces.append(Surface("github-actions", "/", "workflow files", path))
            continue

        if renovate_dev and RENOVATE_ACTION_FILE.search(path):
            ecosystem, kind = "github-actions", "GitHub Actions file"
        elif path.endswith("/action.yml") and path.startswith(("actions/", ".github/actions/")):
            ecosystem, kind = "github-actions", "composite action manifest"
        elif renovate_dev and RENOVATE_PIP_FILE.fullmatch(filename):
            ecosystem, kind = "pip", PIP_REQUIREMENTS_KIND
        elif filename in MANIFESTS:
            ecosystem, kind = MANIFESTS[filename]
        else:
            continue
        surfaces.append(Surface(ecosystem, manifest_directory(path), kind, path))

    if renovate_dev:
        return surfaces
    # A Dependabot inventory covers a whole directory. Keep its existing per-surface diagnostics.
    inventory = {(s.ecosystem, s.directory, s.kind): s for s in surfaces}
    return sorted(inventory.values(), key=lambda s: (s.ecosystem, s.directory, s.path))


def action_uses(document: yaml.Node | None) -> Iterator[yaml.ScalarNode]:
    pending = [document]
    seen = set()
    while pending:
        node = pending.pop()
        if id(node) in seen:  # YAML aliases can refer to the same node.
            continue
        seen.add(id(node))
        if isinstance(node, yaml.SequenceNode):
            pending.extend(node.value)
        elif isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                if key.value == "uses" and isinstance(value, yaml.ScalarNode):
                    yield value
                elif key.value == "jobs" and isinstance(value, yaml.MappingNode):
                    pending.extend(job for _, job in value.value)
                elif key.value in ("runs", "steps", "parallel"):
                    pending.append(value)


def dev_ignores(path: Path) -> bool:
    return any(part in DEV_IGNORED_DIRS for part in path.parts[:-1])


def local_pip_includes(root: Path, path: Path) -> Iterator[Path]:
    source = root / path
    if not source.is_file() or source.resolve() != source:
        raise ValueError("expected a regular file")
    with tokenize.open(source) as stream:  # pip accepts UTF-8 and PEP 263 encoding declarations.
        content = stream.read()

    # Full-line comments cannot continue onto an option on the next line.
    content = re.sub(r"(?m)^[ \t]*#.*$", "", content)
    for line in content.replace("\\\n", "").splitlines():
        match = PIP_INCLUDE.match(line)
        if not match:
            continue
        value = re.split(r"(?:^|\s+)#", match["value"], maxsplit=1)[0]
        args = shlex.split(value)
        if not args:
            continue
        reference = args[0]
        url = urlsplit(reference)
        if url.scheme:
            if url.scheme != "file" or url.netloc not in ("", "localhost"):
                continue
            reference = unquote(url.path)
        target = Path(os.path.normpath(source.parent / reference))
        if target.is_relative_to(root):
            yield target.relative_to(root)


def pip_include_errors(root: Path, pending: list[Path], tracked: set[str]) -> Iterator[str]:
    seen = set()
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        try:
            for target in local_pip_includes(root, path):
                if dev_ignores(target):
                    yield (f"{path}: WHAT: pip includes {target} under a renovate-dev ignorePaths directory. "
                           "WHY: Renovate skips the included file during dependency discovery. "
                           "HOW: move the file outside the ignored directory and update its include.")
                    continue
                if not RENOVATE_PIP_FILE.fullmatch(target.name):
                    yield (f"{path}: WHAT: pip includes {target}, which Renovate's pip_requirements manager does not discover. "
                           "WHY: dependencies pinned only in this file receive no updates. "
                           "HOW: rename it to a supported name such as requirements-prod.txt and update the include.")
                if target.as_posix() in tracked:
                    pending.append(target)
        except (LookupError, OSError, SyntaxError, ValueError) as error:
            yield (f"{path}: WHAT: cannot inspect pip requirements ({error}). "
                   "WHY: Renovate coverage could not be verified. HOW: restore a readable requirements file.")


def dev_coverage_errors(root: Path, surfaces: list[Surface]) -> Iterator[str]:
    requirements = []
    for surface in surfaces:
        path = Path(surface.path)
        if dev_ignores(path):
            yield (f"{path}: WHAT: tracked {surface.kind} is under a renovate-dev ignorePaths directory. "
                   "WHY: Renovate skips this file during dependency discovery. "
                   "HOW: move the dependency file outside the ignored directory and update its callers.")
            continue
        if surface.kind == PIP_REQUIREMENTS_KIND:
            requirements.append(path)
        if surface.ecosystem != "github-actions":
            continue
        source = root / path
        try:
            if source.is_symlink() or not source.is_file():
                raise ValueError("expected a regular file")
            content = source.read_text(encoding="utf-8")
            document = yaml.compose(content, Loader=yaml.SafeLoader)
        except (OSError, ValueError, yaml.YAMLError) as error:
            yield (f"{path}: WHAT: cannot inspect GitHub Actions YAML ({error}). "
                   "WHY: Renovate coverage could not be verified. HOW: restore a readable YAML file.")
            continue
        lines = content.splitlines()
        for ref in action_uses(document):
            if not ACTION_SHA.fullmatch(ref.value.strip()):
                continue
            start, end = ref.start_mark, ref.end_mark
            if (start.line == end.line and re.fullmatch(r"\s+(?:-\s+)?uses\s*:\s*", lines[start.line][:start.column])
                    and PIN_COMMENT.match(lines[end.line][end.column:])):
                continue
            yield (f"{path}:{start.line + 1}: WHAT: {ref.value} lacks a Renovate-readable version or ref comment. "
                   "WHY: Renovate skips a bare Action SHA as unversioned-reference. "
                   "HOW: write the uses reference and its reviewed tag or branch on one line, e.g. '# v4' or '# stable'.")
    if requirements:
        yield from pip_include_errors(root.resolve(), requirements, set(tracked_files(root)))


def read_yaml_mapping(path: Path, errors: list[str]) -> dict[str, Any]:
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        errors.append(f"{path}: could not read Dependabot configuration: {exc}")
        return {}
    except yaml.YAMLError as exc:
        errors.append(
            f"{path}: invalid YAML: {exc}. "
            "WHAT: Dependabot config could not be parsed. "
            "WHY: update coverage cannot be validated from invalid YAML. "
            "HOW: fix .github/dependabot.yml syntax."
        )
        return {}

    if not isinstance(loaded, dict):
        errors.append(
            f"{path}: YAML root must be a mapping. "
            "WHAT: Dependabot config root was not an object. "
            "WHY: Dependabot v2 config requires top-level version and updates keys. "
            "HOW: use a version: 2 config with an updates list."
        )
        return {}
    return loaded


def load_update_blocks(config: dict[str, Any], config_path: Path, errors: list[str]) -> list[UpdateBlock]:
    if config.get("version") != 2:
        errors.append(
            f"{config_path}: version must be 2. "
            f"WHAT: Dependabot version was {config.get('version')!r}. "
            "WHY: this validator supports the current Dependabot v2 configuration shape. "
            "HOW: set version: 2."
        )

    updates = config.get("updates")
    if not isinstance(updates, list):
        errors.append(
            f"{config_path}: updates must be a list. "
            "WHAT: Dependabot updates was missing or not a list. "
            "WHY: coverage validation needs declared update blocks. "
            "HOW: add updates entries with package-ecosystem and directory or directories."
        )
        return []

    blocks: list[UpdateBlock] = []
    for index, item in enumerate(updates):
        if not isinstance(item, dict):
            errors.append(
                f"{config_path}: updates[{index}] must be a mapping. "
                "WHAT: an update block was not an object. "
                "WHY: Dependabot update blocks must declare an ecosystem and directories. "
                "HOW: rewrite the update block as a YAML mapping."
            )
            continue

        ecosystem = item.get("package-ecosystem")
        if not isinstance(ecosystem, str) or not ecosystem:
            errors.append(
                f"{config_path}: updates[{index}] missing package-ecosystem. "
                "WHAT: an update block has no package-ecosystem. "
                "WHY: coverage validation must match surfaces to ecosystems. "
                "HOW: add package-ecosystem such as github-actions, npm, cargo, mix, or pip."
            )
            continue

        raw_directories = item.get("directories")
        raw_directory = item.get("directory")
        directories: list[str] = []
        if isinstance(raw_directories, list):
            for directory in raw_directories:
                if isinstance(directory, str):
                    directories.append(normalize_directory(directory))
        elif isinstance(raw_directory, str):
            directories.append(normalize_directory(raw_directory))

        if not directories:
            errors.append(
                f"{config_path}: updates[{index}] has no directory/directories. "
                "WHAT: an update block did not declare any directories. "
                "WHY: Dependabot needs a manifest directory for each ecosystem. "
                "HOW: add directory: '/' or directories: ['/', '/path/*']."
            )
            continue

        blocks.append(UpdateBlock(ecosystem=ecosystem, directories=tuple(directories)))

    return blocks


def parse_unmanaged_comments(config_path: Path, errors: list[str]) -> list[UnmanagedSurface]:
    if not config_path.exists():
        return []

    unmanaged: list[UnmanagedSurface] = []
    for lineno, line in enumerate(config_path.read_text(encoding="utf-8").splitlines(), start=1):
        if "alphaapps-dependabot-unmanaged:" not in line:
            continue
        match = UNMANAGED_RE.match(line)
        if not match:
            errors.append(
                f"{config_path}:{lineno}: malformed unmanaged dependency-surface comment. "
                "WHAT: alphaapps-dependabot-unmanaged comment did not include ecosystem, directory, and reason. "
                "WHY: intentionally unmanaged dependency surfaces require explicit review evidence. "
                "HOW: use '# alphaapps-dependabot-unmanaged: <ecosystem> <directory> - <reason>'."
            )
            continue
        reason = match.group("reason").strip()
        if not reason:
            errors.append(
                f"{config_path}:{lineno}: unmanaged dependency-surface comment has no reason. "
                "WHAT: alphaapps-dependabot-unmanaged reason was empty after trimming whitespace. "
                "WHY: intentionally unmanaged dependency surfaces require explicit review evidence. "
                "HOW: add a concrete reason after the dash."
            )
            continue
        unmanaged.append(
            UnmanagedSurface(
                ecosystem=match.group("ecosystem"),
                directory=normalize_directory(match.group("directory")),
                reason=reason,
            )
        )
    return unmanaged


def directory_matches(pattern: str, directory: str) -> bool:
    if pattern == directory:
        return True
    return fnmatch.fnmatchcase(directory, pattern)


def surface_is_covered(surface: Surface, blocks: list[UpdateBlock]) -> bool:
    for block in blocks:
        if block.ecosystem != surface.ecosystem:
            continue
        if any(directory_matches(pattern, surface.directory) for pattern in block.directories):
            return True
    return False


def surface_is_unmanaged(surface: Surface, unmanaged: list[UnmanagedSurface]) -> bool:
    return any(
        item.ecosystem == surface.ecosystem and directory_matches(item.directory, surface.directory)
        for item in unmanaged
    )


def validate(root: Path, config_path: Path, default_branch: str) -> list[str]:
    errors: list[str] = []
    wrapper = root / "renovate.json"
    wrapper_config = {}
    if wrapper.is_file() and not wrapper.is_symlink():
        try:
            wrapper_config = load_json(wrapper)
        except OwnershipError:
            pass  # An unreadable wrapper cannot establish coverage. Check Dependabot below.
    preset = admitted_preset(wrapper_config)
    try:
        config_path = dependabot_config(root, config_path)
        validate_updater_selection(preset, config_path)
        if config_path is None and preset == DEV_PRESET:
            validate_config_files(root, Path("renovate.json"))
            validate_renovate(wrapper_config, default_branch)
            errors = list(dev_coverage_errors(root, detect_surfaces(root, renovate_dev=True)))
            if not errors:
                if wrapper_config.get("enabled") is False:
                    print(f"Renovate is configured and paused through {preset}.")
                else:
                    print(f"Renovate covers all detected dependency surfaces through {preset}.")
            return errors
    except OwnershipError as error:
        return [str(error)]
    surfaces = detect_surfaces(root)
    if not surfaces:
        return []

    if config_path is None:
        for surface in surfaces:
            errors.append(
                f"{surface.path}: missing Dependabot coverage for {surface.ecosystem} at {surface.directory}. "
                "WHAT: .github/dependabot.yml is missing while this dependency surface exists. "
                "WHY: detected dependencies need update coverage or documented unmanaged status. "
                "HOW: add the required Dependabot coverage or enroll the repository in renovate-dev."
            )
        return errors

    config = read_yaml_mapping(config_path, errors)
    if not config:
        return errors

    blocks = load_update_blocks(config, config_path, errors)
    unmanaged = parse_unmanaged_comments(config_path, errors)

    for surface in surfaces:
        if surface_is_covered(surface, blocks):
            continue
        if surface_is_unmanaged(surface, unmanaged):
            continue
        errors.append(
            f"{surface.path}: missing Dependabot coverage for {surface.ecosystem} at {surface.directory}. "
            f"WHAT: detected {surface.kind} is not covered by .github/dependabot.yml. "
            "WHY: dependency surfaces need update coverage or explicit unmanaged documentation. "
            "HOW: add a matching Dependabot update block or document the unmanaged surface with "
            f"'# alphaapps-dependabot-unmanaged: {surface.ecosystem} {surface.directory} - <reason>'."
        )

    return errors


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--default-branch", default="", help="Repository default branch (required for renovate-dev).")
    parser.add_argument("--root", default=".", help="Repository root to validate.")
    parser.add_argument(
        "--config",
        default=".github/dependabot.yml",
        help="Dependabot config path relative to root.",
    )
    parser.add_argument(
        "--mode",
        choices=("fail", "report"),
        default="fail",
        help="fail exits non-zero on findings; report prints findings and exits zero.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.root).resolve()
    config_path = Path(args.config)
    if not config_path.is_absolute():
        config_path = root / config_path

    errors = validate(root, config_path, args.default_branch)
    if errors:
        print("✗ Dependabot coverage validation failed", file=sys.stderr)
        print(
            "WHAT: dependency update coverage is missing, overlapping or invalid.",
            file=sys.stderr,
        )
        print(
            "WHY: dependency update coverage keeps vulnerable or stale dependency manifests visible.",
            file=sys.stderr,
        )
        print(
            "HOW: verify the root Renovate preset and the applicable Dependabot configuration below.",
            file=sys.stderr,
        )
        for error in errors:
            print(f"\n- {error}", file=sys.stderr)
        return 0 if args.mode == "report" else 1

    print("✓ Dependabot coverage validation passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
