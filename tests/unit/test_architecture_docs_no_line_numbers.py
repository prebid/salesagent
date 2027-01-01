"""Guard: a living documentation page names a code location by symbol, never by line number.

A line number goes stale with the next edit to the file it points into, and nothing fails
when it does: the page keeps citing a line that now holds something else. A reader who
follows it lands on the wrong code and has no way to tell. The page must name the
function, class, test, constant, or section instead -- those survive an edit above them.

What counts as a line-number reference (in running text and in fenced code alike, because a
reference inside a code comment goes stale the same way):

- a file path with a line or a range: ``src/core/tools/media_buy_create.py:2331``,
  ``tests/harness/_realize.py:94-105``, ``Makefile:15-31``, ``list_creative_formats.mdx:654``
- a line or a range in code font after a path: ``:992``, ``:4104-4135``
- a GitHub line anchor on a branch URL: ``/blob/main/...#L120``
- the same in words: ``line 54``, ``lines 2488, 2514-2518``

Permalinks pinned to a commit SHA (``/blob/<40 hex>/...#L12``), host and port pairs
(``localhost:8000``) and times (``10:04:10``) are allowed. A port alone in code font
(``:8000``) reads exactly like a line, so write it with its host or in words (port 8000).

The scan covers Markdown and MDX under ``docs/`` and at the repository root, every
``CLAUDE.md`` under ``src/`` and ``tests/``, every ``README.md`` under ``tests/``, and the
rules, skills and agents under ``.claude/``. Dated records are not scanned: they describe the
code at the moment they were written, so their line numbers are right for the commit they
cite. The scan never reaches ``archive/`` or the rest of ``.claude/``; the records inside the
scanned areas are ``DATED_RECORD_DIRS`` and ``DATED_RECORD_FILES``, the one list of them --
no second copy lives anywhere else.
"""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

import pytest

from tests.unit._architecture_helpers import REPO_ROOT, format_failure, iter_git_tracked_files, rel
from tests.utils.derived_population import assert_derived_population

_EXTENSIONS = "py|pyi|js|ts|html|j2|toml|ya?ml|ini|cfg|conf|template|sh|feature|sql|json|mdx?|txt|c4"

# Match Makefile as a complete basename. Allowing any extensionless name would flag host:port.
_MAKEFILE = r"(?<![\w.-])(?:[A-Za-z0-9_./-]*/)?Makefile"
LINE_REFERENCE = re.compile(
    "|".join(
        (
            rf"(?:[A-Za-z0-9_./-]+\.(?:{_EXTENSIONS})|{_MAKEFILE}):[0-9]+(?:-[0-9]+)?",
            r"`:[0-9]+(?:-[0-9]+)?`",
            # Branch names only. A 40-hex SHA is not one of them, so a pinned permalink never matches.
            r"/blob/(?:main|master|develop)/[^ )]*#L[0-9]+",
            r"\b[Ll]ines? [0-9]+",
        )
    )
)

#: Pages that describe the code as of a past moment. A line number in one is correct for the
#: commit it cites, so it is not scanned. Each prefix ends in ``/``. The records outside the
#: scanned areas, ``archive/`` and everything under ``.claude/`` but its rules, skills and
#: agents, need no entry: ``is_living_doc`` never reaches them.
DATED_RECORD_DIRS = (
    "docs/reports/",
    "docs/audits/",
    "docs/releases/",
    "docs/decisions/",
)

#: release-please writes it from commit subjects, so it is a record, not a page anyone edits.
DATED_RECORD_FILES = ("CHANGELOG.md",)

_CLAUDE_TOOLING_DIRS = frozenset({"rules", "skills", "agents"})

FIX_HINT = (
    "Name the function, class, test, constant, or section the line pointed at, instead of the line. "
    "Open the code, find that symbol, and write its name. If the code moved or is gone, rewrite or "
    "delete the sentence. Never replace one line number with another. A port is not a line: write it "
    "with its host (localhost:8000) or in words (port 8000)."
)


def is_living_doc(path: str) -> bool:
    """Is the repo-relative *path* a Markdown or MDX page the guard scans?"""
    if not path.endswith((".md", ".mdx")) or path in DATED_RECORD_FILES or path.startswith(DATED_RECORD_DIRS):
        return False
    parts = PurePosixPath(path).parts
    name = parts[-1]
    if len(parts) == 1 or parts[0] == "docs":
        return True
    if parts[0] in ("src", "tests") and name == "CLAUDE.md":
        return True
    if parts[0] == "tests" and name == "README.md":
        return True
    return parts[0] == ".claude" and parts[1] in _CLAUDE_TOOLING_DIRS


def living_doc_paths() -> list[Path]:
    """Every page the guard scans, from ``git ls-files``."""
    return [path for path in iter_git_tracked_files(REPO_ROOT) if is_living_doc(rel(path))]


def find_references(text: str) -> list[tuple[int, str]]:
    """Every ``(line in the page, matched text)`` in *text*."""
    return [
        (lineno, m.group()) for lineno, line in enumerate(text.splitlines(), 1) for m in LINE_REFERENCE.finditer(line)
    ]


@pytest.mark.arch_guard
@pytest.mark.parametrize(
    "text",
    [
        "src/core/tools/media_buy_create.py:2331",
        "tests/harness/_realize.py:94-105",
        "BR-ADMIN-ACCOUNTS.feature:13-15",
        "Run `make quality-ci` (Makefile:15-31)",
        "See `tools/Makefile:8`",
        "v3.1.1:docs/creative/task-reference/list_creative_formats.mdx:654",
        "See `reference.mdx:10-13`",
        "see `tests/unit/test_architecture_bdd_wire_discipline.py` (`:992` onward)",
        "the AdCP branch uses (`tests/bdd/conftest.py`, `:4104-4135`)",
        "https://github.com/prebid/salesagent/blob/main/src/app.py#L120",
        "https://github.com/prebid/salesagent/blob/develop/src/app.py#L12-L30",
        "# defined at config/app.yaml:7",
        "through the map in `config/nginx/nginx-tls-test.conf.template:39-44`",
        "`_assert_compliant` (line 54) is outcome-aware",
        "for example lines 2488, 2514-2518",
        "Line 12 of the feature names the transports",
    ],
)
def test_detector_catches_a_line_number_reference(text: str) -> None:
    assert find_references(text), f"the detector let a line-number reference through: {text!r}"


@pytest.mark.arch_guard
@pytest.mark.parametrize(
    "text",
    [
        "https://github.com/prebid/salesagent/blob/" + "0123456789abcdef0123456789abcdef01234567" + "/src/app.py#L12",
        "Spec: https://github.com/adcontextprotocol/adcp/blob/{COMMIT}/dist/schemas/core/media-buy.json#L42",
        "curl http://localhost:8000/mcp/",
        "the admin UI listens on `localhost:8000`",
        "nginx terminates TLS on port 8443",
        "logged at 10:04:10 and again at 10:04:11",
        "src/core/tools/media_buy_create.py names the controller",
        "See the `quality-ci` target in `Makefile`",
        "See Error Handling in `list_creative_formats.mdx`",
        "NotMakefile:12",
        "host-Makefile:8000",
        "`tests/unit/test_architecture_bdd_wire_discipline.py` bans that key",
        "a 4,000-line conftest, a line-length of 120, and a pipeline 3 stages deep",
        "key: value",
    ],
)
def test_detector_passes_a_permitted_form(text: str) -> None:
    assert find_references(text) == [], f"the detector flagged a permitted form: {text!r}"


@pytest.mark.arch_guard
def test_detector_reports_the_line_in_the_page_and_the_matched_text() -> None:
    page = "first\nsecond cites src/app.py:12 and `:34`\n```sh\n# See tools/Makefile:5-9 and guide.mdx:42\n```"
    assert find_references(page) == [(2, "src/app.py:12"), (2, "`:34`"), (4, "tools/Makefile:5-9"), (4, "guide.mdx:42")]


@pytest.mark.arch_guard
@pytest.mark.parametrize(
    "path",
    [
        "README.md",
        "CLAUDE.md",
        "SOURCE.md",
        "docs/development/request-lifecycle.md",
        "docs/design/error-architecture.md",
        "docs/development/guide.mdx",
        "src/core/tools/CLAUDE.md",
        "tests/CLAUDE.md",
        "tests/unit/CLAUDE.md",
        "tests/bdd/README.md",
        ".claude/rules/patterns/code-patterns.md",
        ".claude/skills/guard/SKILL.md",
        ".claude/agents/qc-validator.md",
    ],
)
def test_living_doc_is_scanned(path: str) -> None:
    assert is_living_doc(path)


@pytest.mark.arch_guard
@pytest.mark.parametrize(
    "path",
    [
        "archive/old-plan.md",
        ".claude/reviews/pr-1.md",
        ".claude/reports/audit.md",
        ".claude/merge-review/main.md",
        "docs/reports/coverage.md",
        "docs/reports/coverage.mdx",
        "docs/audits/epic-8qela-triage.md",
        "docs/releases/v1.md",
        "docs/decisions/0001.md",
        "CHANGELOG.md",
        "docs/design/diagram.html",
        "src/a2a_server/README.md",
        ".claude/commands/team.md",
        "tests/unit/test_something.py",
    ],
)
def test_dated_record_or_other_file_is_not_scanned(path: str) -> None:
    assert not is_living_doc(path)


@pytest.mark.arch_guard
def test_every_dated_record_dir_is_a_directory_prefix() -> None:
    """``docs/reports`` without the slash would also exclude ``docs/reports-index.md``."""
    assert all(d.endswith("/") for d in DATED_RECORD_DIRS)


@pytest.mark.arch_guard
def test_the_scan_reads_a_real_population() -> None:
    """An empty walk finds no references and passes; this keeps it from passing over nothing."""
    assert_derived_population(
        living_doc_paths(),
        name="living documentation pages",
        derived_from="git ls-files filtered by is_living_doc",
        minimum=100,
    )


@pytest.mark.arch_guard
def test_no_living_doc_gains_a_line_number_reference() -> None:
    violations = [
        f"{rel(path)}:{lineno}: {text}"
        for path in living_doc_paths()
        for lineno, text in find_references(path.read_text(encoding="utf-8"))
    ]
    assert not violations, format_failure(
        summary="Living documentation names code by line number:", violations=violations, fix_hint=FIX_HINT
    )
