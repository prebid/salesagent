#!/usr/bin/env python3
"""Drop closed GitHub issues from the curated storyboard issue map.

``docs/test-obligations/storyboard-issue-map.yaml`` records which OPEN issues track
each storyboard's gap. Issues close without anyone editing the map, so it drifts:
the roadmap built from it goes on linking issues that are already closed (#2874).

This script looks up every issue the map names and rewrites the file with the
closed ones removed. A storyboard whose issues are all closed keeps its row with
``issues: []``, so the roadmap reports it as untracked rather than dropping it.

The rewrite is line-based, so comments, notes and ordering survive. Every
``issues:`` value must be a one-line flow list (``issues: [1512, 1442]``); the
result is re-parsed and compared with the expected data, and a mismatch fails
before anything is written. Nothing is written unless every lookup succeeded.

GitHub is reached through the ``gh`` CLI (``gh api``), authenticated by
``GH_TOKEN``, the way the workflows here already call the API. Lookups are cached
for the run and retried on transient failure. PR CI never runs this: it needs the
network. The coverage-scoreboard workflow runs it on its own checkout before the
generators, and never commits the result.

The weekly storyboard-issue-map-cleanup workflow runs it on the committed file with
``--report``, which also writes a Markdown list of what closed each dropped issue,
and opens or updates one pull request with the result.
"""

from __future__ import annotations

import argparse
import copy
import json
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.audit import ledger  # noqa: E402

#: The issues the map names live upstream, whichever repository runs this.
UPSTREAM = "prebid/salesagent"

#: One ``issues: [..]`` line. The value must be a one-line flow list of integers.
_ISSUES_LINE = re.compile(r"^(?P<head>[ ]+issues:[ ]*)\[(?P<items>[^\]#]*)\](?P<tail>[ ]*(?:#.*)?)$")

OPEN = "open"
CLOSED = "closed"
#: No such issue (HTTP 404 or 410). Not open, so it is dropped like a closed one.
MISSING = "missing"
#: A pull request, which the issues endpoint also answers for. Whatever its own state,
#: it is not an open issue, so it is dropped like a closed one.
PULL_REQUEST = "pull request"


class LookupFailed(Exception):
    """A GitHub lookup that kept failing after every retry."""


class TransientLookupError(Exception):
    """A lookup failure worth retrying: a network error, 5xx, or rate limit."""


class MapFormatError(Exception):
    """The map has an ``issues`` value this script cannot rewrite in place."""


#: ``gh api`` arguments -> parsed JSON, or None when the resource does not exist.
#: Raises TransientLookupError for a failure worth retrying.
Fetch = Callable[[list[str]], Any]

#: How an issue was closed: the closing pull request or commit when GitHub recorded
#: one, otherwise who closed it, plus any pull requests that declared they close it.
_CLOSING_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    issue(number: $number) {
      timelineItems(itemTypes: [CLOSED_EVENT], last: 1) {
        nodes {
          ... on ClosedEvent {
            createdAt
            stateReason
            actor { login }
            closer {
              __typename
              ... on PullRequest { number }
              ... on Commit { abbreviatedOid url }
            }
          }
        }
      }
      closedByPullRequestsReferences(first: 10, includeClosedPrs: true) {
        nodes { number merged }
      }
    }
  }
}
"""


@dataclass(frozen=True)
class Dropped:
    """One issue number removed from one storyboard's row."""

    storyboard: str
    number: int
    state: str


#: Seconds one ``gh api`` call may take before it counts as a transient failure.
GH_TIMEOUT = 60


def gh_fetch(args: list[str]) -> Any:
    """Run ``gh api <args>`` and parse its JSON output."""
    try:
        result = subprocess.run(["gh", "api", *args], capture_output=True, text=True, check=False, timeout=GH_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        raise TransientLookupError(f"gh api {args[0]}: no answer in {GH_TIMEOUT}s") from exc
    if result.returncode == 0:
        return json.loads(result.stdout)
    if "HTTP 404" in result.stderr or "HTTP 410" in result.stderr:
        return None
    raise TransientLookupError(f"gh api {args[0]}: {result.stderr.strip() or f'exit {result.returncode}'}")


class IssueStates:
    """Issue state lookups for one repository, cached for the run and retried."""

    def __init__(
        self,
        repo: str,
        fetch: Fetch = gh_fetch,
        attempts: int = 3,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._repo = repo
        self._fetch = fetch
        self._attempts = attempts
        self._sleep = sleep
        self._cache: dict[int, str] = {}

    def state(self, number: int) -> str:
        """``open``, ``closed``, ``missing`` or ``pull request``. Raises LookupFailed when retries run out."""
        if number not in self._cache:
            issue = self._get([f"repos/{self._repo}/issues/{number}"])
            if issue is None:
                self._cache[number] = MISSING
            elif "pull_request" in issue:
                self._cache[number] = PULL_REQUEST
            else:
                self._cache[number] = str(issue["state"])
        return self._cache[number]

    def closing(self, number: int) -> str:
        """One Markdown line saying what closed ``number``, for the cleanup PR's reviewer."""
        if self.state(number) == MISSING:
            return f"no issue #{number} exists in {self._repo}; check the number for a typo"
        if self.state(number) == PULL_REQUEST:
            return "a pull request, not an issue; map the issue that tracks the gap instead"
        owner, name = self._repo.split("/")
        found = self._get(
            ["graphql", "-f", f"query={_CLOSING_QUERY}", "-f", f"owner={owner}", "-f", f"name={name}"]
            + ["-F", f"number={number}"]
        )
        issue = found["data"]["repository"]["issue"]
        events = issue["timelineItems"]["nodes"]
        linked = issue["closedByPullRequestsReferences"]["nodes"]
        return describe_closing(events[-1] if events else None, linked)

    def _get(self, args: list[str]) -> Any:
        for attempt in range(1, self._attempts + 1):
            try:
                return self._fetch(args)
            except TransientLookupError as exc:
                if attempt == self._attempts:
                    raise LookupFailed(f"{args[0]}: gave up after {attempt} attempts: {exc}") from exc
                self._sleep(2.0 * attempt)
        raise AssertionError("unreachable")


def describe_closing(event: dict[str, Any] | None, linked: list[dict[str, Any]]) -> str:
    """What closed an issue, from its last ClosedEvent and the PRs that declared they close it.

    Logins are written in backticks so the cleanup PR does not notify anyone.
    """
    if event is None:
        return "closed; GitHub recorded no close event"
    closer = event.get("closer") or {}
    if closer.get("__typename") == "PullRequest":
        how = f"closed by #{closer['number']}"
    elif closer.get("__typename") == "Commit":
        how = f"closed by commit [{closer['abbreviatedOid']}]({closer['url']})"
    else:
        actor = (event.get("actor") or {}).get("login", "a deleted user")
        how = f"closed by `{actor}`, with no closing PR or commit recorded"
    reason = (event.get("stateReason") or "").lower().replace("_", " ")
    when = (event.get("createdAt") or "")[:10]
    detail = ", ".join(part for part in (reason, when) if part)
    line = f"{how} ({detail})" if detail else how
    if linked and closer.get("__typename") != "PullRequest":
        prs = ", ".join(f"#{pr['number']}{'' if pr['merged'] else ' (not merged)'}" for pr in linked)
        line += f"; PRs that say they close it: {prs}"
    return line


def mapped_issues(text: str) -> dict[str, list[int]]:
    """storyboard -> the issue numbers its row lists, in file order."""
    rows = ledger.issue_map_rows(yaml.safe_load(text))
    return {storyboard: list((row or {}).get("issues") or []) for storyboard, row in rows.items()}


def prune(text: str, is_open: Callable[[int], bool]) -> tuple[str, list[int]]:
    """Rewrite every ``issues:`` line of ``text`` keeping only the numbers ``is_open`` accepts.

    Returns the new text and the removed numbers in file order. Raises MapFormatError
    when the rewritten file does not parse to the original data minus those numbers,
    which is what happens when an ``issues`` value is not a one-line flow list.
    """
    removed: list[int] = []

    def rewrite(line: str) -> str:
        match = _ISSUES_LINE.match(line)
        if match is None:
            return line
        numbers = [int(item) for item in match["items"].replace(" ", "").split(",") if item]
        kept = [n for n in numbers if is_open(n)]
        removed.extend(n for n in numbers if n not in kept)
        return f"{match['head']}[{', '.join(str(n) for n in kept)}]{match['tail']}"

    lines = text.splitlines(keepends=True)
    pruned = "".join(rewrite(line.rstrip("\r\n")) + line[len(line.rstrip("\r\n")) :] for line in lines)

    expected = copy.deepcopy(yaml.safe_load(text) or {})
    for row in ledger.issue_map_rows(expected).values():
        if row and row.get("issues"):
            row["issues"] = [n for n in row["issues"] if is_open(n)]
    if (yaml.safe_load(pruned) or {}) != expected:
        raise MapFormatError(
            "rewriting the issues lines did not produce the expected map; every `issues:` "
            "value must be a one-line flow list of integers, like `issues: [1512, 1442]`"
        )
    return pruned, removed


def prune_file(path: Path, states: IssueStates) -> list[Dropped]:
    """Look up every issue in ``path``, then rewrite it without the ones that are not open."""
    # Bytes, not read_text(): universal newlines would turn a CRLF checkout into LF on write.
    text = path.read_bytes().decode("utf-8")
    mapped = mapped_issues(text)
    # Every lookup happens before the file is touched, so a failure leaves it as it was.
    state = {n: states.state(n) for n in sorted({n for numbers in mapped.values() for n in numbers})}
    pruned, _ = prune(text, lambda n: state[n] == OPEN)
    dropped = [
        Dropped(storyboard, n, state[n]) for storyboard, numbers in mapped.items() for n in numbers if state[n] != OPEN
    ]
    if dropped:
        path.write_text(pruned, encoding="utf-8", newline="")
    return dropped


def describe(path: Path, dropped: Iterable[Dropped]) -> list[str]:
    """One log line per removal, plus a total."""
    dropped = list(dropped)
    lines = [f"{path}: dropped #{d.number} ({d.state}) from {d.storyboard}" for d in dropped]
    numbers = sorted({d.number for d in dropped})
    lines.append(f"{path}: {len(numbers)} issue(s) not open; {len(dropped)} mapping(s) removed")
    return lines


def report(dropped: Iterable[Dropped], states: IssueStates) -> str:
    """The cleanup PR's list: each dropped issue, what closed it, and the rows it left."""
    rows: dict[int, list[str]] = {}
    for d in dropped:
        rows.setdefault(d.number, []).append(d.storyboard)
    lines = []
    for number in sorted(rows):
        storyboards = ", ".join(f"`{s}`" for s in rows[number])
        lines.append(f"- #{number}: {states.closing(number)}. Removed from {storyboards}.")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, default=Path("."), help="repository root (default: .)")
    parser.add_argument(
        "--github-repo", default=UPSTREAM, help=f"repository the issue numbers belong to (default: {UPSTREAM})"
    )
    parser.add_argument(
        "--report",
        type=Path,
        help="also write a Markdown list of the dropped issues and what closed each one",
    )
    args = parser.parse_args(argv)

    path = args.repo / ledger.ISSUE_MAP
    states = IssueStates(args.github_repo)
    try:
        dropped = prune_file(path, states)
    except (LookupFailed, MapFormatError) as exc:
        print(f"{path}: not rewritten: {exc}", file=sys.stderr)
        return 1
    print("\n".join(describe(ledger.ISSUE_MAP, dropped)))
    if args.report:
        try:
            text = report(dropped, states)
        except LookupFailed as exc:
            print(f"report not written: {exc}", file=sys.stderr)
            return 1
        args.report.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
