"""The Admin UI route reference lists the routes the admin application serves.

docs/development/admin-ui-routes.md is generated from the URL map of the admin app. This guard
renders the page in memory from the in-process composition (``admin_test_app``) and fails
when the committed page differs, naming each route row that is missing or out of date. It
never writes the page: run scripts/generate_admin_route_reference.py to update it.

The other tests see the check fail: the rows the report names, and the exit code of
``--check``.
"""

from pathlib import Path

import pytest
from flask import Flask

import scripts.generate_admin_route_reference as generator
from scripts.generate_admin_route_reference import PAGE, REGENERATE, check, main, render, stale_report
from tests.helpers.admin_session import admin_test_app


@pytest.fixture(scope="module")
def app() -> Flask:
    return admin_test_app()


def _rows(page: str) -> list[str]:
    return [line for line in page.splitlines() if line.startswith("| `")]


def test_admin_route_reference_matches_the_admin_app(app: Flask) -> None:
    report = check(app, PAGE)
    if report:
        pytest.fail(report, pytrace=False)


def test_the_report_names_each_row_missing_from_the_page_and_each_row_not_in_the_app(tmp_path: Path) -> None:
    kept = "| `/a` | GET | none | - | `a` |"
    removed = "| `/b` | GET | none | - | `b` |"
    current = "| `/c` | GET | none | - | `c` |"
    stale = "| `/c` | POST | none | - | `c` |"
    page = tmp_path / "page.md"

    report = stale_report("\n".join([kept, stale]), "\n".join([kept, removed, current]), page)

    assert report.splitlines() == [
        f"{page} is stale. Run: {REGENERATE}",
        f"  not in the page: {removed}",
        f"  not in the page: {current}",
        f"  not in the app:  {stale}",
    ]


def test_a_missing_page_reports_every_row(app: Flask, tmp_path: Path) -> None:
    report = check(app, tmp_path / "missing.md")

    assert report.splitlines()[1:] == [f"  not in the page: {row}" for row in sorted(_rows(render(app)))]


def test_check_exits_1_and_names_the_row_the_page_lacks(
    app: Flask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(generator, "create_app", lambda: app)
    current = render(app)
    row = _rows(current)[0]
    page = tmp_path / "stale.md"
    page.write_text(current.replace(row + "\n", ""), encoding="utf-8")

    assert main(["--check"], page=page) == 1
    assert f"  not in the page: {row}" in capsys.readouterr().out


def test_check_exits_0_on_the_page_it_wrote(app: Flask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(generator, "create_app", lambda: app)
    page = tmp_path / "page.md"

    assert main([], page=page) == 0
    assert main(["--check"], page=page) == 0
