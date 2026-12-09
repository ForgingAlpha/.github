#!/usr/bin/env python3
"""Read-only, centrally enrolled documentation admission. Never import consumer code."""

import argparse
from functools import cache
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import selectors
import signal
import time
import stat
import subprocess
import sys
import tempfile
import tomllib

import yaml
from urllib.parse import parse_qs, quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

sys.dont_write_bytecode = True
SOURCE = Path(__file__).resolve().parents[3]
SOURCE_REPOSITORY = "ForgingAlpha/.github"
SHA = re.compile(r"[a-f0-9]{40}\Z")
REQUIRED = {"PROJECT.md", "AGENTS.md", "CLAUDE.md", "docs/intent.md", "docs/requirements.md", "docs/architecture.md"}
DATA_PATHS = {
    "docs/governing-source-bindings.json",
    "docs/changes/site-foundation/production-preparation/governing-source.json",
    "docs/changes/site-foundation/production-preparation/retained-inputs.json",
}
ALIASES = {"AGENTS.md", "CLAUDE.md"}
README_REQUIRED = ALIASES | {"README.md", "docs/governing-source-bindings.json"}
COMPILER_SELECTORS = {"RUSTC", "RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER", "RUSTUP_TOOLCHAIN",
                      "CARGO_BUILD_RUSTC", "CARGO_BUILD_RUSTC_WRAPPER", "CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER"}


def load_checking_module(name, path):
    """Import public checking code from this workflow's source checkout."""
    spec = importlib.util.spec_from_file_location(name, SOURCE / path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@cache
def merge_flow():
    return load_checking_module("shared_merge_flow", "actions/ci-merge-flow/scripts/check_merge_flow.py")


GIT_OUTPUT_LIMIT = 1024 * 1024
GIT_TIMEOUT = 30
ORGANIZATION_HUMAN_REVIEW = {"team_id": 20299307, "minimum_approvals": 1}


class Refused(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def unique_pairs(items):
    result = {}
    for key, value in items:
        require(key not in result, "duplicate JSON property")
        result[key] = value
    return result


def read_regular(path, limit):
    # NONBLOCK avoids hanging on a special file swapped in before open.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        require(stat.S_ISREG(before.st_mode), "nonregular or linked evidence")
        require(before.st_size <= limit, "supported input size exceeded")
        data = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
    require(len(data) <= limit and len(data) == before.st_size,
            "input size changed or supported limit exceeded")
    require((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns,
             before.st_ctime_ns, before.st_mode) ==
            (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns,
             after.st_ctime_ns, after.st_mode), "evidence changed during read")
    return data, before


def git(source, *args, limit=GIT_OUTPUT_LIMIT):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
    command = ["git", "--no-replace-objects", "-c", "core.fsmonitor=false", "-C", str(source), *args]
    output, counts, deadline = bytearray(), {"stdout": 0, "stderr": 0}, time.monotonic() + GIT_TIMEOUT
    with subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, start_new_session=True) as process:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ, ("stdout", limit))
                selector.register(process.stderr, selectors.EVENT_READ, ("stderr", GIT_OUTPUT_LIMIT))
                while selector.get_map():
                    remaining = deadline - time.monotonic()
                    require(remaining > 0, "canonical Git operation timed out")
                    events = selector.select(remaining)
                    require(events, "canonical Git operation timed out")
                    for key, _ in events:
                        name, cap = key.data
                        data = os.read(key.fd, min(65536, cap - counts[name] + 1))
                        if not data:
                            selector.unregister(key.fileobj)
                            continue
                        counts[name] += len(data)
                        require(counts[name] <= cap, "supported Git output size exceeded")
                        if name == "stdout":
                            output.extend(data)
            remaining = deadline - time.monotonic()
            require(remaining > 0, "canonical Git operation timed out")
            require(process.wait(timeout=remaining) == 0, "canonical Git object unavailable")
        finally:
            if process.returncode is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=5)
    return bytes(output)


def decode(data):
    def invalid_constant(_):
        raise Refused("non-JSON numeric constant")
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=unique_pairs,
                          parse_constant=invalid_constant)
    except RecursionError:
        raise Refused("JSON nesting exceeds the supported limit") from None


policy = load_checking_module("org_baseline_policy", "actions/ci-alphaapps-policy/scripts/validate_product_lifecycle_baseline.py")


first_definition = load_checking_module("org_first_definition", "actions/ci-org-baseline/scripts/first_definition.py")


@cache
def readme_route():
    return load_checking_module("org_standalone_policy", "actions/ci-alphaapps-policy/scripts/standalone_readme_intent.py")


def positive(value):
    return type(value) is int and value > 0


def catalog(data):
    if isinstance(data, dict) and type(data.get("schema_version")) is int and data["schema_version"] == 2:
        return application_catalog(data)
    require(isinstance(data, dict) and set(data) == {"schema_version", "repositories"}, "invalid central enrollment fields")
    require(type(data["schema_version"]) is int and data["schema_version"] == 1, "unsupported enrollment schema")
    entries = data["repositories"]
    require(isinstance(entries, list) and 0 < len(entries) <= 32, "invalid enrollment inventory")
    names, ids = set(), set()
    keys = {"repository", "repository_id", "branches", "profile", "team_id", "minimum_approvals"}
    for entry in entries:
        require(isinstance(entry, dict) and set(entry) == keys, "invalid enrollment record fields")
        name = entry["repository"]
        require(isinstance(name, str) and re.fullmatch(r"ForgingAlpha/[A-Za-z0-9_.-]+", name) and name != SOURCE_REPOSITORY,
                "invalid consumer identity or source self-enrollment")
        require(positive(entry["repository_id"]) and name not in names and entry["repository_id"] not in ids,
                "ambiguous consumer enrollment")
        require(entry["profile"] == "documentation-bootstrap", "unsupported profile; no bootstrap fallback")
        require(entry["branches"] in (["dev"], ["dev", "main"]), "unsupported bootstrap branch selection")
        require(positive(entry["team_id"]) and positive(entry["minimum_approvals"]), "invalid trusted team policy")
        names.add(name)
        ids.add(entry["repository_id"])
    return entries


def select(entries, name, repository_id, branch):
    require(positive(repository_id), "invalid consumer repository ID")
    matches = [e for e in entries if e["repository"] == name and e["repository_id"] == repository_id and branch in e["branches"]]
    require(len(matches) == 1, "unknown or changed consumer identity/profile/base branch")
    return matches[0]


def clean_document_checkout(root, expected_head):
    require(root == root.resolve() and git(root, "rev-parse", "--show-toplevel").decode().strip() == str(root), "explicit physical consumer root required")
    require(SHA.fullmatch(expected_head or "") and git(root, "rev-parse", "HEAD").decode().strip() == expected_head, "consumer checkout is not the exact PR head")
    require(git(root, "rev-parse", "--show-object-format").strip() == b"sha1", "unsupported Git object format")
    require(not git(root, "diff", "--no-ext-diff", "--no-textconv", "--name-only", "HEAD", "--"), "modified consumer worktree/index")
    require(not git(root, "diff", "--cached", "--name-only", "HEAD", "--"), "modified consumer index")
    require(not git(root, "ls-files", "--others", "-z"), "untracked consumer inputs (including ignored files)")


def approved_readme_pointer(root, event, entry):
    """Only the protected enrollment can select a replacement for the legacy trio."""
    standalone = readme_route()
    pr = event["pull_request"]
    subject = standalone.Subject(entry["repository"], entry["repository_id"], pr["base"]["ref"],
                                 pr["base"]["sha"], pr["head"]["sha"])
    if (entry["profile"] == "documentation-bootstrap" and subject.branch == "main"
            and not git(root, "ls-tree", "-z", subject.base)):
        # An empty main cannot supply a protected layout. Only the central schema-2
        # enrollment can select the already-adopted dev README for this first release.
        require(entry.get("producer") == "bootstrap" and entry["branches"] == ["dev", "main"]
                and entry.get("review_policy", {}).get("kind") == "qualified-team"
                and pr["head"].get("ref") == "dev" and merge_flow().assigned_route(subject.repository_id) == "direct",
                "empty main requires enrolled schema-2 documentation bootstrap on the direct dev-to-main route")
        require(git(root, "rev-parse", "--is-shallow-repository").strip() == b"false"
                and git(root, "rev-list", "--max-parents=0", subject.head).decode().splitlines() == [subject.base],
                "empty main must be the sole parentless root of the complete dev history")
        required = {"dev": ["."], "main": ["."]}
        _, selected, converted = standalone.layouts(root, subject.head, policy)
        require(converted and selected == required, "first promotion requires the complete root README selection on dev and main")
        standalone.check_site_snapshot(root, subject.head, policy, required)
        pointer = standalone.four_reader().NATIVE_POINTER
        document_inputs(root, subject.head, native_pointer=pointer)
        require(git(root, "merge-tree", "--write-tree", subject.base, subject.head).strip()
                == git(root, "rev-parse", f"{subject.head}^{{tree}}").strip(),
                "first promotion integration must preserve the complete dev tree")
        return pointer
    old = standalone.layouts(root, subject.base, policy)
    new = standalone.layouts(root, subject.head, policy)
    standalone.check_four_enrollment(root, subject, old, new, policy)
    if not new[2]:
        if subject.branch in old[1]:
            standalone.require_prepared_layout(root, subject, policy, old[1][subject.branch])
        return None
    reader = standalone.four_reader()
    require(reader.check_pair(standalone, policy, root, subject, old, new) == "approved-structure",
            "complete approved structural governing metadata required")
    return reader.NATIVE_POINTER


def document_inputs(root, revision, *, definition_scopes=None, caller=None, working=False, native_pointer=None):
    """Read one bounded documentation inventory from commit blobs or its verified checkout."""
    raw = git(root, "ls-tree", "-rz", "--full-tree", revision)
    require(raw.endswith(b"\0"), "empty or incomplete tracked inventory")
    records = raw[:-1].split(b"\0")
    require(len(records) <= 512, "bootstrap exceeds 512 tracked inputs")
    texts, seen, links, total = {}, set(), set(), 0
    data_dirs = tuple(("" if scope == "." else scope + "/") + "docs/" for scope in definition_scopes or ())
    for record in records:
        meta, name_bytes = record.split(b"\t", 1)
        mode, kind, oid = meta.decode("ascii").split(" ")
        name = name_bytes.decode("utf-8")
        parts = PurePosixPath(name).parts
        require(name and str(PurePosixPath(name)) == name and not name.startswith("/") and
                all(p not in {".", ".."} for p in parts) and not any(ord(c) < 32 or ord(c) == 127 or c == "\\" for c in name), "unsafe tracked path")
        require(name not in seen, "duplicate tracked path")
        seen.add(name)
        hidden = any(part.startswith(".") for part in parts)
        markdown = name.endswith((".md", ".markdown"))
        if definition_scopes is None:
            data_input = name in DATA_PATHS
            allowed = name == ".gitignore" or (not hidden and (markdown or data_input))
        else:
            data_input = name.startswith(data_dirs) and name.endswith(".json") and not first_definition.json_config(parts[-1])
            allowed = not hidden and (markdown or data_input)
        is_caller = caller is not None and name == ".github/workflows/ci.yml"
        require(allowed or is_caller, "undeclared executable/config/application input: " + repr(name))
        require(kind == "blob" and (mode == "100644" or (mode == "120000" and name in ALIASES)),
                "bootstrap requires non-executable regular inputs or an instruction projection")
        if working:
            path = root / name
            for parent in path.parents:
                if parent == root:
                    break
                require(stat.S_ISDIR(parent.lstat().st_mode), "linked or non-directory input ancestor")
            if mode == "120000":
                require(path.is_symlink(), "unsupported instruction projection link")
                data = os.fsencode(os.readlink(path))
            else:
                require(path.lstat().st_size <= 512 * 1024, "bootstrap input exceeds 512 KiB")
                data, info = read_regular(path, 512 * 1024)
                require(not info.st_mode & 0o111, "bootstrap requires non-executable regular inputs")
        else:
            data = git(root, "cat-file", "blob", oid, limit=512 * 1024)
        if mode == "120000":
            if native_pointer is None:
                require(data == b"PROJECT.md", "unsupported instruction projection link")
            else:
                require(name == "CLAUDE.md" and data == b"AGENTS.md", "unsupported four-section instruction alias")
            links.add(name)
        if is_caller:
            require(data == caller, "consumer workflow differs from the canonical caller")
        total += len(data)
        require(total <= 8 * 1024 * 1024, "bootstrap exceeds 8 MiB")
        require(hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest() == oid,
                "working input differs from selected Git blob")
        text = data.decode("utf-8")
        require("\0" not in text, "binary bootstrap input")
        if data_input:
            require(isinstance(decode(data), dict), "declared JSON input must be an object")
        if mode == "100644" and name.endswith((".md", ".markdown")):
            texts[name] = text
    if definition_scopes is None:
        require((README_REQUIRED if native_pointer else REQUIRED) <= seen, "missing required project/governing inputs")
        require(not native_pointer or "PROJECT.md" not in seen, "competing native project instructions")
    if caller is not None:
        require(".github/workflows/ci.yml" in seen, "missing canonical consumer workflow")
    if native_pointer is not None:
        if links:
            require("AGENTS.md" in texts, "missing native instruction alias target")
        for entry in ALIASES & texts.keys():
            require(texts[entry].encode() == native_pointer, "invalid native README instruction pointer")
    elif links or definition_scopes is None:
        require("PROJECT.md" in texts, "instruction projection target must be tracked regular Markdown")
    return texts


def admit_tree(root, expected_head, *, definition_scopes=None, native_pointer=None):
    clean_document_checkout(root, expected_head)
    texts = document_inputs(root, expected_head, definition_scopes=definition_scopes, working=True, native_pointer=native_pointer)
    if definition_scopes is not None:
        first_definition.check_documents(texts, definition_scopes, policy)
    return texts


def team_configuration(rules, entry, *, canonical_patterns=False):
    require(isinstance(rules, list) and rules, "effective branch-rule evidence unavailable")
    matched = False
    for rule in rules:
        require(isinstance(rule, dict) and isinstance(rule.get("type"), str), "malformed effective rule")
        if rule["type"] != "pull_request":
            continue
        parameters = rule.get("parameters")
        require(isinstance(parameters, dict), "missing PR rule parameters")
        count, stale, reviewers = (parameters.get(k) for k in ("required_approving_review_count", "dismiss_stale_reviews_on_push", "required_reviewers"))
        require(type(count) is int and count >= 0 and type(stale) is bool and isinstance(reviewers, list), "malformed PR review evidence")
        for reviewer in reviewers:
            require(isinstance(reviewer, dict) and isinstance(reviewer.get("reviewer"), dict), "malformed required reviewer")
            identity, minimum, patterns = reviewer["reviewer"], reviewer.get("minimum_approvals"), reviewer.get("file_patterns")
            # GitHub uses zero for visibility-only reviewers. Only the enrolled team's threshold counts below.
            require(type(minimum) is int and minimum >= 0 and isinstance(patterns, list)
                    and all(isinstance(p, str) for p in patterns), "malformed reviewer policy")
            all_files = patterns == ["*"] if canonical_patterns else "*" in patterns
            if (identity.get("type") == "Team" and type(identity.get("id")) is int and identity["id"] == entry["team_id"] and
                    minimum >= entry["minimum_approvals"] and count >= entry["minimum_approvals"] and stale and all_files):
                matched = True
    require(matched, "trusted team review configuration absent or weaker than enrollment")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Api:
    def __init__(self, token):
        require(isinstance(token, str) and bool(token), "read-only workflow token unavailable")
        self.token = token
        self.opener = build_opener(NoRedirect())

    def page(self, path):
        require(path.startswith("/repos/ForgingAlpha/") and not any(c in path for c in "\r\n#"), "invalid API subject")
        request = Request("https://api.github.com" + path, headers={"Authorization": "Bearer " + self.token,
                          "Accept": "application/vnd.github+json", "Cache-Control": "no-cache"}, method="GET")
        try:
            with self.opener.open(request, timeout=20) as response:
                data = response.read(2 * 1024 * 1024 + 1)
                require(len(data) <= 2 * 1024 * 1024, "GitHub evidence exceeds response limit")
                return decode(data), response.headers.get("Link", "")
        except Exception as error:
            if isinstance(error, Refused):
                raise
            raise Refused("required GitHub evidence read failed; no cached or credential fallback") from None

    def get(self, path):
        data, link = self.page(path)
        require(not link, "unexpected pagination on exact-object evidence")
        return data

    def rules(self, repository, branch):
        path = f"/repos/{repository}/rules/branches/{quote(branch, safe='')}"
        results, seen, terminal_page = [], set(), None
        for page in range(1, 11):
            data, link = self.page(path + f"?per_page=100&page={page}")
            require(isinstance(data, list) and len(data) <= 100, "malformed branch-rule page")
            for rule in data:
                encoded = json.dumps(rule, sort_keys=True)
                require(encoded not in seen, "duplicate rule or repeated pagination page")
                seen.add(encoded)
                results.append(rule)
            pages = {}
            for part in link.split(",") if link else []:
                item = re.fullmatch(r'\s*<([^>]+)>;\s*rel="(next|prev|first|last)"\s*', part)
                require(item is not None, "malformed rule pagination")
                url, relation = urlsplit(item[1]), item[2]
                query = parse_qs(url.query, keep_blank_values=True, strict_parsing=True)
                require(url.scheme == "https" and url.netloc == "api.github.com" and url.path == path and not url.fragment and
                        set(query) == {"per_page", "page"} and query["per_page"] == ["100"] and
                        len(query["page"]) == 1 and re.fullmatch(r"[1-9][0-9]*", query["page"][0]), "untrusted rule pagination")
                require(relation not in pages, "ambiguous rule pagination")
                pages[relation] = int(query["page"][0])
                require(pages[relation] <= 10, "rule pagination exceeds bounded complete evidence")
            require("first" not in pages or pages["first"] == 1, "inconsistent first rule page")
            require("prev" not in pages or pages["prev"] == page - 1, "inconsistent previous rule page")
            require("last" not in pages or pages["last"] >= page, "inconsistent last rule page")
            if "last" in pages:
                require(terminal_page is None or terminal_page == pages["last"], "rule pagination terminal page changed")
                terminal_page = pages["last"]
            require(terminal_page is None or page <= terminal_page, "rule pagination passed its terminal page")
            require(terminal_page is None or terminal_page == page or "next" in pages, "incomplete rule pagination: next page omitted")
            if "next" not in pages:
                return results
            require(pages["next"] == page + 1 and bool(data) and (terminal_page is None or pages["next"] <= terminal_page),
                    "untrusted or incomplete rule pagination")
        raise Refused("rule pagination exceeds bounded complete evidence")


def prove_pr(api, event, entry):
    number = event.get("number")
    require(positive(number), "invalid PR event number")
    pr = event.get("pull_request")
    require(isinstance(pr, dict), "pull_request event required")
    live = api.get(f'/repos/{entry["repository"]}/pulls/{number}')
    require(isinstance(live, dict) and live.get("state") == "open" and positive(live.get("number")) and live.get("number") == number, "current open PR evidence unavailable")
    for value in (pr, live):
        for side in ("base", "head"):
            ref = value.get(side, {})
            require(isinstance(ref, dict) and isinstance(ref.get("repo"), dict), "missing PR repository")
            require(positive(ref["repo"].get("id")) and ref["repo"].get("id") == entry["repository_id"] and ref["repo"].get("full_name") == entry["repository"], "unsupported fork or changed PR repository")
            require(isinstance(ref.get("sha"), str) and SHA.fullmatch(ref["sha"]), "invalid PR commit identity")
            if entry.get("producer") in {"first-definition", "repo-docs"}:
                require(ref["repo"].get("private") is True, "first definition requires a private repository")
        require(value["base"].get("ref") in entry["branches"], "unqualified PR base branch")
    require(pr["base"]["ref"] == live["base"]["ref"] and all(pr[s]["sha"] == live[s]["sha"] for s in ("base", "head")), "PR base/head moved since event")
    head_ref = pr["head"].get("ref")
    require(isinstance(head_ref, str) and head_ref and head_ref == live["head"].get("ref"),
            "PR source branch moved since event")
    branch = api.get(f'/repos/{entry["repository"]}/branches/{quote(pr["base"]["ref"], safe="")}')
    require(isinstance(branch, dict) and branch.get("commit", {}).get("sha") == pr["base"]["sha"], "base branch moved since event")
    if entry.get("producer") in {"first-definition", "repo-docs"}:
        merge_flow().verify_tip(branch, pr["base"]["ref"], pr["base"]["sha"])
        require(head_ref not in merge_flow().PERSISTENT, "definition changes require a task branch")
    else:
        # The source ID assignment also governs documentation bootstrap. No checkout
        # metadata or product command can select the release path.
        route = merge_flow().assigned_route(entry["repository_id"])
        op = merge_flow().operation(route, pr["base"]["ref"], head_ref, same_repository=True)
        if op in {"promotion", "snapshot"}:
            merge_flow().verify_tip(branch, pr["base"]["ref"], pr["base"]["sha"])
            source_ref = "dev" if op == "snapshot" else head_ref
            source_tip = api.get(f'/repos/{entry["repository"]}/branches/{source_ref}')
            merge_flow().verify_tip(source_tip, source_ref, pr["head"]["sha"])
            if route == "staged":
                merge_flow().require_release_claim()
        if op == "verify-projection":
            require(entry["profile"] != "documentation-bootstrap", "documentation bootstrap requires ordinary admission")
    return pr["base"]["ref"], pr["base"]["sha"], pr["head"]["sha"]


def lint_documents(root, texts):
    temporary = Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir()).resolve()
    require(all(not temporary.is_relative_to(location) for location in (root, SOURCE)),
            "checking tools must install outside consumer/trusted checkouts")
    checked(["node", str(SOURCE / "actions/ci-markdown/scripts/lint_bootstrap.mjs")], SOURCE,
            timeout=180, data=json.dumps(texts, ensure_ascii=False).encode())


def run(root, event, entries, api):
    repository = event.get("repository", {})
    pr = event.get("pull_request", {})
    require(isinstance(repository, dict) and isinstance(pr, dict), "malformed consumer event")
    entry = select(entries, repository.get("full_name"), repository.get("id"), pr.get("base", {}).get("ref"))
    require(os.environ.get("GITHUB_REPOSITORY") == entry["repository"] and os.environ.get("GITHUB_REPOSITORY_ID") == str(entry["repository_id"]), "event/runtime repository identity mismatch")
    require(entry["profile"] == "documentation-bootstrap", "document validation requires the enrolled documentation profile")
    review = entry.get("review_policy", entry)
    branch, base, head = prove_pr(api, event, entry)
    origin = git(root, "remote", "get-url", "origin").decode().strip()
    require(origin in (f'https://github.com/{entry["repository"]}', f'https://github.com/{entry["repository"]}.git'), "consumer origin mismatch")
    require(git(root, "rev-parse", f"refs/remotes/origin/{branch}").decode().strip() == base, "checkout base does not match current PR base")
    pointer = approved_readme_pointer(root, event, entry)
    strings = admit_tree(root, head, native_pointer=pointer)
    # Exact head checkout, not a synthetic merge; disable the legacy HEAD^2 heuristic.
    safe = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    safe.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1",
                GIT_TERMINAL_PROMPT="0", GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0="core.fsmonitor", GIT_CONFIG_VALUE_0="false",
                GIT_CONFIG_KEY_1="core.hooksPath", GIT_CONFIG_VALUE_1="/dev/null", ALPHAAPPS_POLICY_BASE_REF=base,
                ALPHAAPPS_POLICY_REPO_KIND="code", GITHUB_EVENT_NAME="org_baseline_exact_head")
    if pointer is None:
        require(not policy.incomplete_baseline(policy.baseline_statuses(root)),
                "complete approved structural governing metadata required; definition-only fallback is unsupported")
        result = subprocess.run([sys.executable, "-I", "-B", str(SOURCE / "actions/ci-alphaapps-policy/scripts/validate_product_lifecycle_baseline.py")], cwd=root, env=safe, timeout=45, check=False)
        require(result.returncode == 0, "structural lifecycle validation failed")
    team_configuration(api.rules(entry["repository"], branch), review)
    try:
        lint_documents(root, strings)
    except Refused:
        raise Refused("central data-only Markdown validation failed") from None
    prove_pr(api, event, entry)
    team_configuration(api.rules(entry["repository"], branch), review)
    admit_tree(root, head, native_pointer=pointer)
    return public_receipt(root, event, entries, os.environ.get("BASELINE_SOURCE_SHA"))


def public_receipt(root, event, entries, source_sha):
    """Only validated public subject metadata; never serialize an API/auth result."""
    repository, pr = event["repository"], event["pull_request"]
    entry = select(entries, repository["full_name"], repository["id"], pr["base"]["ref"])
    return {"consumer": entry["repository"], "repository_id": entry["repository_id"], "profile": entry["profile"],
            "base": pr["base"]["sha"], "head": git(root, "rev-parse", "HEAD").decode().strip(),
            "tree": git(root, "rev-parse", "HEAD^{tree}").decode().strip(),
            "source": SOURCE_REPOSITORY, "source_sha": source_sha,
            "team_configuration": "matched; membership, bypass and complete-path coverage require hosted qualification",
            "scope": "structural checks only; approval, Currentness and deployment are separate"}



# Schema 2 is a source capability. The live schema-1 catalog is deliberately unchanged.
DIGEST = re.compile(r"[a-f0-9]{64}\Z")
SCRIPT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9:_-]{0,63}\Z")


def shape(value, keys, subject):
    require(isinstance(value, dict) and set(value) == set(keys.split()), "invalid " + subject + " fields")


def safe_path(value, allow_root=False):
    require(isinstance(value, str) and value and not value.startswith(("/", "-")) and
            not any(ord(c) < 32 or ord(c) == 127 or c == "\\" for c in value), "unsafe path")
    if allow_root and value == ".":
        return value
    require(str(PurePosixPath(value)) == value and all(x not in ("", ".", "..") for x in value.split("/")), "unsafe path")
    return value


def script_ids(value, empty=False):
    require(isinstance(value, list) and (empty or value) and len(value) <= 16 and
            all(isinstance(x, str) and SCRIPT_ID.fullmatch(x) for x in value) and len(set(value)) == len(value), "invalid required script IDs")


def route_schema(value):
    shape(value, "declarations transition reconciliation_sha256", "release route")
    require(isinstance(value["reconciliation_sha256"], str) and DIGEST.fullmatch(value["reconciliation_sha256"]), "missing owner reconciliation")
    declarations = value["declarations"]
    require(isinstance(declarations, list) and len(declarations) in (1, 2) and
            value["transition"] == ("none" if len(declarations) == 1 else "owner-authorized"), "unsupported route transition")
    seen = set()
    for row in declarations:
        shape(row, "kind path start end text", "route declaration")
        require(row["kind"] in ("direct", "staged"), "unknown declared route")
        if row["path"] != "README.md#local-instructions":
            safe_path(row["path"])
            require(row["path"].endswith((".md", ".markdown")), "route declaration must select existing Markdown")
        for key in ("start", "end"):
            require(isinstance(row[key], str) and row[key] and "\n" not in row[key] and "\r" not in row[key] and len(row[key].encode()) <= 256, "invalid route delimiter")
        require(row["start"] != row["end"] and isinstance(row["text"], str) and 0 < len(row["text"].encode()) <= 8192, "invalid route declaration region")
        encoded = json.dumps(row, sort_keys=True)
        require(encoded not in seen, "duplicate route declaration")
        seen.add(encoded)


def application_catalog(data):
    shape(data, "schema_version repositories", "enrollment")
    entries = data["repositories"]
    require(isinstance(entries, list) and 0 < len(entries) <= 32, "invalid enrollment inventory")
    names, ids = set(), set()
    for entry in entries:
        shape(entry, "repository repository_id branches profile producer qualification_subject release_route review_policy components", "schema-2 enrollment")
        name = entry["repository"]
        require(isinstance(name, str) and re.fullmatch(r"ForgingAlpha/[A-Za-z0-9_.-]+", name) and name != SOURCE_REPOSITORY, "invalid consumer identity")
        require(positive(entry["repository_id"]) and name not in names and entry["repository_id"] not in ids, "ambiguous enrollment")
        names.add(name)
        ids.add(entry["repository_id"])
        review = entry["review_policy"]
        require(isinstance(review, dict), "missing review policy")
        if review.get("kind") == "codeowners":
            shape(review, "kind", "CODEOWNERS policy")
        else:
            shape(review, "kind team_id minimum_approvals", "team policy")
            require(review["kind"] == "qualified-team" and positive(review["team_id"]) and positive(review["minimum_approvals"]), "invalid team policy")
        if entry["profile"] == "documentation-bootstrap":
            require(entry["producer"] == "bootstrap" and entry["components"] == [] and
                    entry["release_route"] == {"kind": "not-applicable"} and entry["qualification_subject"] == {"kind": "none"} and
                    review["kind"] == "qualified-team" and entry["branches"] in (["dev"], ["dev", "main"]), "invalid schema-2 bootstrap")
            continue
        require(entry["profile"] in ("astro", "rust", "mixed") and entry["producer"] in ("central-product", "qualification"), "unsupported profile/producer")
        route_schema(entry["release_route"])
        staged = any(x["kind"] == "staged" for x in entry["release_route"]["declarations"])
        require(entry["branches"] == ["dev", "staging", "main"] if staged else entry["branches"] in (["dev"], ["dev", "main"]), "invalid declared branch selection")
        qualification = entry["qualification_subject"]
        if entry["producer"] == "central-product":
            require(qualification == {"kind": "none"}, "unexpected qualification subject")
        else:
            shape(qualification, "kind branch legacy_workflow", "qualification subject")
            require(qualification["kind"] == "legacy-ci" and qualification["branch"] in entry["branches"], "invalid qualification branch")
            legacy = qualification["legacy_workflow"]
            shape(legacy, "path blob job_id", "legacy workflow")
            safe_path(legacy["path"])
            require(re.fullmatch(r"\.github/workflows/[^/]+\.ya?ml", legacy["path"]) and
                    isinstance(legacy["blob"], str) and SHA.fullmatch(legacy["blob"]) and
                    isinstance(legacy["job_id"], str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", legacy["job_id"]), "invalid legacy workflow identity")
        components = entry["components"]
        require(isinstance(components, list) and 0 < len(components) <= 16, "missing complete component inventory")
        roots, kinds = [], set()
        for component in components:
            require(isinstance(component, dict), "invalid component")
            kind = component.get("kind")
            fields = "kind root tests"
            if kind == "astro":
                fields += " static_scripts"
                if "website_browser" in component:
                    fields += " website_browser"
                    require(component["website_browser"] == "playwright-axe", "unsupported website browser check")
            shape(component, fields, "component")
            require(kind in ("rust", "astro"), "unsupported component kind")
            roots.append(safe_path(component["root"], True))
            kinds.add(kind)
            if kind == "rust":
                require(component["tests"] == ["cargo-all"], "unsupported Rust test obligation")
            else:
                script_ids(component["static_scripts"], True)
                tests = component["tests"]
                require(isinstance(tests, dict), "missing explicit test selection")
                if tests.get("kind") == "required":
                    shape(tests, "kind scripts", "required tests")
                    script_ids(tests["scripts"])
                else:
                    shape(tests, "kind evidence_sha256", "no-tests decision")
                    require(tests["kind"] == "owner-declared-none" and isinstance(tests["evidence_sha256"], str) and DIGEST.fullmatch(tests["evidence_sha256"]), "missing no-tests owner decision")
        require(len(set(roots)) == len(roots) and roots == sorted(roots), "duplicate or unsorted component roots")
        require(kinds == ({"rust", "astro"} if entry["profile"] == "mixed" else {entry["profile"]}), "profile/component mismatch")
    return entries


class StrictYaml(yaml.BaseLoader):
    """Data only; retain YAML event 'on', reject duplicate keys and aliases."""
    def compose_node(self, parent, index):
        require(not self.check_event(yaml.AliasEvent), "YAML aliases are unsupported")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            require(key_node.tag == "tag:yaml.org,2002:str", "invalid YAML mapping key")
            key = self.construct_object(key_node, deep=deep)
            require(isinstance(key, str) and key not in result, "duplicate YAML key")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def yaml_data(data):
    require(len(data) <= 1024 * 1024, "YAML input exceeds limit")
    # BaseLoader does not execute tags; reject explicit tags rather than silently treating them as data.
    try:
        require(not any(isinstance(token, yaml.TagToken) for token in yaml.scan(data)), "explicit YAML tags unsupported")
        value = yaml.load(data, Loader=StrictYaml)
    except (yaml.YAMLError, RecursionError):
        raise Refused("malformed or excessive YAML") from None
    require(isinstance(value, dict), "YAML mapping required")
    return value


def clean_inventory(root, head, *, native_pointer=None):
    require(root == root.resolve() and git(root, "rev-parse", "--show-toplevel").decode().strip() == str(root), "explicit physical consumer root required")
    require(isinstance(head, str) and SHA.fullmatch(head) and git(root, "rev-parse", "HEAD").decode().strip() == head, "consumer checkout differs from PR head")
    require(git(root, "rev-parse", "--show-object-format").strip() == b"sha1", "unsupported Git object format")
    require(not git(root, "diff", "--no-ext-diff", "--no-textconv", "--name-only", "HEAD", "--") and
            not git(root, "ls-files", "--others", "-z", limit=16 * 1024 * 1024), "modified or untracked consumer inputs")
    raw = git(root, "ls-tree", "-rz", "--full-tree", head, limit=32 * 1024 * 1024)
    require(raw.endswith(b"\0"), "empty/incomplete tree")
    records = raw[:-1].split(b"\0")
    require(len(records) <= 100000, "tracked tree exceeds limit")
    inventory = {}
    for record in records:
        meta, name = record.split(b"\t", 1)
        mode, kind, oid = meta.decode().split()
        name = safe_path(name.decode("utf-8"))
        require(name not in inventory and kind == "blob" and mode in ("100644", "100755", "120000"), "duplicate/unsupported tracked entry")
        target = root / name
        for parent in target.parents:
            if parent == root:
                break
            require(stat.S_ISDIR(parent.lstat().st_mode), "linked input ancestor")
        if mode == "120000":
            expected = {"CLAUDE.md": "AGENTS.md"} if native_pointer else dict.fromkeys(ALIASES, "PROJECT.md")
            require(name in expected and target.is_symlink() and os.readlink(target) == expected[name],
                    "unsupported linked application input")
        else:
            require(stat.S_ISREG(target.lstat().st_mode), "nonregular application input")
        inventory[name] = (mode, oid)
    require((README_REQUIRED if native_pointer else REQUIRED) <= set(inventory), "missing required governing/project input")
    if native_pointer:
        require("PROJECT.md" not in inventory, "competing native project instructions")
        for name in ALIASES:
            if inventory[name][0] != "120000":
                require(inventory[name][0] == "100644" and tracked_bytes(root, inventory, name) == native_pointer,
                        "invalid native README instruction pointer")

    return inventory


def tracked_bytes(root, inventory, name, limit=1024 * 1024):
    require(name in inventory and inventory[name][0] in ("100644", "100755"), "missing tracked regular input: " + name)
    data, info = read_regular(root / name, limit)
    require(hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest() == inventory[name][1], "changed tracked bytes: " + name)
    require(bool(info.st_mode & 0o111) == (inventory[name][0] == "100755"), "changed tracked executable mode")
    return data


def root_file(component, name):
    return name if component["root"] == "." else component["root"] + "/" + name


def refuse_compiler_selectors(config, cargo=False):
    environment = config.get("env", {})
    require(isinstance(environment, dict) and not COMPILER_SELECTORS.intersection(environment), "alternative compiler environment selector")
    if cargo:
        build = config.get("build", {})
        require(isinstance(build, dict) and not {"rustc", "rustc-wrapper", "rustc-workspace-wrapper"}.intersection(build), "alternative Cargo compiler selector")


def classify(root, inventory, entry):
    manifests = {name for name in inventory if PurePosixPath(name).name in ("Cargo.toml", "package.json")}
    require(len(manifests) <= 256, "manifest inventory exceeds limit")
    parsed, size = {}, 0
    for name in sorted(manifests):
        data = tracked_bytes(root, inventory, name)
        size += len(data)
        require(size <= 8 * 1024 * 1024, "manifest bytes exceed limit")
        parsed[name] = decode(data) if name.endswith(".json") else tomllib.loads(data.decode())
        require(isinstance(parsed[name], dict), "manifest must be an object")
    astro = {root_file(c, "package.json") for c in entry["components"] if c["kind"] == "astro"}
    require(astro == {n for n in manifests if n.endswith("package.json")}, "undeclared or missing Astro component")
    rust_roots = {root_file(c, "Cargo.toml") for c in entry["components"] if c["kind"] == "rust"}
    require(rust_roots <= manifests, "missing Rust root manifest")
    require(bool(rust_roots) == any(n.endswith("Cargo.toml") for n in manifests), "undeclared Rust component")
    expected_locks = set()
    for c in entry["components"]:
        lock = root_file(c, "Cargo.lock" if c["kind"] == "rust" else "package-lock.json")
        expected_locks.add(lock)
        data = tracked_bytes(root, inventory, lock, 64 * 1024 * 1024)
        if c["kind"] == "astro":
            package = parsed[root_file(c, "package.json")]
            require("workspaces" not in package, "npm workspaces unsupported")
            dependencies = {}
            for key in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
                value = package.get(key, {})
                require(isinstance(value, dict), "invalid npm dependencies")
                dependencies.update(value)
            require(all(tool in dependencies for tool in ("astro", "eslint", "prettier")), "missing locked Astro tools")
            if "website_browser" in c:
                dev_dependencies = package.get("devDependencies", {})
                require(all(tool in dev_dependencies for tool in ("@playwright/test", "@axe-core/playwright")),
                        "missing website browser development dependencies")
                tracked_bytes(root, inventory, root_file(c, "site-browser.json"))
            require(all(isinstance(v, str) and not v.startswith(("file:", "link:", "workspace:")) for v in dependencies.values()), "unsupported local npm dependency")
            scripts = package.get("scripts")
            required_ids = ["build"] + c["static_scripts"] + (c["tests"]["scripts"] if c["tests"]["kind"] == "required" else [])
            require(isinstance(scripts, dict) and all(isinstance(scripts.get(n), str) and scripts[n].strip() for n in required_ids), "missing required npm script")
            require(isinstance(decode(data), dict), "invalid npm lock")
        else:
            require(bool(data.strip()), "empty Cargo lock")
    actual_locks = {n for n in inventory if PurePosixPath(n).name in ("Cargo.lock", "package-lock.json")}
    require(actual_locks == expected_locks, "undeclared/orphan lock")
    unsupported = {"yarn.lock", "pnpm-lock.yaml", "mix.exs", "pyproject.toml", "requirements.txt", "go.mod", "Gemfile", "composer.json", "Pipfile"}
    require(not any(PurePosixPath(n).name in unsupported for n in inventory), "unsupported ecosystem/workspace input")
    for name in inventory:
        leaf = PurePosixPath(name).name
        if PurePosixPath(name).parent.name == ".cargo" and leaf in ("config", "config.toml"):
            refuse_compiler_selectors(tomllib.loads(tracked_bytes(root, inventory, name).decode()), cargo=True)
        if name == ".node-version" and entry["profile"] == "astro":
            continue
        require(leaf not in ("rust-toolchain", "rust-toolchain.toml", ".tool-versions", ".node-version", ".nvmrc") and
                (not ((leaf.startswith(("mise.", ".mise.")) and leaf.endswith(".toml")) or leaf == "mise.lock" or "/mise/" in name or name.startswith(".mise/")) or name in ("mise.toml", "mise.lock")), "unsupported runtime override")
    return parsed


def producer_check(root, inventory, entry, branch):
    qualification = entry["qualification_subject"]
    legacy = qualification.get("legacy_workflow") if entry["producer"] == "qualification" else None
    if legacy:
        require(branch == qualification["branch"], "qualification branch mismatch")
    found = False
    for name in sorted(inventory):
        if not re.fullmatch(r"\.github/workflows/[^/]+\.ya?ml", name):
            continue
        workflow = yaml_data(tracked_bytes(root, inventory, name))
        triggers = workflow.get("on")
        require(isinstance(triggers, (str, list, dict)), "unknown workflow triggers")
        events = [triggers] if isinstance(triggers, str) else list(triggers)
        require(all(isinstance(event, str) for event in events), "invalid workflow event")
        jobs = workflow.get("jobs")
        require(isinstance(jobs, dict) and jobs, "missing workflow jobs")
        for job_id, job in jobs.items():
            require(isinstance(job, dict) and "uses" not in job, "unresolved reusable workflow producer")
            label = job.get("name", job_id)
            require(isinstance(label, str) and "${{" not in label, "unresolved dynamic producer")
            if label != "CI":
                continue
            require(legacy and name == legacy["path"] and job_id == legacy["job_id"] and inventory[name][1] == legacy["blob"] and
                    "matrix" not in job.get("strategy", {}), "independent CI producer remains")
            require(not found, "duplicate CI producer")
            found = True
    require(found if legacy else not found, "qualified legacy producer missing")


def declared_route(root, entry, base, head):
    declarations = entry["release_route"]["declarations"]
    matches = []
    for revision in (base, head):
        matching = []
        for i, row in enumerate(declarations):
            # Git reads committed data, not consumer-supplied executable/config code.
            selected = row["path"] == "README.md#local-instructions"
            path = "README.md" if selected else row["path"]
            mode = git(root, "ls-tree", revision, "--", path).decode().split()
            if not mode or mode[0] != "100644":
                continue
            data = git(root, "show", revision + ":" + path, limit=512 * 1024)
            if selected:
                # During transition the legacy README can exist as ordinary navigation.
                if not readme_route().layouts(root, revision, policy)[2]:
                    continue
                data = policy.readme_sections(data).sections["Local Instructions"]
            lines = data.decode("utf-8").splitlines(keepends=True)
            starts = [n for n, line in enumerate(lines) if line.rstrip("\r\n") == row["start"]]
            ends = [n for n, line in enumerate(lines) if line.rstrip("\r\n") == row["end"]]
            require(len(starts) <= 1 and len(ends) <= 1, "ambiguous route delimiters")
            if not starts or not ends:
                continue
            require(starts[0] < ends[0], "invalid route delimiter order")
            if "".join(lines[starts[0] + 1:ends[0]]) == row["text"]:
                matching.append(i)
        require(len(matching) == 1, "route declaration differs from owner reconciliation")
        matches.append(matching[0])
    require(matches[0] == matches[1] or (entry["release_route"]["transition"] == "owner-authorized" and matches == [0, 1]), "unsupported route declaration transition")
    return "staged" if any(declarations[i]["kind"] == "staged" for i in matches) else "direct"


def application_integrity(root, inventory, entry, manifests, runtime_data=None):
    if entry["profile"] == "astro":
        native = load_checking_module("astro_runtime", "actions/ci-astro/scripts/read_runtime.py")
        node = native.node_version(tracked_bytes(root, inventory, ".node-version"))
        npm_versions = {native.npm_version(manifests[root_file(c, "package.json")]) for c in entry["components"]}
        require(len(npm_versions) == 1, "Astro packages must agree on the site's exact npm version")
        return {"tools": {"node": node, "npm": npm_versions.pop()}}

    runtime = load_checking_module("org_runtime", "actions/ci-runtime-profile/scripts/validate_runtime_profile.py")
    data = runtime_data if runtime_data is not None else decode((SOURCE / "runtime-profiles/catalog.json").read_bytes())
    runtime.validate_catalog(data)
    policy_data = decode(tracked_bytes(root, inventory, ".github/update-policy.json"))
    runtime.validate_policy_assignment(data, entry["repository"], policy_data)
    config = tomllib.loads(tracked_bytes(root, inventory, "mise.toml").decode())
    refuse_compiler_selectors(config)
    lock = tomllib.loads(tracked_bytes(root, inventory, "mise.lock").decode())
    tuple_id = runtime.validate_projection(data, entry["repository"], config, lock)
    tools = runtime.current_tuple(data, entry["repository"])["tools"]
    required_tools = {"node" if c["kind"] == "astro" else "rust" for c in entry["components"]}
    require(required_tools <= set(tools), "assigned runtime lacks component tools")
    return {"tuple": tuple_id, "tools": {key: value["version"] for key, value in tools.items()}}


def app_plan(root, event, entry, source_sha, runtime_data=None):
    pr = event["pull_request"]
    base, head, branch = pr["base"]["sha"], pr["head"]["sha"], pr["base"]["ref"]
    pointer = approved_readme_pointer(root, event, entry)
    inventory = clean_inventory(root, head, native_pointer=pointer)
    manifests = classify(root, inventory, entry)
    producer_check(root, inventory, entry, branch)
    route = declared_route(root, entry, base, head)
    assigned = merge_flow().assigned_route(entry["repository_id"])
    if assigned == "development":
        require(entry["branches"] == ["dev"], "development assignment has no release target")
        route = assigned
    else:
        require(assigned == route, "product declaration conflicts with assigned release route")
    runtime = application_integrity(root, inventory, entry, manifests, runtime_data)
    return {"schema_version": 2, "consumer": entry["repository"], "repository_id": entry["repository_id"], "pr": event["number"],
            "branch": branch, "base": base, "head": head, "tree": git(root, "rev-parse", "HEAD^{tree}").decode().strip(),
            "source_sha": source_sha, "enrollment_sha256": hashlib.sha256(json.dumps(entry, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
            "profile": entry["profile"], "producer": entry["producer"], "route": route, "runtime": runtime,
            "components": entry["components"], "manifests": sorted(manifests),
            "review_policy": entry["review_policy"],
            "checking_fingerprints": {name: hashlib.sha256((SOURCE / name).read_bytes()).hexdigest() for name in
                                      ("actions/ci-org-baseline/enrollment.json", "runtime-profiles/catalog.json",
                                       "actions/ci-org-baseline/scripts/baseline.py", "actions/ci-merge-flow/routes.json",
                                       "actions/ci-merge-flow/scripts/check_merge_flow.py")},
            "required_jobs": ["baseline", "static", "tests"]}


def clean_env():
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k not in COMPILER_SELECTORS and k not in
           {"GITHUB_TOKEN", "GH_TOKEN", "GITHUB_LICENSE_TOKEN", "MISE_GITHUB_TOKEN", "INPUT_GITHUB_TOKEN",
            "ACTIONS_RUNTIME_TOKEN", "ACTIONS_ID_TOKEN_REQUEST_TOKEN", "NODE_OPTIONS", "NODE_PATH"}}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0",
               GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0="core.fsmonitor", GIT_CONFIG_VALUE_0="false", GIT_CONFIG_KEY_1="core.hooksPath", GIT_CONFIG_VALUE_1="/dev/null")
    return env


def checked(command, root, env=None, capture=False, timeout=300, data=None, capture_limit=1024 * 1024):
    environment = clean_env() if env is None else env
    if not capture:
        result = subprocess.run(command, cwd=root, env=environment, input=data, timeout=timeout, check=False)
        require(result.returncode == 0, "required command failed: " + Path(command[0]).name)
        return None
    # Runtime/version and Cargo metadata reads have no stdin and bounded complete
    # stdout/stderr. Kill the entire subprocess group on overflow or timeout.
    require(data is None and type(capture_limit) is int and 0 < capture_limit <= 8 * 1024 * 1024, "unsupported bounded capture")
    output, counts = bytearray(), {"stdout": 0, "stderr": 0}
    deadline = time.monotonic() + timeout
    with subprocess.Popen(command, cwd=root, env=environment, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True) as process:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ, ("stdout", capture_limit))
                selector.register(process.stderr, selectors.EVENT_READ, ("stderr", 65536))
                while selector.get_map():
                    remaining = deadline - time.monotonic()
                    require(remaining > 0, "required command timed out")
                    events = selector.select(remaining)
                    require(events, "required command timed out")
                    for key, _ in events:
                        name, cap = key.data
                        chunk = os.read(key.fd, min(65536, cap - counts[name] + 1))
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        counts[name] += len(chunk)
                        require(counts[name] <= cap, "required command output exceeds bounded capture")
                        if name == "stdout":
                            output.extend(chunk)
            remaining = deadline - time.monotonic()
            require(remaining > 0 and process.wait(timeout=remaining) == 0, "required captured command failed")
        finally:
            if process.returncode is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=5)
    return bytes(output)


def source_script(path, *args):
    return [sys.executable, "-I", "-B", str(SOURCE / path), *map(str, args)]


def tool_step(action, name):
    value = yaml_data((SOURCE / "actions" / action / "action.yml").read_bytes())
    rows = [s for s in value["runs"]["steps"] if s.get("name") == name]
    require(len(rows) == 1, "missing/duplicate trusted tool step")
    return rows[0]


def mise_version():
    version = tool_step("ci-elixir", "Install exact locked runtime")["with"]["version"]
    require(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version), "invalid owned mise version")
    return version


def literal_values():
    lint = tool_step("ci-github-actions", "Install actionlint")["env"]
    audit = tool_step("ci-rust", "Install cargo-audit")["env"]["CARGO_AUDIT_VERSION"]
    result = {"actionlint_version": lint["ACTIONLINT_VERSION"], "actionlint_sha256": lint["ACTIONLINT_SHA256"], "audit_version": audit}
    require(all(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", result[k]) for k in ("actionlint_version", "audit_version")) and
            DIGEST.fullmatch(result["actionlint_sha256"]), "invalid owned tool literal")
    return result


def application_common(root, event, entry, api, plan):
    safe = clean_env()
    safe.update(ALPHAAPPS_POLICY_BASE_REF=plan["base"], ALPHAAPPS_POLICY_REPO_KIND="code", GITHUB_EVENT_NAME="org_baseline_exact_head")
    pointer = approved_readme_pointer(root, event, entry)
    if pointer is None:
        require(not policy.incomplete_baseline(policy.baseline_statuses(root)), "complete approved structural governing metadata required")
        checked(source_script("actions/ci-alphaapps-policy/scripts/validate_product_lifecycle_baseline.py"), root, safe)
    if entry["review_policy"]["kind"] == "codeowners":
        checked(source_script("actions/ci-alphaapps-policy/scripts/validate_codeowners_contract.py"), root, safe)
    else:
        team_configuration(api.rules(entry["repository"], plan["branch"]), entry["review_policy"])
    operation = merge_flow().operation(plan["route"], plan["branch"], event["pull_request"]["head"]["ref"],
                                     same_repository=True)  # prove_pr binds both repositories before this job.
    if operation == "verify-projection":
        proof_env = clean_env()
        proof_env["GH_TOKEN"] = os.environ.get("GITHUB_TOKEN", "")
        checked(source_script("actions/security-patch/scripts/security_patch.py") + [
            "verify-ci-admission", "--repository", entry["repository"], "--pull-request",
            str(event["number"]), "--target-branch", "main"], root, proof_env)
    inventory = clean_inventory(root, plan["head"], native_pointer=pointer)
    texts, total = {}, 0
    for name in sorted(inventory):
        if name.endswith((".md", ".markdown")) and inventory[name][0] != "120000":
            data = tracked_bytes(root, inventory, name, 512 * 1024)
            total += len(data)
            require(total <= 8 * 1024 * 1024 and b"\0" not in data, "Markdown text exceeds supported boundary")
            texts[name] = data.decode("utf-8")
    lint_documents(root, texts)
    values = literal_values()
    lint_env = clean_env() | {"ACTIONLINT_VERSION": values["actionlint_version"], "ACTIONLINT_SHA256": values["actionlint_sha256"]}
    # Isolated output file avoids exposing intermediate outputs as plan authority.
    with tempfile.TemporaryDirectory(dir=os.environ.get("RUNNER_TEMP")) as directory:
        output = Path(directory) / "output"
        lint_env["GITHUB_OUTPUT"] = str(output)
        checked(["bash", str(SOURCE / "actions/ci-github-actions/scripts/install_actionlint.sh")], SOURCE, lint_env)
        executable = str(Path(os.environ.get("RUNNER_TEMP", tempfile.gettempdir())) / ("actionlint-" + values["actionlint_version"]) / "actionlint")
        workflows = sorted(str(root / n) for n in inventory if re.fullmatch(r"\.github/workflows/[^/]+\.ya?ml", n))
        if workflows:
            checked([executable, "-color", *workflows], root)
    checked(source_script("actions/ci-github-actions/scripts/check_workflows.py", "--root", root), root)
    # Canonical CLI covers actions/**/action.yml. Account for other tracked Action
    # locations/extensions without duplicating its covered validation.
    remaining = [name for name in inventory if PurePosixPath(name).name in ("action.yml", "action.yaml") and
                 not (name.startswith("actions/") and name.endswith("/action.yml"))]
    if remaining:
        checker = load_checking_module("org_workflow_safety", "actions/ci-github-actions/scripts/check_workflows.py")
        errors = []
        allowlists = checker.load_allowlists(root, checker.DEFAULT_ALLOWLIST_PATH, errors)
        for name in sorted(remaining):
            yaml_data(tracked_bytes(root, inventory, name))
            checker.validate_action(Path(name), errors, root=root, allowlists=allowlists)
        require(not errors, "additional tracked Action safety validation failed")
    checked(source_script("actions/ci-dependabot-coverage/scripts/check_dependabot_coverage.py", "--root", root), root)
    checked(source_script("actions/ci-update-ownership/scripts/validate_update_ownership.py", "--repository-root", root,
                          "--default-branch", event["repository"]["default_branch"], "--policy", ".github/update-policy.json",
                          "--renovate", "renovate.json", "--dependabot", ".github/dependabot.yml"), root)


def verify_runtime(root, plan):
    if plan["profile"] == "astro":
        for tool, prefix in (("node", "v"), ("npm", "")):
            expected = prefix + plan["runtime"]["tools"][tool]
            actual = checked([tool, "--version"], root, capture=True, capture_limit=4096).decode().rstrip("\r\n")
            require(actual == expected, f"selected runtime differs: expected {tool} {expected}, found {actual}")
        return
    for tool, version in plan["runtime"]["tools"].items():
        if tool not in ("node", "rust"):
            continue
        command = "node" if tool == "node" else "rustc"
        output = checked(["mise", "exec", "--", command, "--version"], root, capture=True, capture_limit=4096).decode().strip()
        require(output == "v" + version if tool == "node" else output.startswith("rustc " + version + " "), "selected runtime differs from approved tuple")


def rust_workspace(root, component, manifests):
    cwd = root / component["root"]
    output = checked(["mise", "exec", "--", "cargo", "metadata", "--locked", "--format-version", "1", "--no-deps"], cwd, capture=True, capture_limit=8 * 1024 * 1024)
    value = decode(output)
    require(isinstance(value, dict) and value.get("version") == 1 and value.get("workspace_root") == str(cwd.resolve()), "Cargo workspace root mismatch")
    members, packages = value.get("workspace_members"), value.get("packages")
    require(isinstance(members, list) and members and len(set(members)) == len(members) and isinstance(packages, list), "invalid workspace members")
    package_map = {p["id"]: p for p in packages if isinstance(p, dict) and isinstance(p.get("id"), str)}
    require(len(package_map) == len(packages) and set(package_map) == set(members), "unexpected metadata package membership")
    covered = {root_file(component, "Cargo.toml")}
    for member in members:
        package = package_map[member]
        path = Path(package.get("manifest_path", ""))
        require(path.is_absolute() and path == path.resolve() and root in path.parents, "external/linked Cargo member")
        relative = path.relative_to(root).as_posix()
        require(relative in manifests, "untracked Cargo member")
        covered.add(relative)
        dependencies = package.get("dependencies", [])
        require(isinstance(dependencies, list), "invalid Cargo dependencies")
        for dep in dependencies:
            if dep.get("path") is not None:
                dependency_manifest = str(Path(dep["path"]).resolve() / "Cargo.toml")
                require(dependency_manifest in {p["manifest_path"] for p in packages}, "unsupported external/nonmember path dependency")
    return covered


def execute_products(root, plan, phase):
    require(phase in ("static", "tests"), "unsupported product phase")
    verify_runtime(root, plan)
    results, covered = [], set()
    # Prove complete Rust coverage before any component's product helpers,
    # including an earlier Astro component in the same ordered profile.
    if phase == "static":
        for component in plan["components"]:
            if component["kind"] == "rust":
                actual = rust_workspace(root, component, plan["manifests"])
                require(not covered & actual, "overlapping Cargo workspaces")
                covered.update(actual)
        require(covered == {n for n in plan["manifests"] if n.endswith("Cargo.toml")}, "undeclared/uncovered Cargo manifest")
    values = literal_values()
    runtime_command = [] if plan["profile"] == "astro" else ["mise", "exec", "--"]
    for index, c in enumerate(plan["components"]):
        cwd = root / c["root"]
        helper = SOURCE / ("actions/ci-" + c["kind"] + "/scripts/check_" + c["kind"] + ".sh")
        env = clean_env() | {"CARGO_AUDIT_VERSION": values["audit_version"]}
        def run_step(step, *args):
            checked([*runtime_command, "bash", str(helper), "central", step, *args], cwd, env, timeout=1200)
        website_result = {}
        if phase == "static":
            if c["kind"] == "rust":
                for step in ("fmt", "clippy", "check", "install-audit", "audit"):
                    run_step(step)
            else:
                for step in ("install", "format", "lint", "types", "build"):
                    run_step(step)
                if "website_browser" in c:
                    # The later owner-selected scripts may intentionally rebuild another variant.
                    mode = "release" if plan["branch"] == "main" else "pr"
                    browser = SOURCE / "actions/ci-site-browser"
                    for script in ("install.cjs", "run.cjs"):
                        checked([*runtime_command, "node", str(browser / script), mode], cwd, env, timeout=1200)
                    website_result = {"website_browser": mode}
                for script in c["static_scripts"]:
                    run_step("script", script)
        elif c["kind"] == "rust":
            run_step("test")
        elif c["tests"]["kind"] == "required":
            run_step("install")
            for script in c["tests"]["scripts"]:
                run_step("script", script)
        results.append({"index": index, "kind": c["kind"], "root": c["root"], "result": "no-tests" if phase == "tests" and c["kind"] == "astro" and c["tests"]["kind"] == "owner-declared-none" else "success", **website_result})
    return {"schema_version": 1, "phase": phase, "plan_sha256": plan_digest(plan), "components": results}


def plan_digest(plan):
    return hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def aggregate(plan, needs):
    require(isinstance(needs, dict), "missing job results")
    required = plan["required_jobs"]
    require(set(needs) == {"baseline", "static", "tests"}, "missing/unknown job result")
    for job in required:
        require(isinstance(needs[job], dict) and needs[job].get("result") == "success", "required job did not succeed: " + job)
        outputs = needs[job].get("outputs")
        require(isinstance(outputs, dict) and outputs.get("source_sha") == plan["source_sha"],
                "job source differs from defining workflow SHA: " + job)
    # Admission is mandatory for every profile, including bootstrap, whose product
    # lanes are deliberately skipped. Never accept a newly rederived final plan in
    # place of the exact plan that passed admission under the resolved source.
    raw = needs["baseline"]["outputs"].get("plan")
    require(isinstance(raw, str) and len(raw.encode()) <= 65536, "missing/oversized admitted plan")
    admitted = decode(raw.encode())
    require(isinstance(admitted, dict) and plan_digest(admitted) == plan_digest(plan),
            "admitted plan differs from rederived trusted source")
    if plan["profile"] == "documentation-bootstrap":
        require(all(needs[j].get("result") == "skipped" for j in ("static", "tests")), "unexpected bootstrap product execution")
        return
    for phase in ("static", "tests"):
        raw = needs[phase].get("outputs", {}).get("receipt")
        require(isinstance(raw, str) and len(raw.encode()) <= 65536, "missing/oversized component receipt")
        receipt = decode(raw.encode())
        shape(receipt, "schema_version phase plan_sha256 components", "component receipt")
        require(type(receipt["schema_version"]) is int and receipt["schema_version"] == 1 and receipt["phase"] == phase and receipt["plan_sha256"] == plan_digest(plan), "component receipt identity mismatch")
        expected = [{"index": i, "kind": c["kind"], "root": c["root"], "result": "no-tests" if phase == "tests" and c["kind"] == "astro" and c["tests"]["kind"] == "owner-declared-none" else "success"} for i, c in enumerate(plan["components"])]
        if phase == "static":
            for component, row in zip(plan["components"], expected):
                if "website_browser" in component:
                    row["website_browser"] = "release" if plan["branch"] == "main" else "pr"
        require(isinstance(receipt["components"], list) and all(isinstance(row, dict) and type(row.get("index")) is int for row in receipt["components"]), "invalid typed component result")
        require(receipt["components"] == expected, "missing/mismatched/failed component result")


def emit_outputs(values):
    target = os.environ.get("GITHUB_OUTPUT")
    if not target:
        return
    with open(target, "a", encoding="utf-8") as stream:
        for key, value in values.items():
            require(re.fullmatch(r"[a-z_]+", key), "invalid output key")
            encoded = json.dumps(value, separators=(",", ":")) if not isinstance(value, str) else value
            require("\n" not in encoded and "\r" not in encoded and len(encoded.encode()) <= 65536, "unsafe/oversized output")
            stream.write(key + "=" + encoded + "\n")


def source_identity(source_sha):
    require(isinstance(source_sha, str) and SHA.fullmatch(source_sha) and git(SOURCE, "rev-parse", "HEAD").decode().strip() == source_sha, "trusted checkout differs from defining workflow SHA")
    require(not git(SOURCE, "status", "--porcelain", "--untracked-files=all"), "trusted checking source is modified")


def event_subject(root, event, entries, *, allow_first_definition=False, repo_docs=False):
    repo, pr = event.get("repository"), event.get("pull_request")
    require(isinstance(repo, dict) and isinstance(pr, dict) and isinstance(pr.get("base"), dict),
            "malformed consumer event")
    name, identity, base = repo.get("full_name"), repo.get("id"), pr["base"]
    require(isinstance(name, str) and positive(identity), "invalid event repository")
    known = any(e["repository"].casefold() == name.casefold() or e["repository_id"] == identity for e in entries)
    if repo_docs:
        require(not known, "centrally enrolled repository requires its existing CI profile")
    if known or not (allow_first_definition or repo_docs):
        entry = select(entries, name, identity, base.get("ref"))
    else:
        branch = base.get("ref")
        require(re.fullmatch(r"ForgingAlpha/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,99}", name)
                and name.casefold() != SOURCE_REPOSITORY.casefold()
                and repo.get("private") is True and repo.get("html_url") == "https://github.com/" + name
                and branch in (("dev",) if repo_docs else ("dev", "main")),
                "first definition requires a private same-org subject on a supported target")
        number, head = event.get("number"), pr.get("head")
        require(positive(number) and positive(pr.get("number")) and pr["number"] == number
                and pr.get("state") == "open" and isinstance(head, dict)
                and isinstance(head.get("ref"), str) and head["ref"]
                and os.environ.get("GITHUB_EVENT_NAME") == "pull_request"
                and os.environ.get("GITHUB_SERVER_URL") == "https://github.com"
                and os.environ.get("GITHUB_API_URL") == "https://api.github.com"
                and os.environ.get("GITHUB_REF") == f"refs/pull/{number}/merge"
                and os.environ.get("GITHUB_HEAD_REF") == head["ref"] and os.environ.get("GITHUB_BASE_REF") == branch,
                "native first-definition PR identity disagrees with runner")
        git(root, "check-ref-format", "refs/heads/" + head["ref"])
        for side in (base, head):
            require(isinstance(side.get("repo"), dict) and side["repo"].get("private") is True
                    and side["repo"].get("html_url") == repo["html_url"], "private same-repository PR required")
        entry = {"repository": name, "repository_id": identity, "branches": [branch],
                 "profile": "documentation-bootstrap", "producer": "repo-docs" if repo_docs else "first-definition"}
    require(os.environ.get("GITHUB_REPOSITORY") == name and os.environ.get("GITHUB_REPOSITORY_ID") == str(identity),
            "event/runtime identity mismatch")
    for side in ("head", "base"):
        value = pr.get(side, {})
        require(value.get("repo", {}).get("full_name") == entry["repository"] and type(value.get("repo", {}).get("id")) is int and value["repo"]["id"] == entry["repository_id"] and
                isinstance(value.get("sha"), str) and SHA.fullmatch(value["sha"]), "fork or malformed PR subject")
    require(positive(event.get("number")) and git(root, "remote", "get-url", "origin").decode().strip() in
            ("https://github.com/" + entry["repository"], "https://github.com/" + entry["repository"] + ".git"), "invalid PR/origin")
    require(git(root, "rev-parse", "refs/remotes/origin/" + pr["base"]["ref"]).decode().strip() == pr["base"]["sha"], "consumer base checkout mismatch")
    if entry.get("producer") in {"first-definition", "repo-docs"}:
        require(git(root, "rev-parse", "HEAD").decode().strip() == pr["head"]["sha"], "checkout differs from PR head")
        if not repo_docs:
            verify_seed(root, base["sha"], pr["head"]["sha"])
    return entry


def verify_seed(root, base, head):
    require(base != head and git(root, "rev-parse", "--is-shallow-repository").strip() == b"false",
            "complete first-definition ancestry required")
    require(git(root, "rev-list", "--max-parents=0", head).decode().splitlines() == [base],
            "protected seed must be the candidate's sole ancestor root")
    seed = git(root, "ls-tree", "-z", "--full-tree", base)
    require(re.fullmatch(rb"100644 blob [a-f0-9]{40}\tREADME\.md\x00", seed), "seed must contain only regular README.md")


def registered_definition(api, event, entry):
    evidence = api.get(f'/repos/{entry["repository"]}/properties/values')
    pr = event["pull_request"]
    return first_definition.registration(evidence, event["number"], pr["head"]["sha"], branch=pr["base"]["ref"],
                                         repository_id=entry["repository_id"], base=pr["base"]["sha"])


def current_checks(api, event, entry):
    branch, _, _ = prove_pr(api, event, entry)
    if entry.get("producer") == "first-definition":
        require(registered_definition(api, event, entry) == entry["registration"],
                "first-definition registration changed")
        rules = api.rules(entry["repository"], branch)
        main_only = branch == "main"
        team_configuration(rules, {"team_id": entry["registration"]["team_id"], "minimum_approvals": 1},
                           canonical_patterns=main_only)
        first_definition.required_ci(rules, strict=main_only)
        if main_only:
            first_definition.required_codeql(rules)
        return
    review = entry.get("review_policy", {"kind": "qualified-team", **entry})
    if review["kind"] == "qualified-team":
        team_configuration(api.rules(entry["repository"], branch), review)


def definition_documents(root, pr, scopes):
    head = pr["head"]["sha"]
    if pr["base"]["ref"] == "dev":
        return admit_tree(root, head, definition_scopes=scopes)

    # Include tree entries so even an extra empty Git tree is visible.
    inventory = git(root, "ls-tree", "-rtz", "--full-tree", "--format=%(objectmode) %(objecttype) %(path)", head)
    permitted = [b"100644 blob " + path.encode() for path in README_REQUIRED] + [b"040000 tree docs"]
    require(sorted(inventory.split(b"\0")) == sorted([*permitted, b""]), "main definition requires exactly four regular files")
    standalone = readme_route()
    four = standalone.four_reader()
    texts = admit_tree(root, head, native_pointer=four.NATIVE_POINTER)
    first_definition.governing_lines(texts["README.md"], policy)
    _, selected, converted = standalone.layouts(root, head, policy)
    require(converted and selected == {"main": ["."]}, "main definition requires root-only main enrollment")
    snapshot = four.snapshot(policy, lambda path: standalone.blob(root, head, path), "")
    requirements = snapshot.metadata[four.TRIO[1]]
    require(requirements.get(four.ENROLLMENT) == selected and requirements.get(standalone.SELECTION, selected) == selected,
            "Requirements must select only the root on main")
    require(not snapshot.details, "main definition must bind only the root README sections")
    return texts


def make_plan(root, event, entry, source_sha):
    if entry["profile"] != "documentation-bootstrap":
        return app_plan(root, event, entry, source_sha)
    if entry.get("producer") == "first-definition":
        definition = entry["registration"]
        pr = event["pull_request"]
        verify_seed(root, pr["base"]["sha"], pr["head"]["sha"])
        definition_documents(root, pr, definition["scopes"])
        return {**public_receipt(root, event, [entry], source_sha), "producer": "first-definition",
                "pr": event["number"], "branch": pr["base"]["ref"], "registration": definition,
                "components": [], "required_jobs": ["baseline"]}
    pointer = approved_readme_pointer(root, event, entry)
    admit_tree(root, event["pull_request"]["head"]["sha"], native_pointer=pointer)
    return {**public_receipt(root, event, [entry], source_sha), "producer": "bootstrap", "components": [], "required_jobs": ["baseline"]}


def staged_main(args, root, event, entries, source_sha):
    authenticated = args.stage in ("admit", "finalize")
    entry = event_subject(root, event, entries, allow_first_definition=authenticated)
    definition = entry.get("producer") == "first-definition"
    if definition:
        api = Api(os.environ.get("GITHUB_TOKEN"))
        entry["registration"] = registered_definition(api, event, entry)
    plan = make_plan(root, event, entry, source_sha)
    if authenticated:
        if not definition:
            api = Api(os.environ.get("GITHUB_TOKEN"))
        current_checks(api, event, entry)
    if args.stage == "admit":
        if definition:
            strings = definition_documents(root, event["pull_request"], entry["registration"]["scopes"])
            lint_documents(root, strings)
        elif entry["profile"] == "documentation-bootstrap":
            run(root, event, [entry], api)
        else:
            application_common(root, event, entry, api, plan)
        current_checks(api, event, entry)
        require(make_plan(root, event, entry, source_sha) == plan, "admission inputs changed")
        outputs = {"plan": plan, "profile": entry["profile"], "producer": plan["producer"],
                   "result_name": "Organization Profile Qualification" if plan["producer"] == "qualification" else "CI"}
        if entry["profile"] in ("rust", "mixed"):
            outputs["mise_version"] = mise_version()
        emit_outputs(outputs)
    elif args.stage == "finalize":
        aggregate(plan, decode(os.environ.get("BASELINE_NEEDS", "").encode()))
        current_checks(api, event, entry)
        require(make_plan(root, event, entry, source_sha) == plan, "final inputs changed")
        if definition:
            print(json.dumps({"producer": plan["producer"], "head": plan["head"], "base": plan["base"],
                              "source_sha": source_sha, "plan_sha256": plan_digest(plan), "result": "success"}))
            return
        print(json.dumps(public_receipt(root, event, [entry], source_sha) if entry["profile"] == "documentation-bootstrap" else
                         {"schema_version": 2, "plan_sha256": plan_digest(plan), "consumer": plan["consumer"], "head": plan["head"], "base": plan["base"], "source_sha": source_sha, "producer": plan["producer"], "checking_fingerprints": plan["checking_fingerprints"],
                          "required_results": {job: "success" for job in plan["required_jobs"]}, "result": "success"}))
    else:
        expected = decode(os.environ.get("BASELINE_PLAN", "").encode())
        require(plan == expected, "job plan differs from rederived trusted source")
        require(entry["profile"] != "documentation-bootstrap", "product job cannot run bootstrap")
        if args.stage == "install":
            if entry["profile"] == "astro":
                checked(["npm", "install", "--global", "npm@" + plan["runtime"]["tools"]["npm"]], root, clean_env(), timeout=1200)
            else:
                checked(["mise", "install", "--locked"], root, clean_env(), timeout=1200)
        if args.stage in ("static", "tests"):
            emit_outputs({"receipt": execute_products(root, plan, args.stage)})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--consumer-root", required=True, type=Path)
    parser.add_argument("--stage", choices=("admit", "preflight", "install", "static", "tests", "finalize"))
    args = parser.parse_args()
    require(os.environ.get("GITHUB_EVENT_NAME") == "pull_request", "read-only pull_request context required")
    source_sha = os.environ.get("BASELINE_SOURCE_SHA", "")
    require(SHA.fullmatch(source_sha) and git(SOURCE, "rev-parse", "HEAD").decode().strip() == source_sha, "trusted checkout differs from defining workflow SHA")
    require(not git(SOURCE, "status", "--porcelain", "--untracked-files=all"), "trusted checking source is modified")
    entries = catalog(decode((SOURCE / "actions/ci-org-baseline/enrollment.json").read_bytes()))
    event_path = Path(os.environ["GITHUB_EVENT_PATH"])
    require(event_path.stat().st_size <= 2 * 1024 * 1024, "event evidence exceeds limit")
    event = decode(event_path.read_bytes())
    require(isinstance(event, dict), "invalid event evidence")
    root = args.consumer_root.absolute()
    if args.stage:
        staged_main(args, root, event, entries, source_sha)
        return
    public_output = json.dumps(public_receipt(root, event, entries, source_sha))
    api = Api(os.environ.get("GITHUB_TOKEN"))
    run(root, event, entries, api)
    # Discard the credential-bearing operation's return value. The logged receipt
    # was frozen before authentication, and is emitted only after validation.
    print(public_output)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as error:
        print(f"WHAT: Organization baseline refused: {error}\nWHY: Required profile, identity and complete-input obligations must hold; no lighter fallback is permitted.\nHOW: Repair the input/evidence or request an explicit reviewed application-profile transition; do not bypass this check.", file=sys.stderr)
        raise SystemExit(1)
