"""Canonical assignment terms below the transport boundary (storage, not workflow)."""

import pytest
from adcp.types import CreativeAssignment as LibraryCreativeAssignment
from adcp.types import PlacementReference as LibraryPlacementReference
from pydantic import ValidationError

from src.core.database.repositories.creative import CreativeAssignmentRepository
from src.core.exceptions import AdCPCapabilityNotSupportedError, AdCPPersistedStateError
from tests.factories import (
    AccountFactory,
    CreativeAssignmentFactory,
    CreativeFactory,
    MediaBuyFactory,
    MediaPackageFactory,
    PrincipalFactory,
    TenantFactory,
)
from tests.harness._base import BareIntegrationEnv

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


@pytest.fixture
def assignment_scope(integration_db):
    with BareIntegrationEnv() as env:
        tenant = TenantFactory()
        principal = PrincipalFactory(tenant=tenant)
        account = AccountFactory(tenant=tenant)
        buy = MediaBuyFactory(tenant=tenant, principal=principal, account_id=account.account_id)
        yield env, tenant, principal, buy


def _key(buy, principal):
    return {
        "media_buy_id": buy.media_buy_id,
        "package_id": buy.packages[0].package_id,
        "principal_id": principal.principal_id,
    }


@pytest.mark.parametrize(
    "requested",
    [{}, {"weight": 0.0}, {"weight": 0.25}, {"weight": 100.0}, None],
    ids=["omitted", "zero", "fractional", "explicit100", "legacy-default"],
)
def test_canonical_weight_survives_postgresql_roundtrip(assignment_scope, requested):
    """The SDK's actual optional number survives commit and a fresh ORM read."""
    env, tenant, principal, buy = assignment_scope
    creative = CreativeFactory(tenant=tenant, principal=principal)
    terms = LibraryCreativeAssignment(creative_id=creative.creative_id, **(requested or {}))
    key = {**_key(buy, principal), "creative_id": creative.creative_id}
    session = env.get_session()
    repo = CreativeAssignmentRepository(session, creative.tenant_id)
    if requested is None:
        repo.create(**key)
    else:
        repo.create(**key, weight=terms.weight)
    session.commit()
    session.expire_all()

    stored = repo.get_existing(**key)
    assert stored is not None
    assert stored.weight == (100 if requested is None else terms.weight)


@pytest.mark.parametrize(
    "refs",
    [None, [LibraryPlacementReference(publisher_domain="publisher.example", placement_id="top")]],
    ids=["None", "refs2"],
)
def test_effective_route_survives_roundtrip_and_detaches(assignment_scope, refs):
    env, tenant, principal, buy = assignment_scope
    creative = CreativeFactory(tenant=tenant, principal=principal)
    session = env.get_session()
    repo = CreativeAssignmentRepository(session, tenant.tenant_id)
    row = repo.create(
        **_key(buy, principal),
        creative_id=creative.creative_id,
        weight=None,
        placement_ids=["legacy-top"],
        placement_refs=refs,
    )
    session.commit()
    session.expire_all()

    (terms,) = repo.get_terms_for_package(**_key(buy, principal)).library
    assert terms.weight is None
    assert terms.placement_refs == refs
    assert terms.placement_ids == (["legacy-top"] if refs is None else None)
    assert row.placement_ids == terms.placement_ids
    if terms.placement_refs:
        terms.placement_refs[0].publisher_domain = "changed.example"
    elif terms.placement_ids:
        terms.placement_ids.append("changed")
    session.commit()
    session.expire_all()
    (unchanged,) = repo.get_terms_for_package(**_key(buy, principal)).library
    assert unchanged.placement_refs == refs
    assert unchanged.placement_ids == (["legacy-top"] if refs is None else None)
    creative_id = creative.creative_id
    session.expunge_all()
    assert unchanged.creative_id == creative_id


@pytest.mark.parametrize("inline", [False, True], ids=["library", "inline"])
def test_replacement_owns_only_one_subset_and_preserves_canonical_terms(assignment_scope, inline):
    env, tenant, principal, buy = assignment_scope
    creatives = [CreativeFactory(tenant=tenant, principal=principal) for _ in range(4)]
    session = env.get_session()
    repo = CreativeAssignmentRepository(session, tenant.tenant_id)
    key = _key(buy, principal)
    retained = repo.create(**key, creative_id=creatives[0].creative_id, inline=inline)
    repo.create(**key, creative_id=creatives[1].creative_id, inline=inline)
    repo.create(**key, creative_id=creatives[2].creative_id, inline=not inline, weight=0)
    session.commit()
    retained_id = retained.assignment_id
    wanted = [
        LibraryCreativeAssignment(
            creative_id=creatives[0].creative_id,
            weight=0.25,
            placement_refs=[LibraryPlacementReference(publisher_domain="publisher.example", placement_id="top")],
            placement_ids=["ignored"],
        ),
        LibraryCreativeAssignment(creative_id=creatives[3].creative_id),
    ]
    result = repo.replace_for_package(**key, assignments=wanted, inline=inline)
    pending = repo.get_terms_for_package(**key)
    assert getattr(pending, "inline" if inline else "library") == result
    session.commit()
    session.expire_all()
    subset = "inline" if inline else "library"
    other_subset = "library" if inline else "inline"
    readback = getattr(repo.get_terms_for_package(**key), subset)
    assert {a.creative_id for a in readback} == {a.creative_id for a in wanted}
    by_id = {a.creative_id: a for a in readback}
    assert by_id[creatives[0].creative_id].weight == 0.25
    assert by_id[creatives[0].creative_id].placement_refs == wanted[0].placement_refs
    assert by_id[creatives[0].creative_id].placement_ids is None
    assert by_id[creatives[3].creative_id].weight is None
    assert by_id[creatives[3].creative_id].placement_refs is None
    assert result == readback
    assert repo.get_existing(**key, creative_id=creatives[0].creative_id).assignment_id == retained_id
    assert repo.get_existing(**key, creative_id=creatives[1].creative_id) is None
    (other,) = getattr(repo.get_terms_for_package(**key), other_subset)
    assert other.creative_id == creatives[2].creative_id
    assert other.weight == 0

    repo.replace_for_package(**key, assignments=[], inline=inline)
    session.commit()
    assert getattr(repo.get_terms_for_package(**key), subset) == ()
    assert getattr(repo.get_terms_for_package(**key), other_subset) == (other,)


@pytest.mark.parametrize("conflict", ["duplicate", "opposite-subset", "foreign-creative"])
def test_replacement_refusal_caught_before_commit_never_changes_any_row(assignment_scope, conflict):
    env, tenant, principal, buy = assignment_scope
    old, new, inline = [CreativeFactory(tenant=tenant, principal=principal) for _ in range(3)]
    foreign_principal = PrincipalFactory(tenant=tenant)
    foreign = CreativeFactory(tenant=tenant, principal=foreign_principal)
    session = env.get_session()
    repo = CreativeAssignmentRepository(session, tenant.tenant_id)
    key = _key(buy, principal)
    repo.create(**key, creative_id=old.creative_id, weight=75)
    repo.create(**key, creative_id=inline.creative_id, inline=True)
    session.commit()
    before = repo.get_terms_for_package(**key)
    bad_id = {
        "duplicate": new.creative_id,
        "opposite-subset": inline.creative_id,
        "foreign-creative": foreign.creative_id,
    }[conflict]
    with pytest.raises(ValueError):
        repo.replace_for_package(
            **key,
            assignments=[LibraryCreativeAssignment(creative_id=cid) for cid in (new.creative_id, bad_id)],
            inline=False,
        )
    session.commit()
    session.expire_all()
    assert repo.get_terms_for_package(**key) == before
    assert repo.get_existing(**key, creative_id=new.creative_id) is None


def test_empty_canonical_refs_refuse_before_mutation(assignment_scope):
    """Pinned core/creative-assignment.json /properties/placement_refs/minItems is 1."""
    env, tenant, principal, buy = assignment_scope
    old, new = [CreativeFactory(tenant=tenant, principal=principal) for _ in range(2)]
    session = env.get_session()
    repo = CreativeAssignmentRepository(session, tenant.tenant_id)
    key = _key(buy, principal)
    repo.create(**key, creative_id=old.creative_id, weight=75)
    session.commit()
    before = repo.get_terms_for_package(**key)
    with pytest.raises(ValidationError) as caught:
        repo.create(**key, creative_id=new.creative_id, placement_refs=[], placement_ids=["legacy-top"])
    assert caught.value.errors()[0]["loc"] == ("placement_refs",)
    assert caught.value.errors()[0]["type"] == "too_short"
    session.commit()
    assert repo.get_terms_for_package(**key) == before
    assert repo.get_existing(**key, creative_id=new.creative_id) is None


def test_unrepresentable_historical_route_is_preserved_and_refused_on_typed_read(assignment_scope):
    """Historical legacy [] is not rewritten into guessed unrestricted delivery."""
    env, tenant, principal, buy = assignment_scope
    creative = CreativeFactory(tenant=tenant, principal=principal)
    key = _key(buy, principal)
    historical = CreativeAssignmentFactory(
        tenant_id=tenant.tenant_id, **key, creative_id=creative.creative_id, placement_ids=[]
    )
    session = env.get_session()
    repo = CreativeAssignmentRepository(session, tenant.tenant_id)
    with pytest.raises(AdCPPersistedStateError) as caught:
        repo.get_terms_for_package(**key)
    assert caught.value.field == "placement_ids"
    assert caught.value.details.creative_id == creative.creative_id
    session.commit()
    session.refresh(historical)
    assert historical.placement_ids == []
    assert historical.placement_refs is None


@pytest.mark.parametrize("canonical", [False, True], ids=["legacy-route", "structured-route"])
def test_replacement_result_cannot_mutate_pending_persistence(assignment_scope, canonical):
    env, tenant, principal, buy = assignment_scope
    creative = CreativeFactory(tenant=tenant, principal=principal)
    session = env.get_session()
    repo = CreativeAssignmentRepository(session, tenant.tenant_id)
    key = _key(buy, principal)
    repo.create(**key, creative_id=creative.creative_id)
    session.commit()
    route = (
        {"placement_refs": [LibraryPlacementReference(publisher_domain="publisher.example", placement_id="top")]}
        if canonical
        else {"placement_ids": ["legacy-top"]}
    )
    wanted = LibraryCreativeAssignment(creative_id=creative.creative_id, weight=0.25, **route)
    (returned,) = repo.replace_for_package(**key, assignments=[wanted], inline=False)
    if canonical:
        returned.placement_refs[0].publisher_domain = "changed.example"
    else:
        returned.placement_ids.append("changed")
    session.commit()
    session.expire_all()
    assert repo.get_terms_for_package(**key).library == (wanted,)


@pytest.mark.parametrize("unsupported", [{"rotation_mode": "even"}, {"group_id": "pool"}, {"sequence_position": 1}])
def test_unrepresentable_rotation_refuses_before_mutation(assignment_scope, unsupported):
    """Storage preflight, not a wire-contract proof (the B8 consumer must grade that)."""
    env, tenant, principal, buy = assignment_scope
    old, new = [CreativeFactory(tenant=tenant, principal=principal) for _ in range(2)]
    session = env.get_session()
    repo = CreativeAssignmentRepository(session, tenant.tenant_id)
    key = _key(buy, principal)
    repo.create(**key, creative_id=old.creative_id, weight=75)
    session.commit()
    before = repo.get_terms_for_package(**key)
    with pytest.raises(AdCPCapabilityNotSupportedError) as caught:
        repo.replace_for_package(
            **key,
            assignments=[LibraryCreativeAssignment(creative_id=new.creative_id, **unsupported)],
            inline=False,
        )
    field = next(iter(unsupported))
    assert caught.value.field == field
    assert caught.value.details.capability == field
    session.commit()
    assert repo.get_terms_for_package(**key) == before


@pytest.mark.parametrize("outside", ["tenant", "principal", "buy", "package"])
def test_new_assignment_operations_refuse_out_of_scope_without_mutation(assignment_scope, outside):
    env, tenant, principal, buy = assignment_scope
    creative = CreativeFactory(tenant=tenant, principal=principal)
    other_tenant = TenantFactory()
    other_principal = PrincipalFactory(tenant=other_tenant)
    other_account = AccountFactory(tenant=other_tenant)
    other_buy = MediaBuyFactory(tenant=other_tenant, principal=other_principal, account_id=other_account.account_id)
    other_package = MediaPackageFactory(media_buy=other_buy, package_id="foreign-package")
    session = env.get_session()
    repo = CreativeAssignmentRepository(session, tenant.tenant_id)
    key = _key(buy, principal)
    repo.create(**key, creative_id=creative.creative_id, weight=0)
    session.commit()
    scoped = dict(key)
    if outside == "tenant":
        wrong_repo = CreativeAssignmentRepository(session, other_tenant.tenant_id)
    else:
        wrong_repo = repo
        if outside == "principal":
            scoped["principal_id"] = other_principal.principal_id
        elif outside == "buy":
            scoped["media_buy_id"] = other_buy.media_buy_id
        else:
            scoped["package_id"] = other_package.package_id
    for operation in ("read", "replace"):
        with pytest.raises(ValueError):
            if operation == "read":
                wrong_repo.get_terms_for_package(**scoped)
            else:
                wrong_repo.replace_for_package(**scoped, assignments=[], inline=False)
        session.commit()
    (unchanged,) = repo.get_terms_for_package(**key).library
    assert unchanged.creative_id == creative.creative_id
    assert unchanged.weight == 0
