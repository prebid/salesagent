"""comply_test_controller ``seed_creative_format``, against a real database and production's format path.

The controller is reached through its implementation (it has no registry row in the test
process). ``list_creative_formats`` runs through ``CreativeFormatsEnv``, which serves
production's testing-mode creative agent registry, so the listing path is production's own.
Each case shows the seeded format reaching the targeted sandbox account's list, and
nothing reaching any other caller's.

Spec: AdCP ``comply-test-controller.mdx`` at the pinned version ("The seller MUST expose the
seeded format_id in list_creative_formats responses"); storyboard
``pagination-integrity-creative-formats.yaml``.
"""

from __future__ import annotations

import pytest

from tests.harness.comply_test_controller import ControllerCallerMixin
from tests.harness.creative_formats import CreativeFormatsEnv

pytestmark = [pytest.mark.requires_db, pytest.mark.usefixtures("_fresh_state")]
_SANDBOX = ControllerCallerMixin.caller_account_id(True)
_LIVE = ControllerCallerMixin.caller_account_id(False)
_FORMAT_A = {"name": "Pagination Integrity Format A", "type": "display"}
_FORMAT_B = {"name": "Pagination Integrity Format B", "type": "display"}


class FormatControllerEnv(ControllerCallerMixin, CreativeFormatsEnv):
    pass


def _env():
    return FormatControllerEnv(ad_server="mock", account_sandbox=True)


def _setup(env):
    env.setup_caller()
    env.setup_caller(sandbox=False)
    env.declare_reference_formats("video_vast", "display_300x250_image")


def _seed(env, format_id, fixture, *, account=None, storyboard="pagination_integrity_creative_formats"):
    return env.call_controller(
        "seed_creative_format", {"format_id": format_id, "fixture": fixture}, account=account, storyboard=storyboard
    )


def _listed(env: CreativeFormatsEnv, account_id: str | None, **filters) -> object:
    from adcp.types import AccountReferenceById

    from src.core.resolved_identity import with_account
    from src.core.schemas import ListCreativeFormatsRequest

    identity = (
        env.identity if account_id is None else with_account(env.identity, AccountReferenceById(account_id=account_id))
    )
    from src.compliance_testing import controller_list_formats_impl

    return controller_list_formats_impl(req=ListCreativeFormatsRequest(**filters), identity=identity)


def test_seeded_formats_page_through_the_sandbox_accounts_list(integration_db) -> None:
    """The storyboard's walk: two seeded formats, max_results=1, a continuation page then a terminal one."""
    with _env() as env:
        _setup(env)
        first_seed = _seed(env, "pagination_integrity_format_1", _FORMAT_A)
        second_seed = _seed(env, "pagination_integrity_format_2", _FORMAT_B)
        first = _listed(env, _SANDBOX, name_search="Pagination Integrity Format", pagination={"max_results": 1})
        last = _listed(
            env,
            _SANDBOX,
            name_search="Pagination Integrity Format",
            pagination={"max_results": 1, "cursor": first.pagination.cursor},
        )
    assert first_seed.success is True and second_seed.success is True
    assert [f.format_id.id for f in first.formats] == ["pagination_integrity_format_1"]
    assert (first.pagination.has_more, first.pagination.total_count) == (True, 2)
    assert first.pagination.cursor
    assert [f.format_id.id for f in last.formats] == ["pagination_integrity_format_2"]
    assert (last.pagination.has_more, last.pagination.cursor) == (False, None)


def test_a_live_account_and_an_account_less_caller_never_list_a_seeded_format(integration_db) -> None:
    with _env() as env:
        _setup(env)
        _seed(env, "pagination_integrity_format_1", _FORMAT_A)
        live = _listed(env, _LIVE, name_search="Pagination Integrity Format")
        no_account = _listed(env, None, name_search="Pagination Integrity Format")
    assert live.formats == []
    assert no_account.formats == []


def test_nothing_seeded_leaves_the_list_unchanged(integration_db) -> None:
    """With no seed, the sandbox account's list is the products' projection, the same as an account-less caller's."""
    with _env() as env:
        _setup(env)
        sandbox = _listed(env, _SANDBOX)
        no_account = _listed(env, None)
    assert sorted(f.format_id.id for f in sandbox.formats) == ["display_300x250_image", "video_vast"]
    assert [f.format_id for f in sandbox.formats] == [f.format_id for f in no_account.formats]


def test_a_seed_naming_a_live_account_stores_nothing(integration_db, _fresh_state) -> None:
    with _env() as env:
        _setup(env)
        result = _seed(env, "pagination_integrity_format_1", _FORMAT_A, account={"account_id": _LIVE, "sandbox": True})
        sandbox = _listed(env, _SANDBOX, name_search="Pagination Integrity Format")
    assert (result.success, result.error) == (False, "FORBIDDEN")
    assert sandbox.formats == []


def test_a_bare_assertion_stores_nothing(integration_db) -> None:
    with _env() as env:
        _setup(env)
        result = _seed(env, "pagination_integrity_format_1", _FORMAT_A, account={"sandbox": True})
        sandbox = _listed(env, _SANDBOX, name_search="Pagination Integrity Format")
    assert (result.success, result.error) == (False, "FORBIDDEN")
    assert sandbox.formats == []


def test_an_equivalent_reseed_succeeds_and_a_diverging_one_is_refused(integration_db) -> None:
    with _env() as env:
        _setup(env)
        _seed(env, "pagination_integrity_format_1", _FORMAT_A)
        again = _seed(env, "pagination_integrity_format_1", _FORMAT_A)
        diverged = _seed(env, "pagination_integrity_format_1", {**_FORMAT_A, "name": "Renamed"})
        listed = _listed(env, _SANDBOX, name_search="Pagination Integrity Format")
    assert again.success is True
    assert (diverged.success, diverged.error) == (False, "INVALID_PARAMS")
    assert "name" in diverged.error_detail
    assert [f.name for f in listed.formats] == ["Pagination Integrity Format A"]


def test_a_fixture_that_is_not_a_format_is_refused(integration_db, _fresh_state) -> None:
    with _env() as env:
        _setup(env)
        result = _seed(env, "pagination_integrity_format_1", {"type": "display"})
        sandbox = _listed(env, _SANDBOX, name_search="Pagination Integrity Format")
    assert (result.success, result.error) == (False, "INVALID_PARAMS")
    assert sandbox.formats == []


def test_a_seed_naming_a_catalogue_format_does_not_list_it_twice(integration_db) -> None:
    """The products already list display_300x250_image; a seed under the same identity is not a second entry."""
    with _env() as env:
        _setup(env)
        env.declare_reference_formats("video_vast")
        assert _seed(env, "display_300x250_image", {"name": "A different definition"}).success
        env.declare_reference_formats("video_vast", "display_300x250_image")
        collision = _seed(env, "display_300x250_image", {"name": "A different definition"})
        assert (collision.success, collision.error) == (False, "INVALID_PARAMS")
        listed = _listed(env, _SANDBOX)
    ids = [f.format_id.id for f in listed.formats]
    assert ids.count("display_300x250_image") == 1
    assert "A different definition" not in [f.name for f in listed.formats]


def test_correlation_is_opaque_and_only_normalized_fields_define_equivalence(integration_db):
    with _env() as env:
        _setup(env)
        assert _seed(env, "fixture_1", _FORMAT_A).success
        assert _seed(env, "fixture_1", {**_FORMAT_A, "type": "ignored"}, storyboard="second").success
        assert _seed(env, "fixture_1", _FORMAT_B, storyboard="third").error == "INVALID_PARAMS"
        listed = _listed(env, _SANDBOX, name_search="Pagination Integrity Format")
    assert [f.name for f in listed.formats] == [_FORMAT_A["name"]]


def test_pagination_sandbox_accounts_come_from_bundle():
    from scripts.setup.seed_storyboard_tenant import kit_literal_account_ids

    ids = kit_literal_account_ids()
    assert {"acct_pagination_integrity_formats", "acct_pagination_integrity"} <= set(ids)
    assert "acct_pagination_integrity_accounts_1" not in ids
