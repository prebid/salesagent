#!/usr/bin/env bash
# Run from the trusted main checkout in BOTH jobs, including after environment approval.
set -euo pipefail

[[ $PR_NUMBER =~ ^[1-9][0-9]{0,9}$ && $REVIEWED_SHA =~ ^[0-9a-f]{40}$ ]] || {
    echo "Expected a PR number and the full reviewed head SHA." >&2
    exit 1
}
case "$SUITE" in
    seller|inventory-profile) ;;
    *) exit 1 ;;
esac
role=$(gh api "repos/$GITHUB_REPOSITORY/collaborators/$GITHUB_ACTOR/permission" --jq .role_name)
[[ $role == maintain || $role == admin ]] || {
    echo "Only maintainers and admins can dispatch this check." >&2
    exit 1
}
gh api "repos/$GITHUB_REPOSITORY/pulls/$PR_NUMBER" |
    jq -e --arg sha "$REVIEWED_SHA" '.state == "open" and .head.sha == $sha' >/dev/null || {
        echo "PR closed or head changed. Review the new head before dispatching again." >&2
        exit 1
    }
printf 'PR #%s at %s, suite %s\n' "$PR_NUMBER" "$REVIEWED_SHA" "$SUITE" >> "$GITHUB_STEP_SUMMARY"
