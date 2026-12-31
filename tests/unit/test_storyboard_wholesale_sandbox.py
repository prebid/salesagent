"""Wholesale pagination must read the sandbox catalog the controller seeded."""

import pytest
import yaml

from tests.storyboard import corrected_storyboards


@pytest.mark.parametrize("sandbox", [None, True, False])
def test_wholesale_walk_targets_sandbox_without_changing_the_grade(tmp_path, sandbox):
    path = tmp_path / "universal/get-products-pagination-integrity.yaml"
    path.parent.mkdir()
    steps = []
    for name in ("wholesale_first_page", "wholesale_terminal_page"):
        account = {"brand": {"domain": "acmeoutdoor.example"}}
        if sandbox is not None:
            account["sandbox"] = sandbox
        steps.append(
            {
                "id": name,
                "sample_request": {"account": account, "pagination": {"max_results": 1}},
                "validations": [{"check": "response_schema"}],
            }
        )
    board = {"phases": [{"id": "wholesale_pagination_walk", "steps": steps}]}
    path.write_text(yaml.safe_dump(board))
    if sandbox is False:
        with pytest.raises(ValueError, match="live account"):
            corrected_storyboards.correct_wholesale_pagination_accounts(tmp_path)
    else:
        corrected_storyboards.correct_wholesale_pagination_accounts(tmp_path)
        corrected_storyboards.correct_wholesale_pagination_accounts(tmp_path)
        for step in steps:
            step["sample_request"]["account"]["sandbox"] = True
    assert yaml.safe_load(path.read_text()) == board
