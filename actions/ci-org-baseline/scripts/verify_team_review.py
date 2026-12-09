"""Check the designated organization review rule using target-repository metadata only."""

import json
import os
from pathlib import Path
import re
import sys

# Isolated Python excludes the script directory. Load only the defining checkout's helpers.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import baseline

ORGANIZATION = "ForgingAlpha"
HUMAN_REVIEW_RULE = 25795345
DEV_REVIEW = "dev-human-review"
RENOVATE_APP_ID = 2740
DEPENDABOT_APP_ID = 29110
# Leo records any dev-human-review non-App bypasses inherited from 25795345 at cutover.
# If visible to the verifier, add the recorded (actor_type, actor_id, bypass_mode) tuples here in a follow-up commit.
INHERITED_BYPASS_ACTORS = ()
BRANCHES = {"dev", "staging", "main"}


def commit(value):
    baseline.require(isinstance(value, str) and baseline.SHA.fullmatch(value) and value != "0" * 40,
                     "missing or invalid commit identity")
    return value


def repository(value):
    baseline.require(isinstance(value, dict) and baseline.positive(value.get("id"))
                     and isinstance(value.get("full_name"), str)
                     and re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]{1,100}", value["full_name"])
                     and value["full_name"].split("/")[1] not in (".", ".."), "invalid repository metadata")
    return value["full_name"], value["id"]


def revision(side):
    baseline.require(isinstance(side, dict) and isinstance(side.get("ref"), str) and side["ref"],
                     "missing pull request ref")
    return repository(side.get("repo")), side["ref"], commit(side.get("sha"))


def pr_subject(api, event, target):
    number, pr = event.get("number"), event.get("pull_request")
    baseline.require(baseline.positive(number) and isinstance(pr, dict)
                     and os.environ["GITHUB_REF"] == f"refs/pull/{number}/merge", "invalid pull request event")
    base_repo, branch, event_base = revision(pr.get("base"))
    head_repo, head_ref, head = revision(pr.get("head"))
    baseline.require(base_repo == target and branch in BRANCHES and branch == os.environ["GITHUB_BASE_REF"]
                     and head_ref == os.environ["GITHUB_HEAD_REF"], "event base or head differs from runner")
    live = api.get(f"/repos/{target[0]}/pulls/{number}")
    for record in (pr, live):
        baseline.require(isinstance(record, dict) and record.get("state") == "open"
                         and baseline.positive(record.get("number")) and record["number"] == number,
                         "current open pull request evidence unavailable")
    live_base = live.get("base")
    baseline.require(isinstance(live_base, dict) and repository(live_base.get("repo")) == target
                     and live_base.get("ref") == branch
                     and revision(live.get("head")) == (head_repo, head_ref, head), "pull request subject moved")
    # The merge parents identify the run inputs. Both PR base snapshots can predate the protected tip.
    merge = commit(os.environ["GITHUB_SHA"])
    baseline.require(live.get("merge_commit_sha") == merge, "current pull request merge differs from runner")
    obj = api.get(f"/repos/{target[0]}/git/commits/{merge}")
    parents = obj.get("parents")
    baseline.require(obj.get("sha") == merge and isinstance(parents, list) and len(parents) == 2
                     and parents[1].get("sha") == head, "expected a two-parent run merge with the submitted head")
    base = commit(parents[0].get("sha"))
    return branch, base, {"number": number, "event_base": event_base, "base": base, "head": head,
                          "head_repository": head_repo[0], "head_repository_id": head_repo[1], "merge": merge}


def push_subject(event):
    ref, after, before = event.get("ref"), commit(event.get("after")), event.get("before")
    baseline.require(isinstance(ref, str) and ref == os.environ["GITHUB_REF"] and ref.startswith("refs/heads/")
                     and ref.removeprefix("refs/heads/") in BRANCHES and after == os.environ["GITHUB_SHA"]
                     and event.get("deleted") is False and isinstance(before, str) and baseline.SHA.fullmatch(before),
                     "invalid or deleted protected-branch push")
    return ref.removeprefix("refs/heads/"), after, {"before": before, "after": after}


def names_designated_team(rule, team_id):
    parameters = rule.get("parameters")
    baseline.require(isinstance(parameters, dict), "effective pull request rule parameters are missing")
    reviewers = parameters.get("required_reviewers")
    count = parameters.get("required_approving_review_count")
    baseline.require(isinstance(reviewers, list) and type(count) is int and count >= 0, "malformed PR review evidence")
    teams = set()
    for row in reviewers:
        reviewer = row.get("reviewer") if isinstance(row, dict) else None
        baseline.require(isinstance(reviewer, dict) and baseline.positive(reviewer.get("id"))
                         and isinstance(reviewer.get("type"), str) and reviewer["type"], "malformed required reviewer")
        minimum = row.get("minimum_approvals")
        baseline.require(type(minimum) is int and 0 <= minimum <= 10, "invalid minimum_approvals for required reviewer")
        if reviewer["type"] == "Team" and minimum > 0:
            teams.add(reviewer["id"])
    return team_id in teams


def is_dev_review(rule, detail, team_id):
    baseline.require(isinstance(detail, dict) and baseline.positive(detail.get("id")) and detail["id"] == rule["ruleset_id"]
                     and detail.get("source_type") == "Organization" and detail.get("source") == ORGANIZATION
                     and detail.get("target") == "branch" and detail.get("enforcement") == "active"
                     and isinstance(detail.get("name"), str) and detail["name"], "invalid organization ruleset detail")
    names_team = names_designated_team(rule, team_id)
    if detail["name"] != DEV_REVIEW:
        baseline.require(not names_team, "unexpected organization ruleset requires the designated team")
        return False
    conditions = detail.get("conditions")
    baseline.require(isinstance(conditions, dict) and conditions.keys() <= {"ref_name", "repository_name"}
                     and conditions.get("ref_name") == {"include": ["refs/heads/dev"], "exclude": []},
                     "expected dev-only ref_name and optional repository_name conditions on dev-human-review")
    if "repository_name" in conditions:
        repos = conditions["repository_name"]
        baseline.require(isinstance(repos, dict) and repos.get("include") == ["~ALL"]
                         and repos.get("exclude", []) == [], "dev-human-review must include all repositories")
    # Read-only responses can omit actors. Leo verifies both App identities at cutover.
    if "bypass_actors" in detail:
        actors = detail["bypass_actors"]
        baseline.require(isinstance(actors, list), "invalid dev-human-review bypass list")
        remaining = [("Integration", RENOVATE_APP_ID, "pull_request"),
                     ("Integration", DEPENDABOT_APP_ID, "pull_request"), *INHERITED_BYPASS_ACTORS]
        for actor in actors:
            baseline.require(isinstance(actor, dict) and "actor_id" in actor
                             and (actor["actor_id"] is None or type(actor["actor_id"]) is int),
                             "invalid dev-human-review bypass actor identity")
            entry = (actor.get("actor_type"), actor["actor_id"], actor.get("bypass_mode"))
            baseline.require(entry in remaining, "unexpected or duplicate dev-human-review bypass actor or mode")
            remaining.remove(entry)
        baseline.require(not remaining, "missing required dev-human-review bypass actor")
    return True


def verify_rule(rules, branch, repository, get):
    baseline.require(all(isinstance(row, dict) and isinstance(row.get("type"), str)
                         and baseline.positive(row.get("ruleset_id")) for row in rules),
                     "effective rule identity is incomplete")
    review = baseline.ORGANIZATION_HUMAN_REVIEW
    minimum_by_rule = {}
    seen = set()
    for rule in rules:
        if rule["type"] != "pull_request":
            continue
        identity = rule["ruleset_id"]
        if branch != "dev" and identity != HUMAN_REVIEW_RULE:
            continue
        baseline.require(identity not in seen, "duplicate effective pull request rule")
        seen.add(identity)
        source_type, source = rule.get("ruleset_source_type"), rule.get("ruleset_source")
        baseline.require(isinstance(source_type, str) and source_type and isinstance(source, str) and source,
                         "effective pull request rule source is incomplete")
        org_rule = source_type == "Organization" and source == ORGANIZATION
        if identity != HUMAN_REVIEW_RULE:
            if not org_rule:
                continue
            detail = get(f"repos/{repository}/rulesets/{identity}?includes_parents=true")
            if not is_dev_review(rule, detail, review["team_id"]):
                continue
        baseline.require(org_rule, "designated rule has the wrong source")
        baseline.team_configuration([rule], review, canonical_patterns=True)
        team_rows = [row for row in rule["parameters"]["required_reviewers"]
                     if row["reviewer"].get("type") == "Team" and row["reviewer"].get("id") == review["team_id"]]
        baseline.require(len(team_rows) == 1, "ambiguous required team")
        minimum_by_rule[identity] = team_rows[0]["minimum_approvals"]
    baseline.require(minimum_by_rule and (branch != "dev" or len(minimum_by_rule.keys() - {HUMAN_REVIEW_RULE}) == 1),
                     "designated organization pull request rule is missing or ambiguous")
    return minimum_by_rule


def current_review():
    kind = os.environ.get("GITHUB_EVENT_NAME")
    baseline.require(kind in ("pull_request", "push") and os.environ["GITHUB_SERVER_URL"] == "https://github.com"
                     and os.environ["GITHUB_API_URL"] == "https://api.github.com", "unsupported event or GitHub host")
    event = baseline.decode(baseline.read_regular(Path(os.environ["GITHUB_EVENT_PATH"]), 2 * 1024 * 1024)[0])
    target = repository(event.get("repository"))
    name, identity = target
    baseline.require(name.startswith(ORGANIZATION + "/") and os.environ["GITHUB_REPOSITORY"] == name
                     and os.environ["GITHUB_REPOSITORY_ID"] == str(identity), "event repository differs from runner")

    api = baseline.Api(os.environ.get("GITHUB_TOKEN"))
    baseline.require(repository(api.get(f"/repos/{name}")) == target, "live repository identity changed")
    branch, tip, receipt = pr_subject(api, event, target) if kind == "pull_request" else push_subject(event)
    live = api.get(f"/repos/{name}/branches/{branch}")
    baseline.require(live.get("name") == branch and live.get("protected") is True
                     and live.get("commit", {}).get("sha") == tip, "protected branch identity or tip changed")
    rules = api.rules(name, branch)
    identities = sorted(verify_rule(rules, branch, name, lambda path: api.get("/" + path)))
    receipt_ids = {"ruleset_ids": identities}
    if len(identities) == 1:
        receipt_ids["ruleset_id"] = identities[0]
    return ({"repository": name, "repository_id": identity, "branch": branch, kind: receipt,
             **receipt_ids, **baseline.ORGANIZATION_HUMAN_REVIEW}, rules)


def main():
    source_sha = os.environ["DEFINING_SHA"]
    baseline.source_identity(source_sha)
    receipt, _ = current_review()
    print(json.dumps({"source_sha": source_sha, **receipt}))


def diagnostic(reason):
    return (f"WHAT: Team review verification refused: {reason}.\n"
            "WHY: The shared source, current revision and complete active review rule must be verifiable together.\n"
            "HOW: Use the protected-main verifier on the current PR or branch push. Ask the protection operator "
            "to confirm the job's existing read access and the effective team rule before retrying.")


if __name__ == "__main__":
    try:
        main()
    except baseline.Refused as error:
        sys.exit(diagnostic(error))
    except (KeyError, ValueError, TypeError, AttributeError, OSError):
        sys.exit(diagnostic("required evidence unavailable or malformed"))
