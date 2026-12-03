#!/usr/bin/env bash
set -euo pipefail

if (( $# == 1 )) && [[ "$1" == --help || "$1" == -h ]]; then
    printf 'usage: tools/ship.sh <TICKET> "<what changed>" "<card line or none>" "<proof>"\n'
    exit 0
fi
if (( $# != 4 )) || [[ -z "$1" || -z "$2" || -z "$3" || -z "$4" || "$1" == -* ]]; then
    printf 'usage: tools/ship.sh <TICKET> "<what changed>" "<card line or none>" "<proof>"\n' >&2
    exit 2
fi

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
if ! worktree="$(git rev-parse --show-toplevel 2>/dev/null)"; then
    echo 'ship: run inside a git worktree of this repo.' >&2
    exit 1
fi
if [[ "$(cd -- "$worktree" && pwd -P)" != "$root" ]]; then
    echo 'ship: run inside a git worktree of this repo.' >&2
    exit 1
fi
cd "$root"
branch="$(git symbolic-ref --quiet --short HEAD)" || {
    echo 'ship: a non-main branch is required; detached HEAD is not supported.' >&2
    exit 1
}
if [[ "$branch" == main ]]; then
    echo 'ship: refusing to ship from main; use a ticket branch.' >&2
    exit 1
fi
if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
    echo 'ship: refusing to ship with uncommitted tracked changes.' >&2
    exit 1
fi
wait_seconds="${SHIP_TIMEOUT:-3600}"
if [[ ! "$wait_seconds" =~ ^[1-9][0-9]*$ ]]; then
    echo 'ship: SHIP_TIMEOUT must be a positive integer in seconds.' >&2
    exit 1
fi

if [[ -z "${SHIP_AUTHOR_MODEL:-}" ]] && ! grep -Eq '^Author model: [^ ]+$' <<< "${SHIP_EXTRA:-}"; then
    echo 'ship: set SHIP_AUTHOR_MODEL to each author model, for example anthropic/claude-opus-5-5; the verifier picks a judge from another family.' >&2
    exit 1
fi

card_files="$(git diff --name-only origin/main...HEAD)"
CARD_TEXT="$3" CARD_FILES="$card_files" python3 -c 'import os, sys; sys.path.insert(0, "tools"); from update_cards import validate; validate("Card: " + os.environ["CARD_TEXT"], os.environ["CARD_FILES"].splitlines())'

slug="$(git remote get-url origin | sed -E 's|^[a-z+]+://[^/]+/||; s|^[^/]+:||; s|\.git$||')"
repo="${slug#*/}"
if [[ "$slug" != */* || -z "$repo" || "$repo" == */* ]]; then
    echo 'ship: origin must be a GitHub repository written as <owner>/<repo>.' >&2
    exit 1
fi

wait_checks="${SHIP_WAIT_CHECKS:-$HOME/.local/share/vstack/tools/gh-wrapper/wait-checks}"

check_runs() {
    gh api -X GET "repos/$slug/commits/$1/check-runs?per_page=100" \
        --jq '[(.check_runs | length), (.check_runs | map(select(.status != "completed")) | length), (.check_runs | map(select(.conclusion == "failure" or .conclusion == "cancelled" or .conclusion == "timed_out") | .name) | join(", "))] | @tsv'
}

sha="$(git rev-parse HEAD)"
git push -u origin HEAD
body="$(git log --reverse --format='- %s' origin/main..HEAD)"
body+=$'\n\nCard: '"$3"$'\n\nProof: '"$4"
if [[ -n "${SHIP_EXTRA:-}" ]]; then
    body+=$'\n\n'"$SHIP_EXTRA"
fi
authors="${SHIP_AUTHOR_MODEL:-}"
for author in ${authors//,/ }; do
    body+=$'\n\nAuthor model: '"$author"
done
body+=$'\n\nOpened by tools/ship.sh.'
if api="$(gh api -X POST "repos/$slug/pulls" -f title="$1: $2" -f head="$branch" -f base=main -f body="$body" --jq '.number' 2>&1)"; then
    pr="$api"
else
    pr="$(gh api -X GET "repos/$slug/commits/$sha/pulls" --jq '.[0].number // empty')"
    if [[ -z "$pr" ]]; then
        printf '%s\n' "$api" >&2
        echo "ship: could not open a pull request for $branch." >&2
        exit 1
    fi
fi
url="https://github.com/$slug/pull/$pr"
printf '%s\n' "$url"

deadline=$((SECONDS + wait_seconds))
while :; do
    report="$(check_runs "$sha")"
    registered="${report%%$'\t'*}"
    if [[ "$registered" != 0 ]]; then
        break
    fi
    remaining=$((deadline - SECONDS))
    if (( remaining <= 0 )); then
        echo "ship: timed out after ${wait_seconds}s waiting for checks to appear: $url" >&2
        exit 1
    fi
    sleep "$(( remaining < 60 ? remaining : 60 ))"
done

if [[ -x "$wait_checks" ]]; then
    while :; do
        status=0
        "$wait_checks" "$slug" "$pr" || status=$?
        if (( status == 0 )); then
            break
        fi
        if (( status == 1 )); then
            echo "ship: a required check failed: $url" >&2
            exit 1
        fi
        if (( SECONDS >= deadline )); then
            echo "ship: timed out after ${wait_seconds}s waiting for checks: $url" >&2
            exit 1
        fi
    done
else
    while :; do
        report="$(check_runs "$sha")"
        rest="${report#*$'\t'}"
        pending="${rest%%$'\t'*}"
        failed="${rest#*$'\t'}"
        if [[ -n "$failed" ]]; then
            echo "ship: required check failed ($failed): $url" >&2
            exit 1
        fi
        if [[ "$pending" == 0 ]]; then
            break
        fi
        remaining=$((deadline - SECONDS))
        if (( remaining <= 0 )); then
            echo "ship: timed out after ${wait_seconds}s waiting for checks: $url" >&2
            exit 1
        fi
        sleep "$(( remaining < 60 ? remaining : 60 ))"
    done
fi

while :; do
    info="$(gh api -X GET "repos/$slug/pulls/$pr" --jq '[.state, (.merged | tostring), (.merge_commit_sha // "")] | @tsv')"
    state="${info%%$'\t'*}"
    tail="${info#*$'\t'}"
    merged="${tail%%$'\t'*}"
    merge="${tail#*$'\t'}"
    case "$state" in
        open) ;;
        closed)
            if [[ "$merged" == true ]]; then
                printf 'Merged: %s\n' "$merge"
                break
            fi
            echo "ship: PR was closed without merging: $url" >&2
            exit 1
            ;;
        *)
            echo "ship: unexpected PR state: $state" >&2
            exit 1
            ;;
    esac
    remaining=$((deadline - SECONDS))
    if (( remaining <= 0 )); then
        echo "ship: timed out after ${wait_seconds}s waiting for automerge: $url" >&2
        exit 1
    fi
    sleep "$((remaining < 60 ? remaining : 60))"
done

git fetch --no-tags origin main
files="$(git diff --name-only "${merge}^" "$merge")"
if ! grep -E '^(src/|assets/|vendor/|build\.zig)' <<< "$files" >/dev/null; then
    echo 'No release is cut for this change (no app files changed).'
    exit 0
fi

deadline=$((SECONDS + wait_seconds))
while :; do
    git fetch --tags origin
    tags="$(git tag --list 'v*' --contains "$merge" --sort=-version:refname)"
    if [[ -n "$tags" ]]; then
        printf 'Release tag: %s\n' "${tags%%$'\n'*}"
        exit 0
    fi
    remaining=$((deadline - SECONDS))
    if (( remaining <= 0 )); then
        echo "ship: timed out after ${wait_seconds}s waiting for a release tag containing $merge" >&2
        exit 1
    fi
    sleep "$((remaining < 60 ? remaining : 60))"
done
