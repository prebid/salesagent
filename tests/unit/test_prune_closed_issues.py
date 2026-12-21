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

from scripts.audit import ledger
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
    """Answers ``repos/<repo>/issues/<n>`` from a state table; counts each path's calls."""

    def __init__(self, states: dict[int, str], transient_failures: int = 0) -> None:
        self.states = states
        self.transient_failures = transient_failures
        self.calls: list[str] = []

    def __call__(self, path: str) -> dict[str, Any] | None:
        self.calls.append(path)
        if self.transient_failures:
            self.transient_failures -= 1
            raise prune.TransientLookupError("HTTP 502")
        state = self.states.get(int(path.rsplit("/", 1)[1]))
        return None if state is None else {"state": state}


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
