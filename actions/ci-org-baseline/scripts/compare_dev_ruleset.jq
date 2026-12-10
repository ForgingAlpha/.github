# jq -es -f compare_dev_ruleset.jq ORIGINAL.json TWIN.json
# Compare policy fields from full organization exports, ignoring server-assigned metadata.
def actors:
  .bypass_actors | if type != "array" then error("expected the full bypass_actors array") end
  | map(
    if has("actor_id") then [.actor_type, .actor_id, .bypass_mode]
    else error("bypass actor is missing actor_id") end
  ) | sort;

def org_branch:
  .target == "branch" and .enforcement == "active"
  and ((has("source") | not) or .source == "ForgingAlpha")
  and ((has("source_type") | not) or .source_type == "Organization");

def targets($refs):
  .conditions
  | if .repository_name.protected == false then del(.repository_name.protected) else . end
  | .ref_name.include |= sort
  | . == {repository_name: {include: ["~ALL"], exclude: []}, ref_name: {include: $refs, exclude: []}};

if length != 2 then error("supply the original export and its twin") end
| .[0] as $original | .[1] as $twin
| ({"main-dev-human-review": [25795345, "dev-human-review", "pull_request", "pull_request"],
    "main-dev-update-authority": [25795380, "dev-update-authority", "exempt", "update"]}
   | .[$original.name] // error("unknown original ruleset")) as [$id, $name, $admin_mode, $rule_type]
| [["OrganizationAdmin", null, $admin_mode]] as $admin
| ($admin + [["Integration", 2740, "pull_request"], ["Integration", 29110, "pull_request"]] | sort) as $expected
| (($original | has("id") | not) or $original.id == $id)
  and ($original | org_branch)
  and ($original | targets(["refs/heads/dev", "refs/heads/main", "refs/heads/staging"]))
  and (($original | actors) == $admin)
  and ($original.rules | type == "array")
  and ([$original.rules[].type] == [$rule_type])
  and ($twin.name == $name and ($twin | org_branch))
  and ($twin | targets(["refs/heads/dev"]))
  and ($twin.rules == $original.rules)
  and (($twin | actors) == $expected)
