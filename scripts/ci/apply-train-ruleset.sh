#!/usr/bin/env bash
# Default to inspection. The organizer owns the explicit post-merge apply.
set -euo pipefail
mode=${1:---dry-run}
if [[ $# -gt 1 || ( "$mode" != --dry-run && "$mode" != --apply ) ]]; then
  echo "Usage: $0 [--dry-run|--apply]" >&2
  exit 2
fi

repo=cretasfuture-ai/cretas
snapshot=${TRAIN_RULESET_SNAPSHOT:-D:/Temp/ruleset-before-train-1127.json}
ruleset=$(gh api --paginate --slurp "repos/$repo/rulesets?per_page=100" |
  jq -er '[.[][] | select(.name == "protect-main")] | if length == 1 then .[0].id else error("protect-main is not unique") end')
endpoint="repos/$repo/rulesets/$ruleset"
temp=$(mktemp -d)
trap 'rm -f "$temp"/original "$temp"/before "$temp"/after; rmdir "$temp"' EXIT
gh api "$endpoint" >"$temp/original"
jq -e '
  .name == "protect-main" and .target == "branch" and .enforcement == "active" and
  .conditions.ref_name.include == ["~DEFAULT_BRANCH"] and
  any(.bypass_actors[]; .actor_type == "RepositoryRole" and .actor_id == 5 and .bypass_mode == "always") and
  any(.rules[]; .type == "non_fast_forward") and any(.rules[]; .type == "deletion") and
  ([.rules[] | select(.type == "required_status_checks")] | length == 1)
' "$temp/original" >/dev/null
jq -S '{name,target,enforcement,bypass_actors,conditions,rules}' "$temp/original" >"$temp/before"
jq -S '
  (.rules[] | select(.type == "required_status_checks") | .parameters) |= (
    .strict_required_status_checks_policy = true |
    (.required_status_checks | map(.integration_id) | unique) as $sources |
    if $sources != [15368] then error("required checks are not all sourced by GitHub Actions") else
      .required_status_checks = [
        {"context":"pr-fast","integration_id":15368},
        {"context":"release-train","integration_id":15368}
      ]
    end
  )
' "$temp/before" >"$temp/after"

diff_rc=0
diff -u --label protect-main/current --label protect-main/train "$temp/before" "$temp/after" || diff_rc=$?
[[ "$diff_rc" -le 1 ]]
if [[ "$diff_rc" == 0 ]]; then
  echo "protect-main already has the train settings"
  exit 0
fi
mkdir -p "$(dirname "$snapshot")"
if [[ -e "$snapshot" ]]; then
  # Keep the first rollback copy. Require unchanged protection before reusing it.
  jq -e --slurpfile before "$temp/before" '
    {name,target,enforcement,bypass_actors,conditions,rules} == $before[0]
  ' "$snapshot" >/dev/null
else
  (set -o noclobber; cat "$temp/original" >"$snapshot")
fi
echo "Snapshot: $snapshot"

if [[ "$mode" == --apply ]]; then
  # No mutation before the coordinator has verified a real train status on its SHA.
  echo "Applying protect-main for $repo"
  gh api --method PUT "$endpoint" --input "$temp/after" |
    jq -e --slurpfile after "$temp/after" '{name,target,enforcement,bypass_actors,conditions,rules} == $after[0]'
else
  echo "DRY_RUN: GitHub ruleset unchanged"
fi
