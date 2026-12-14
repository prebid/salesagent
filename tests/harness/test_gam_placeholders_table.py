"""The GAM placeholders Then reads its whole table, or fails.

"Google Ad Manager received one line item, whose creative placeholders are:" compares only
the columns its table names. A header the step has no reader for must fail it: read as a
column the scenario left out, a mistyped ``creativeTemplateId`` would pass a line item whose
placeholder names no template, or names it as text. Pure logic over the step function and a
stand-in for the env's record of what GAM was sent.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from tests.bdd.steps.domain.gam_seller import then_line_item_placeholders

_STAMPED = {"creativeSizeType": "NATIVE", "creativeTemplateId": 987654}
_UNSTAMPED = {"creativeSizeType": "NATIVE"}
_AS_TEXT = {"creativeSizeType": "NATIVE", "creativeTemplateId": "987654"}


def _ctx(placeholder: dict[str, Any]) -> dict[str, Any]:
    """A scenario context whose env was sent one line item, carrying one 1x1 *placeholder*."""
    line_item = {
        "creativePlaceholders": [{"size": {"width": 1, "height": 1}, "expectedCreativeCount": 1} | placeholder]
    }
    return {"env": SimpleNamespace(gam_objects_sent=lambda service, method: [line_item])}


def test_the_table_that_states_the_sent_placeholder_passes():
    then_line_item_placeholders(
        _ctx(_STAMPED), [["size", "creativeSizeType", "creativeTemplateId"], ["1x1", "NATIVE", "987654"]]
    )


@pytest.mark.parametrize("sent", [_UNSTAMPED, _AS_TEXT], ids=["unstamped", "as-text"])
def test_a_template_id_gam_was_not_sent_as_the_integer_fails(sent: dict[str, Any]):
    with pytest.raises(AssertionError, match="creative placeholders"):
        then_line_item_placeholders(_ctx(sent), [["size", "creativeTemplateId"], ["1x1", "987654"]])


@pytest.mark.parametrize("sent", [_STAMPED, _UNSTAMPED, _AS_TEXT], ids=["stamped", "unstamped", "as-text"])
def test_a_column_the_step_has_no_reader_for_fails_whatever_gam_was_sent(sent: dict[str, Any]):
    """``creativeTemplateID`` is not ``creativeTemplateId``: the table is refused, not read without the column."""
    with pytest.raises(AssertionError, match="creativeTemplateID"):
        then_line_item_placeholders(_ctx(sent), [["size", "creativeTemplateID"], ["1x1", "987654"]])


def test_a_table_that_names_no_size_fails():
    with pytest.raises(AssertionError, match="no 'size'"):
        then_line_item_placeholders(_ctx(_STAMPED), [["creativeSizeType"], ["NATIVE"]])
