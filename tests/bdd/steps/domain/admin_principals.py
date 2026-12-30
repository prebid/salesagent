"""Read principal form responses and their persisted effects on either admin transport."""

import html
import json
import re
from urllib.parse import urlsplit

from pytest_bdd import given, parsers, then, when

from src.core.credentials import hash_token
from src.core.platform_mappings import mock_platform_mapping
from tests.bdd.steps.domain.admin_accounts import _require_admin_page
from tests.helpers.credentials import displayed_token


@given("the advertiser form is open")
def open_form(ctx):
    ctx["admin_page"] = ctx["env"].get_create_form()
    assert _require_admin_page(ctx).status_code == 200


@given(parsers.parse('advertiser "{principal_id}" exists in {where} tenant'))
def seed_advertiser(ctx, principal_id, where):
    env = ctx["env"]
    tenant_id = f"{env.tenant_id}_other" if where == "another" else env.tenant_id
    env.seed_principal(principal_id=principal_id, tenant_id=tenant_id)
    if where == "this":
        ctx["original_token_hash"] = env.token_hash(principal_id)


@when(parsers.parse("the advertiser form submits ID {id}"))
def submit_id(ctx, id):
    fields = {} if id == "omitted" else {"principal_id": json.loads(id)}
    ctx["admin_page"] = ctx["env"].post_create(**fields)


@when(parsers.re(r'the advertiser form submits field "(?P<field>[^"]+)" as "(?P<value>.*)"'))
def submit_field(ctx, field, value):
    ctx["admin_page"] = ctx["env"].post_create(principal_id="buyer", **{field: value})


@when(parsers.re(r'the advertiser edit submits field "(?P<field>[^"]+)" as "(?P<value>.*)"'))
def submit_edit(ctx, field, value):
    ctx["admin_page"] = ctx["env"].post_edit("buyer", **{"name": "Replacement", "enable_mock": "1", field: value})


@then(parsers.parse("the advertiser is stored with ID {id} and the displayed token"))
def accepted(ctx, id):
    env = ctx["env"]
    response = _require_admin_page(ctx)
    assert response.status_code == 302
    assert urlsplit(response.headers["Location"]).path == f"/tenant/{env.tenant_id}/settings/advertisers"
    page = env.follow(response)
    assert page.status_code == 200
    token = displayed_token(page.data.decode())
    (row,) = env.principals(name="Created Advertiser")
    assert row.principal_id == json.loads(id)
    assert row.token_hash == hash_token(token)
    assert row.platform_mappings["mock"]["advertiser_id"] == mock_platform_mapping(row.principal_id)["advertiser_id"]
    assert token.encode() not in env.follow(response).data, "The plaintext token is shown once"


@then("the advertiser create audit records success")
def create_success(ctx):
    assert [row.success for row in ctx["env"].audit_rows("AdminUI.create_principal", method="POST")] == [True]


@then(parsers.parse('the advertiser {operation} is refused with "{message}"'))
def refused(ctx, operation, message):
    env = ctx["env"]
    response = _require_admin_page(ctx)
    assert response.status_code == 302
    suffix = "create" if operation == "create" else "buyer/edit"
    assert urlsplit(response.headers["Location"]).path == f"/tenant/{env.tenant_id}/principals/{suffix}"
    page = env.follow(response)
    assert page.status_code == 200
    assert message in html.unescape(page.data.decode())
    assert b"shown only now:" not in page.data
    assert env.principals(name="Created Advertiser") == []
    assert env.principals(name="Replacement") == []
    (row,) = env.audit_rows(f"AdminUI.{operation}_principal", method="POST")
    assert not row.success
    assert row.error_message == message


@then(parsers.parse('the advertiser create is refused on the error page with "{message}"'))
def refused_on_error_page(ctx, message):
    """The admin error handler's answer to a refusal posted from no page: the error page, 400, with *message*."""
    env = ctx["env"]
    response = _require_admin_page(ctx)
    assert response.status_code == 400, f"the form post answered {response.status_code}"
    assert message in html.unescape(response.data.decode()), "the error page does not show the refusal"
    assert b"shown only now:" not in response.data
    assert env.principals(name="Created Advertiser") == []
    (row,) = env.audit_rows("AdminUI.create_principal", method="POST")
    assert not row.success


@then("the original advertiser credential is unchanged")
def unchanged(ctx):
    assert ctx["env"].token_hash("buyer") == ctx["original_token_hash"]


@then("the advertiser post creates neither a row nor an audit success")
def requires_login(ctx):
    assert ctx["env"].principals(name="Created Advertiser") == []
    assert ctx["env"].audit_rows("AdminUI.create_principal", method="POST") == []


@then("the advertiser form exposes the shared ID rule")
def form_rule(ctx):
    from src.admin.blueprints.principals import ADVERTISER_ID_MAX_LENGTH, ADVERTISER_ID_PATTERN

    (field,) = re.findall(r'<input[^>]*\bid="principal_id"[^>]*>', _require_admin_page(ctx).data.decode())
    assert f'maxlength="{ADVERTISER_ID_MAX_LENGTH}"' in field
    assert f'pattern="{ADVERTISER_ID_PATTERN}"' in field


@given("an unauthenticated product request has written an audit row")
def seed_anonymous_audit(ctx):
    ctx["audit_principal_id"] = ctx["env"].unauthenticated_product_audit_principal()


@when("the advertiser form submits that audit principal ID")
def submit_audit_principal_id(ctx):
    ctx["admin_page"] = ctx["env"].post_create(principal_id=ctx["audit_principal_id"])


@then("the advertiser create is refused as a reserved audit identity")
def audit_principal_is_reserved(ctx):
    refused(ctx, "create", f"Advertiser ID '{ctx['audit_principal_id']}' is reserved")


@given(parsers.parse('advertiser "{principal_id}" has saved mock simulation settings'))
def save_mock_simulation(ctx, principal_id):
    env = ctx["env"]
    ctx["mock_simulation"] = {"enabled": True, "mode": "async"}
    config = env.admin_request(env.tenant_id, "get", f"api/principal/{principal_id}/config")
    assert config.status_code == 200
    mappings = config.get_json()["platform_mappings"]
    mappings["mock"]["hitl_config"] = ctx["mock_simulation"]
    response = env.admin_request(
        env.tenant_id,
        "post",
        f"principal/{principal_id}/update_mappings",
        json={"platform_mappings": mappings},
    )
    assert response.status_code == 200
    (saved,) = [row for row in env.principals() if row.principal_id == principal_id]
    assert saved.platform_mappings["mock"]["hitl_config"] == ctx["mock_simulation"]


@then("the advertiser retains its mock simulation settings")
def preserved_mock_simulation(ctx):
    assert _require_admin_page(ctx).status_code == 302
    (row,) = ctx["env"].principals(name="Replacement")
    assert row.platform_mappings["mock"]["hitl_config"] == ctx["mock_simulation"]
