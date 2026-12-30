"""``scripts/audit/prune_closed_issues.py`` drops closed issues from the storyboard issue map.

Offline: the GitHub API is replaced by a fake ``fetch`` that answers from a dict, so PR
CI never touches the network. The map's text is the subject, so every test reads the
file back and parses it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.audit import ledger, storyboard_roadmap
from scripts.audit import prune_closed_issues as prune

REPO_ROOT = Path(__file__).resolve().parents[2]

MAP = """\
# header comment survives
storyboards:
  universal/a.yaml:
    issues: [101, 102]  # trailing comment survives
    coverage: partial
    note: >-
      #101 covers part of it.

  universal/b.yaml:
    issues: [102]
    coverage: partial

  universal/c.yaml:
    coverage: none
"""


class FakeGitHub:
    """Answers ``gh api`` calls from tables; counts each path's calls.

    ``repos/<repo>/issues/<n>`` comes from ``states``; a GraphQL query for issue
    ``n`` returns ``closings[n]``, a ``(close event, linked PRs)`` pair. A number in
    ``pulls`` is answered as the REST endpoint answers for a pull request, with a
    ``pull_request`` key, and has no GraphQL issue.
    """

    def __init__(
        self,
        states: dict[int, str],
        transient_failures: int = 0,
        closings: dict[int, tuple[dict[str, Any] | None, list[dict[str, Any]]]] | None = None,
        pulls: frozenset[int] = frozenset(),
    ) -> None:
        self.states = states
        self.transient_failures = transient_failures
        self.closings = closings or {}
        self.pulls = pulls
        self.calls: list[str] = []

    def __call__(self, args: list[str]) -> Any:
        self.calls.append(args[0])
        if self.transient_failures:
            self.transient_failures -= 1
            raise prune.TransientLookupError("HTTP 502")
        if args[0] == "graphql":
            event, linked = self.closings[int(args[-1].removeprefix("number="))]
            issue = {
                "timelineItems": {"nodes": [event] if event else []},
                "closedByPullRequestsReferences": {"nodes": linked},
            }
            return {"data": {"repository": {"issue": issue}}}
        number = int(args[0].rsplit("/", 1)[1])
        state = self.states.get(number)
        if state is None:
            return None
        return {"state": state, "pull_request": {"merged_at": None}} if number in self.pulls else {"state": state}


def _states(github: FakeGitHub, attempts: int = 3) -> prune.IssueStates:
    return prune.IssueStates("prebid/salesagent", fetch=github, attempts=attempts, sleep=lambda _: None)


def _write(tmp_path: Path, text: str = MAP) -> Path:
    path = tmp_path / "map.yaml"
    path.write_bytes(text.encode("utf-8"))
    return path


def test_closed_issue_is_dropped_and_comments_survive(tmp_path: Path) -> None:
    path = _write(tmp_path)
    dropped = prune.prune_file(path, _states(FakeGitHub({101: "open", 102: "closed"})))

    text = path.read_text(encoding="utf-8")
    assert dropped == [
        prune.Dropped("universal/a.yaml", 102, "closed"),
        prune.Dropped("universal/b.yaml", 102, "closed"),
    ]
    assert "    issues: [101]  # trailing comment survives\n" in text
    assert "# header comment survives" in text
    assert yaml.safe_load(text)["storyboards"]["universal/a.yaml"]["note"] == "#101 covers part of it."


def test_storyboard_with_only_closed_issues_keeps_its_row_as_untracked(tmp_path: Path) -> None:
    path = _write(tmp_path)
    prune.prune_file(path, _states(FakeGitHub({101: "open", 102: "closed"})))

    rows = yaml.safe_load(path.read_text(encoding="utf-8"))["storyboards"]
    assert rows["universal/b.yaml"] == {"issues": [], "coverage": "partial"}
    assert rows["universal/c.yaml"] == {"coverage": "none"}


@pytest.mark.parametrize("coverage", ["full", "partial", "none"])
def test_roadmap_shows_a_row_the_cleanup_emptied_as_to_file_whatever_its_coverage(
    tmp_path: Path, coverage: str
) -> None:
    """The cleanup PR's review steps rely on this: `coverage: full` cannot clear an emptied row."""
    path = _write(
        tmp_path, MAP.replace("issues: [102]\n    coverage: partial", f"issues: [102]\n    coverage: {coverage}")
    )
    prune.prune_file(path, _states(FakeGitHub({101: "open", 102: "closed"})))

    row = yaml.safe_load(path.read_text(encoding="utf-8"))["storyboards"]["universal/b.yaml"]
    assert row == {"issues": [], "coverage": coverage}
    assert storyboard_roadmap._render_issue_cell(row) == "**TO FILE**"


def test_missing_issue_is_dropped_as_not_open(tmp_path: Path) -> None:
    path = _write(tmp_path)
    dropped = prune.prune_file(path, _states(FakeGitHub({102: "open"})))

    assert dropped == [prune.Dropped("universal/a.yaml", 101, prune.MISSING)]
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["storyboards"]["universal/a.yaml"]["issues"] == [102]


def test_all_open_leaves_the_file_byte_identical(tmp_path: Path) -> None:
    path = _write(tmp_path, MAP.replace("\n", "\r\n"))
    before = path.read_bytes()

    assert prune.prune_file(path, _states(FakeGitHub({101: "open", 102: "open"}))) == []
    assert path.read_bytes() == before


def test_crlf_line_endings_are_kept_on_rewrite(tmp_path: Path) -> None:
    path = _write(tmp_path, MAP.replace("\n", "\r\n"))
    prune.prune_file(path, _states(FakeGitHub({101: "open", 102: "closed"})))

    assert b"    issues: [101]  # trailing comment survives\r\n" in path.read_bytes()


def test_each_issue_is_looked_up_once(tmp_path: Path) -> None:
    github = FakeGitHub({101: "open", 102: "closed"})
    prune.prune_file(_write(tmp_path), _states(github))

    assert sorted(github.calls) == ["repos/prebid/salesagent/issues/101", "repos/prebid/salesagent/issues/102"]


def test_transient_failure_is_retried(tmp_path: Path) -> None:
    github = FakeGitHub({101: "open", 102: "closed"}, transient_failures=2)
    path = _write(tmp_path)

    assert [d.number for d in prune.prune_file(path, _states(github))] == [102, 102]
    assert github.calls.count("repos/prebid/salesagent/issues/101") == 3


def test_lookup_that_keeps_failing_leaves_the_file_untouched(tmp_path: Path) -> None:
    path = _write(tmp_path)
    github = FakeGitHub({101: "open", 102: "closed"}, transient_failures=99)

    with pytest.raises(prune.LookupFailed, match="gave up after 2 attempts"):
        prune.prune_file(path, _states(github, attempts=2))
    assert path.read_text(encoding="utf-8") == MAP


def test_block_style_issues_list_is_refused_rather_than_misread(tmp_path: Path) -> None:
    path = _write(tmp_path, MAP.replace("issues: [102]\n", "issues:\n      - 102\n"))
    before = path.read_text(encoding="utf-8")

    with pytest.raises(prune.MapFormatError):
        prune.prune_file(path, _states(FakeGitHub({101: "open", 102: "closed"})))
    assert path.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("state", ["open", "closed"])
def test_the_real_map_can_be_rewritten_in_place(state: str) -> None:
    """Every ``issues:`` value in the committed map is a form the rewrite handles.

    Closing every issue must leave every row with ``issues: []`` and change nothing
    else; keeping every issue open must change nothing at all.
    """
    text = (REPO_ROOT / ledger.ISSUE_MAP).read_text(encoding="utf-8")

    pruned, removed = prune.prune(text, lambda _: state == "open")

    mapped = prune.mapped_issues(text)
    assert removed == ([] if state == "open" else [n for numbers in mapped.values() for n in numbers])
    if state == "open":
        assert pruned == text
    else:
        assert all(not numbers for numbers in prune.mapped_issues(pruned).values())


def _closed(closer: dict[str, Any] | None, login: str = "someone") -> dict[str, Any]:
    return {
        "createdAt": "2026-11-20T03:19:41Z",
        "stateReason": "COMPLETED",
        "actor": {"login": login},
        "closer": closer,
    }


def test_closing_names_the_closing_pull_request() -> None:
    line = prune.describe_closing(_closed({"__typename": "PullRequest", "number": 1900}), [])

    assert line == "closed by #1900 (completed, 2026-11-20)"


def test_closing_names_the_closing_commit() -> None:
    commit = {"__typename": "Commit", "abbreviatedOid": "abc1234", "url": "https://github.com/x/y/commit/abc1234"}

    line = prune.describe_closing(_closed(commit), [])

    assert line == "closed by commit [abc1234](https://github.com/x/y/commit/abc1234) (completed, 2026-11-20)"


def test_manual_close_names_the_closer_without_notifying_and_lists_linked_prs() -> None:
    linked = [{"number": 1546, "merged": False}, {"number": 2182, "merged": True}]

    line = prune.describe_closing(_closed(None, login="maintainer"), linked)

    assert line == (
        "closed by `maintainer`, with no closing PR or commit recorded (completed, 2026-11-20); "
        "PRs that say they close it: #1546 (not merged), #2182"
    )


def test_report_lists_each_dropped_issue_once_with_every_row_it_left() -> None:
    github = FakeGitHub(
        {101: "closed", 102: "open"},
        closings={101: (_closed({"__typename": "PullRequest", "number": 1900}), [])},
    )
    dropped = [
        prune.Dropped("universal/a.yaml", 101, "closed"),
        prune.Dropped("universal/b.yaml", 101, "closed"),
        prune.Dropped("universal/c.yaml", 404, prune.MISSING),
    ]

    text = prune.report(dropped, _states(github))

    assert text == (
        "- #101: closed by #1900 (completed, 2026-11-20). Removed from `universal/a.yaml`, `universal/b.yaml`.\n"
        "- #404: no issue #404 exists in prebid/salesagent; check the number for a typo. "
        "Removed from `universal/c.yaml`.\n"
    )


def test_pull_request_number_is_dropped_and_reported_beside_a_closed_issue(tmp_path: Path) -> None:
    github = FakeGitHub(
        {101: "closed", 102: "open"},
        closings={101: (_closed({"__typename": "PullRequest", "number": 1900}), [])},
        pulls=frozenset({102}),
    )
    states = _states(github)
    path = _write(tmp_path)

    dropped = prune.prune_file(path, states)
    text = prune.report(dropped, states)

    assert dropped == [
        prune.Dropped("universal/a.yaml", 101, "closed"),
        prune.Dropped("universal/a.yaml", 102, prune.PULL_REQUEST),
        prune.Dropped("universal/b.yaml", 102, prune.PULL_REQUEST),
    ]
    assert text == (
        "- #101: closed by #1900 (completed, 2026-11-20). Removed from `universal/a.yaml`.\n"
        "- #102: a pull request, not an issue; map the issue that tracks the gap instead. "
        "Removed from `universal/a.yaml`, `universal/b.yaml`.\n"
    )
    assert github.calls.count("graphql") == 1
