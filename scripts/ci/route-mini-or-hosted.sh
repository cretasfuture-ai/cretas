#!/usr/bin/env bash
# Runs in hosted changes from the protected base. Unverified inputs route to GitHub.
set -uo pipefail

GATE_DIR="$(dirname "${BASH_SOURCE[0]}")/canada-mini-gate"
REFILL_SH="$GATE_DIR/refill.sh"
WINDOW="${MINI_WINDOW:-}"
[ -n "$WINDOW" ] || WINDOW=$(bash "$REFILL_SH" --window 2>/dev/null) || WINDOW=""
[ "$WINDOW" = full ] || WINDOW=day
if [ -n "${MINI_QUEUE_THRESHOLD:-}" ]; then THRESHOLD="$MINI_QUEUE_THRESHOLD"
elif [ "$WINDOW" = full ]; then THRESHOLD="${MINI_QUEUE_THRESHOLD_FULL:-3}"
else THRESHOLD="${MINI_QUEUE_THRESHOLD_DAY:-2}"; fi
LABEL=cretas-mini
COUNT_LABELS="${MINI_COUNT_LABELS:-cretas-mini cretas-mini-pg cretas-mini-fast}"
MINI_WORKFLOWS="${MINI_WORKFLOWS:-java-gate-pr.yml rn-gate.yml web-admin-gate.yml}"
GH="${GH:-gh}"
REPO="${GITHUB_REPOSITORY:-}"
RUN_ID="${GITHUB_RUN_ID:-}"
GROUP_VERIFIED=false
BUSY_ROUTE="${MINI_BUSY_ROUTE:-1}"
BUSY_MAX_QUEUED="${MINI_BUSY_MAX_QUEUED:-3}"

emit() {
  local route="$1" queued="$2" reason="$3" runner=ubuntu-latest
  [ "$route" != mini ] || runner="$LABEL"
  echo "ROUTE=$route queued=$queued threshold=$THRESHOLD reason=$reason label=$LABEL window=$WINDOW"
  case "$reason" in api-error|bad-threshold|mini-offline|group-unverified)
    echo "::warning::mini route unavailable ($reason); using GitHub-hosted runner" ;; esac
  if [ -n "${GITHUB_OUTPUT:-}" ]; then
    printf 'runner=%s\nmini_window=%s\nroute_policy=v3\nmini_group_verified=%s\n' \
      "$runner" "$WINDOW" "$GROUP_VERIFIED" >> "$GITHUB_OUTPUT"
  fi
  exit 0
}

# Match each commit after the fetched main to a GitHub merge-queue entry.
# Squash-mode queue commits have one parent. The queue supplies their provenance.
verify_merge_group() {
  local base="${GROUP_BASE_SHA:-}" head="${GROUP_HEAD_SHA:-}" ref="${GROUP_BASE_REF:-}"
  local main="${TRUSTED_MAIN_SHA:-}" chain commits= expected commit parent rest response base_seen=false
  [[ "$main" =~ ^[a-f0-9]{40}$ && "$base" =~ ^[a-f0-9]{40}$ && "$head" =~ ^[a-f0-9]{40}$ && "$ref" == refs/heads/main ]] || return 1
  chain=$(git rev-list --first-parent --parents "$main..$head") || return 1
  [ -n "$chain" ] || return 1
  expected="$head"
  while read -r commit parent rest; do
    [ "$commit" = "$expected" ] && [ -n "$parent" ] || return 1
    [ "$parent" != "$base" ] || base_seen=true
    commits="$commit $commits"
    expected="$parent"
  done <<< "$chain"
  [ "$expected" = "$main" ] && [ "$base_seen" = true ] || return 1
  local query='query($owner:String!,$name:String!,$branch:String!) {
    repository(owner:$owner,name:$name) { mergeQueue(branch:$branch) { entries(first:100) {
      nodes { position headCommit { oid } pullRequest { number headRepository { nameWithOwner }
        labels(first:100) { nodes { name } pageInfo { hasNextPage } } } }
    } } }
  }'
  response=$("$GH" api graphql -f query="$query" -f owner="${REPO%%/*}" -f name="${REPO#*/}" -f branch="${ref#refs/heads/}") || return 1
  jq -er --arg commits "$commits" --arg repo "$REPO" '
    ($commits | split(" ") | map(select(length > 0))) as $sha
    | if ((.errors // []) | length) != 0 then error("merge queue query failed") else . end
    | .data.repository.mergeQueue.entries.nodes
    | if type == "array" then sort_by(.position)[:($sha | length)] else error("no queue entries") end
    | if map(.headCommit.oid) != $sha or map(.position) != [range(1; ($sha | length) + 1)]
      then error("incomplete or changed merge group") else . end
    | if any(.[]; (.pullRequest.number | type) != "number" or .pullRequest.headRepository.nameWithOwner != $repo
            or (.pullRequest.labels.nodes | type) != "array" or .pullRequest.labels.pageInfo.hasNextPage != false)
      then error("fork or unverified PR") else . end
    | if (map(.pullRequest.number) | unique | length) != ($sha | length)
      then error("duplicate merge queue PR") else . end
    | if any(.[]; any(.pullRequest.labels.nodes[]; .name == "ci-hosted")) then "ci-hosted"
      else map(.pullRequest.number | tostring) | join(",") end
  ' <<< "$response"
}

check_merge_group() {
  local group
  group=$(verify_merge_group 2>/dev/null) || emit hosted na group-unverified
  [ "$group" != ci-hosted ] || emit hosted na ci-hosted-label
  echo "READING: verified_merge_group_prs=$group head=${GROUP_HEAD_SHA:-} trusted_main=$TRUSTED_MAIN_SHA"
  GROUP_VERIFIED=true
}

case "${EVENT_NAME:-}" in
  pull_request) [ -n "$REPO" ] && [ "${HEAD_REPO:-}" = "$REPO" ] || emit hosted na fork ;;
  merge_group) ;;
  *) emit hosted na unsupported-event ;;
esac
[ "${GITHUB_RUN_ATTEMPT:-1}" = 1 ] || emit hosted na retry-hosted
# Explicit 0 is a hosted-only merge queue probe using the real workflow token.
if [ "${MINI_POOL_V2_ENABLED:-}" = 0 ] && [ "$EVENT_NAME" = merge_group ]; then
  check_merge_group
fi
[ "${MINI_POOL_V2_ENABLED:-}" = 1 ] || emit hosted na rollout-disabled
if jq -e 'index("ci-hosted") != null' <<< "${PR_LABELS:-[]}" >/dev/null 2>&1; then
  emit hosted na ci-hosted-label
fi
case "$THRESHOLD" in ''|*[!0-9]*) emit hosted na bad-threshold ;; esac

# Old heartbeats and run-start snapshots cannot prove capacity at dispatch.
# The optional fields carry the refill queue sample and per-workflow run-number floors.
read_capacity() {
  local stamp="${MINI_POOL_CAPACITY:-}" now="${ROUTE_NOW:-$(date +%s)}" age
  local number='(0|[1-9][0-9]{0,8})'
  [[ "$stamp" =~ ^([1-9][0-9]{0,10}):([0-4]):([0-4])(:$number:$number,$number,$number)?$ ]] || return 1
  age=$((now - BASH_REMATCH[1]))
  SLOTS=${BASH_REMATCH[2]}
  IDLE=${BASH_REMATCH[3]}
  POOL_QUEUED=${BASH_REMATCH[5]}
  POOL_FLOORS="${BASH_REMATCH[6]},${BASH_REMATCH[7]},${BASH_REMATCH[8]}"
  if [ "$BUSY_ROUTE" != 1 ] || ! [[ "$BUSY_MAX_QUEUED" =~ ^[0-3]$ ]]; then
    POOL_QUEUED=
  fi
  echo "READING: capacity_age=$age slots=$SLOTS idle=$IDLE"
  [ "$age" -ge 0 ] && [ "$age" -le 180 ] && [ "$IDLE" -le "$SLOTS" ] # HEARTBEAT-AGE-CHECK
}

heartbeat_admits() {
  local queued="$1" run_number="${GITHUB_RUN_NUMBER:-}" floor offset
  local workflow="${GITHUB_WORKFLOW_REF:-}" java rn web
  [ -n "$POOL_QUEUED" ] || return 1
  [[ "$run_number" =~ ^[1-9][0-9]{0,8}$ ]] || return 1
  IFS=, read -r java rn web <<< "$POOL_FLOORS"
  case "${workflow%%@*}" in
    "$REPO/.github/workflows/java-gate-pr.yml") floor="$java" ;;
    "$REPO/.github/workflows/rn-gate.yml") floor="$rn" ;;
    "$REPO/.github/workflows/web-admin-gate.yml") floor="$web" ;;
    *) return 1 ;;
  esac
  offset=$((run_number - floor))
  [ "$queued" -le "$BUSY_MAX_QUEUED" ] && [ "$queued" -lt "$IDLE" ] || return 1
  if [ "$GROUP_VERIFIED" = true ]; then
    [ "$offset" -ge 1 ] && [ "$offset" -le 2 ]
  else
    # Reserve the second run number and the last reported idle slot for merge groups.
    [ "$offset" -eq 1 ] && [ "$((IDLE - queued))" -ge 2 ]
  fi
}
read_capacity || emit hosted na mini-offline
[ "$IDLE" -gt 0 ] || emit hosted na mini-full

if [ "${EVENT_NAME:-}" = merge_group ]; then
  check_merge_group
fi

if ! source "$GATE_DIR/queue-snapshot.sh"; then emit hosted na api-error; fi
if SNAPSHOT=$(mini_queue_snapshot "$REPO" "$RUN_ID" "$MINI_WORKFLOWS" "$COUNT_LABELS" 2>/dev/null); then
  :
else
  snapshot_rc=$?
  if [ "$snapshot_rc" -eq 2 ] && [ -n "$POOL_QUEUED" ]; then
    read_capacity || emit hosted na mini-offline
    if heartbeat_admits "$POOL_QUEUED"; then
      emit mini "$POOL_QUEUED" heartbeat-headroom
    fi
    emit hosted "$POOL_QUEUED" heartbeat-no-admission
  fi
  emit hosted na api-error
fi
read -r QUEUED BUSY <<< "$SNAPSHOT"
echo "READING: queued=$QUEUED busy=$BUSY"
# The GitHub read can take time. Recheck the heartbeat immediately before dispatch.
read_capacity || emit hosted "$QUEUED" mini-offline
[ "$BUSY" -lt "$SLOTS" ] || emit hosted "$QUEUED" mini-full # BUSY-SLOT-CHECK
if [ -n "$POOL_QUEUED" ]; then
  heartbeat_admits "$QUEUED" || emit hosted "$QUEUED" heartbeat-no-admission
  if [ "$GROUP_VERIFIED" = true ]; then
    emit mini "$QUEUED" merge-group-headroom
  fi
fi
if [ "$QUEUED" -lt "$THRESHOLD" ]; then
  emit mini "$QUEUED" below-threshold
else
  emit hosted "$QUEUED" mini-full
fi
