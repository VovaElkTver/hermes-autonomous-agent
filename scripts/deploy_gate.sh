#!/usr/bin/env bash
# Mechanical deploy gate — lesson of the 20261128 matrix-deafness incident.
#
# The Д4/Д7 merge (5a31ab98f31) shipped to prod while the admission contract test
# was RED on the merge itself: the matrix adapter started stamping
# {'sender_is_bot': bool} on every inbound event and the closed native-admission
# contract kept refusing all Matrix text. The red was rationalized as
# "pre-existing on baseline" from a bare-pytest run (home_io_guard false debt);
# baseline was actually green. Verdict-by-eye does not survive that mistake —
# this gate mechanically compares failing test ids candidate vs baseline under
# the canonical runner (scripts/run_tests.sh), so a merge can only deploy when it
# introduces NO new failures.
#
# Usage:
#   scripts/deploy_gate.sh <candidate-ref> [baseline-ref] [-- <test paths...>]
#     baseline-ref   default: <candidate-ref>^1  (for a merge: the pre-merge HEAD,
#                    i.e. exactly the tree prod was running before this candidate)
#     test paths     default: tests/gateway (admission/transport contracts live there);
#                    pass explicit paths after '--' to narrow or broaden.
#
# Exit codes:
#   0  candidate introduces no new failures (deploy allowed)
#   1  NEW failures vs baseline (deploy refused; the list is printed)
#   2  usage/infrastructure error (also refuses the deploy — no verdict, no pass)
set -u

usage() { echo "usage: deploy_gate.sh <candidate-ref> [baseline-ref] [-- tests/...]" >&2; exit 2; }
[ $# -ge 1 ] || usage
CAND="$1"; shift
BASE=""
if [ $# -ge 1 ] && [ "${1#-}" = "$1" ]; then BASE="$1"; shift; fi
[ $# -eq 0 ] || [ "${1:-}" = "--" ] || usage
SUITE=(tests/gateway)
if [ $# -gt 0 ]; then shift; [ $# -gt 0 ] && SUITE=("$@"); fi

REPO="$(git rev-parse --show-toplevel 2>/dev/null)" || exit 2
if [ -z "$BASE" ]; then
    BASE="$(git -C "$REPO" rev-parse "$CAND^1" 2>/dev/null)" || { echo "gate: no first parent for $CAND; pass baseline explicitly" >&2; exit 2; }
fi
git -C "$REPO" rev-parse --verify "$CAND^{commit}" >/dev/null 2>&1 || exit 2
git -C "$REPO" rev-parse --verify "$BASE^{commit}" >/dev/null 2>&1 || exit 2

SCRATCH="${TMPDIR:-/tmp}/deploy-gate-$$"
mkdir -p "$SCRATCH"
cleanup() {
    git -C "$REPO" worktree remove --force "$SCRATCH/cand" 2>/dev/null
    git -C "$REPO" worktree remove --force "$SCRATCH/base" 2>/dev/null
    rm -rf "$SCRATCH"
}
trap cleanup EXIT

# Runs the canonical suite for one ref in a throwaway worktree; prints the sorted
# unique failure ids. rc!=0 with a crash/no summary line still yields a stable
# sentinel so a crashing candidate can never masquerade as "no failures".
run_ref() { # $1=ref $2=dir  -> stdout: failure ids; exit 0 ran, 2 infra
    local ref="$1" dir="$2" out rc
    git -C "$REPO" worktree add --detach "$dir" "$ref" >/dev/null 2>&1 || return 2
    # The gateway daemon fixture boots the repo hermes launcher; in a worktree
    # without a venv it starts an isolated-runtime dependency install that blows
    # the 40s ready deadline and yields false REDs (first run pays, second reuses
    # cache — an asymmetry that blamed the candidate). Provision the carry venv.
    [ -e "$dir/.venv" ] || ln -s "$REPO/.venv" "$dir/.venv"
    out="$(cd "$dir" && scripts/run_tests.sh -j 4 "${SUITE[@]}" 2>&1)"; rc=$?
    # Extraction without pipes: sed in the old pipeline got OOM-killed under the
    # suite's parallel load and the broken pipe silently truncated the failure list.
    ids=""
    while IFS= read -r line; do
        case "$line" in
            FAILED\ *) ids="$ids${line#FAILED }"$'\n' ;;
            ERROR\ *)  ids="$ids${line#ERROR }"$'\n' ;;
        esac
    done <<<"$out"
    printf '%s\n' "$ids" | sed 's/ .*//' | sort -u
    if [ "$rc" -ne 0 ] && ! printf '%s\n' "$out" | grep -qE '^(FAILED|ERROR) '; then
        echo "RUNTIME-FAIL rc=$rc (no FAILED line; see summary: $(printf '%s\n' "$out" | grep -m1 '=== Summary' || echo none))"
    fi
    return 0
}

FC="$SCRATCH/cand.fail"
FB="$SCRATCH/base.fail"
run_ref "$CAND" "$SCRATCH/cand" >"$FC"; rc=$?
[ $rc -eq 0 ] || { echo "gate: candidate run infrastructure failure (rc=$rc) — deploy refused" >&2; exit 2; }
run_ref "$BASE" "$SCRATCH/base" >"$FB"; rc=$?
[ $rc -eq 0 ] || { echo "gate: baseline run infrastructure failure (rc=$rc) — deploy refused" >&2; exit 2; }

NEW="$(comm -23 "$FC" "$FB")"
if [ -n "$NEW" ]; then
    echo "GATE RED: candidate $CAND introduces failures absent from baseline $BASE:" >&2
    printf '  %s\n' $NEW >&2
    exit 1
fi
STILL_PRE="$(comm -12 "$FC" "$FB" | wc -l | tr -d ' ')"
echo "GATE GREEN: $CAND adds no new failures vs $BASE ($STILL_PRE pre-existing failure ids carried, 0 new; suite: ${SUITE[*]})"
exit 0
