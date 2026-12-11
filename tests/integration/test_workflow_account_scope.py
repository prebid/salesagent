"""PostgreSQL ownership-role contract, including ambiguous historical mappings.

These are repository states, not buyer wire answers: the schema permits old
unbound/conflicting rows and duplicate object links. Real BDD separately grades
creation-time capture, authorization and the buyer's wire refusals on all four legs.
"""

from collections.abc import Iterator

import pytest

from src.core.database.repositories.uow import WorkflowUoW
from tests.factories import MediaBuyFactory, WorkflowStepFactory
from tests.factories.media_buy import default_request_packages
from tests.factories.request import CreateMediaBuyRequestFactory
from tests.factories.workflow import ContextFactory
from tests.harness._base import BareIntegrationEnv
from tests.helpers.account_seeding import seed_account_with_access

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


class WorkflowScopeEnv(BareIntegrationEnv):
    """Factory-owned real historical rows; repository writes own their mappings."""

    def seed_scope_case(
        self,
        roles: tuple[str, ...],
        mapped_buys: tuple[int, ...],
    ) -> tuple[str, str, tuple[str, str]]:
        assert self.use_real_db is True
        assert self.mock == {}
        tenant, principal = self.setup_default_data()
        accounts = (
            self.setup_default_account(),
            seed_account_with_access(tenant, principal, account_id="other-scope-account"),
        )
        buys = tuple(
            MediaBuyFactory(
                tenant=tenant,
                principal=principal,
                account_id=account.account_id,
                raw_request=CreateMediaBuyRequestFactory.payload(
                    account={"account_id": account.account_id}, packages=default_request_packages()
                ),
            )
            for account in accounts
        )
        step = WorkflowStepFactory(
            context=ContextFactory(principal=principal), owner="publisher", status="requires_approval"
        )
        with WorkflowUoW(self.tenant_id) as unit:
            assert unit.workflows is not None
            for role in roles:
                unit.workflows.add_mapping(
                    step_id=step.step_id,
                    object_type="creative" if role == "malformed" else "account",
                    object_id=accounts[1 if role == "B" else 0].account_id,
                    action="account_scope",
                )
            for index in mapped_buys:
                unit.workflows.add_mapping(
                    step_id=step.step_id, object_type="media_buy", object_id=buys[index].media_buy_id, action="create"
                )
        return step.step_id, principal.principal_id, (accounts[0].account_id, accounts[1].account_id)


@pytest.fixture
def scope_env(integration_db: object) -> Iterator[WorkflowScopeEnv]:
    with WorkflowScopeEnv() as env:
        yield env


@pytest.mark.parametrize(
    ("roles", "mapped_buys", "visible"),
    [
        ((), (0,), (True, False)),
        (("A",), (1,), (True, False)),
        (("A", "B"), (0,), (False, False)),
        (("malformed",), (0,), (False, False)),
        ((), (), (False, False)),
        ((), (0, 1), (False, False)),
        (("A", "A"), (0,), (True, False)),
    ],
    ids=[
        "legacy-buy",
        "explicit-wins",
        "conflict",
        "malformed",
        "unknown-history",
        "ambiguous-legacy",
        "duplicate-role",
    ],
)
def test_account_scope_get_page_and_count_agree_without_multiplying_links(
    scope_env: WorkflowScopeEnv, roles: tuple[str, ...], mapped_buys: tuple[int, ...], visible: tuple[bool, bool]
) -> None:
    step_id, principal_id, accounts = scope_env.seed_scope_case(roles, mapped_buys)
    with WorkflowUoW(scope_env.tenant_id) as unit:
        assert unit.workflows is not None
        # Unknown legacy ownership stays available to trusted internal/admin work.
        assert unit.workflows.get_by_step_id(step_id) is not None
        for account_id, expected in zip(accounts, visible, strict=True):
            step = unit.workflows.get_by_step_id(step_id, principal_id=principal_id, account_id=account_id)
            rows = unit.workflows.list_by_tenant(step_ids=[step_id], principal_id=principal_id, account_id=account_id)
            count = unit.workflows.count_by_tenant(step_ids=[step_id], principal_id=principal_id, account_id=account_id)
            assert (step is not None) is expected
            assert [row.step_id for row in rows] == ([step_id] if expected else [])
            assert count == int(expected)
