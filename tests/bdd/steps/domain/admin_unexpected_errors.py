"""BDD step definitions for BR-ADMIN-UNEXPECTED-ERRORS.

The fault is the database's own, installed by ``AdminAccountEnv.fail_writes_of``: a trigger
that refuses one row's write with :data:`_FAULT_TEXT`. The routes are driven through
``AdminAccountEnv`` on both admin transports, and the answer the error handler gives is
graded on the response itself; the trigger's own counter shows it was this fault.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from bs4 import BeautifulSoup
from pytest_bdd import given, parsers, then, when

from src.core.operator_errors import DB_ERROR_OPERATOR_MESSAGE, GENERIC_OPERATOR_MESSAGE, logged_failure_pattern
from tests.bdd.steps.domain.admin_accounts import (
    _answer_text,
    _datatable_to_form,
    _env,
    _json_error,
    _require_admin_page,
)

# What the database says when it refuses the write: plainly internal, so its appearance
# anywhere in an answer is a leak. str() of the driver's error carries it, with the driver's
# class name and the failing statement beside it.
_FAULT_TEXT = "BDD admin fault: postgres://admin:s3cr3t-admin-fault@10.0.0.9:5432/prod_shadow"
_DRIVER_TEXT = "psycopg2"


def _assert_json_error_is_logged_failure(ctx: dict, context: str) -> None:
    """The JSON ``error`` is exactly what ``safe_error_message`` answers for *context*, with a reference."""
    error = _json_error(ctx)
    assert isinstance(error, str) and logged_failure_pattern(context).fullmatch(error), (
        f"Expected {context!r} with a reference, got {error!r}"
    )


@given(parsers.parse('the database refuses to store an account named "{name}"'))
def given_database_refuses_account_named(ctx: dict, name: str) -> None:
    _env(ctx).fail_writes_of("accounts", column="name", value=name, message=_FAULT_TEXT)


@given(parsers.parse('the database refuses to change account "{name}"'))
def given_database_refuses_account_change(ctx: dict, name: str) -> None:
    account_id = ctx[f"account_id:{name}"]
    _env(ctx).fail_writes_of("accounts", column="account_id", value=account_id, message=_FAULT_TEXT)


@when("the operator submits the create account form from the create account page with:")
def when_submit_create_account_from_page(ctx: dict, datatable: list) -> None:
    ctx["admin_page"] = _env(ctx).submit_create_account(_datatable_to_form(datatable), from_create_page=True)


@when("the operator submits the create account form with no page to go back to, with:")
def when_submit_create_account_without_page(ctx: dict, datatable: list) -> None:
    ctx["admin_page"] = _env(ctx).submit_create_account(_datatable_to_form(datatable), from_create_page=False)


@then("the page is the error page")
def then_page_is_error_page(ctx: dict) -> None:
    response = _require_admin_page(ctx)
    content_type = response.headers.get("content-type", "")
    assert content_type.startswith("text/html"), f"Expected the HTML error page, got {content_type!r}"
    assert "Go Home" in _answer_text(ctx), "The page is not error.html (it has no way home)"


@then("the page shows a database error with a reference")
def then_page_shows_database_error(ctx: dict) -> None:
    page = _answer_text(ctx)
    assert logged_failure_pattern(DB_ERROR_OPERATOR_MESSAGE).search(page), (
        f"The page does not show {DB_ERROR_OPERATOR_MESSAGE!r} with a reference: {page[:2000]!r}"
    )


@then("the JSON error is a database error with a reference")
def then_json_error_is_database_error(ctx: dict) -> None:
    _assert_json_error_is_logged_failure(ctx, DB_ERROR_OPERATOR_MESSAGE)


@then("the answer does not carry the database fault's text")
def then_answer_does_not_carry_fault(ctx: dict) -> None:
    answer = _answer_text(ctx)
    assert _FAULT_TEXT not in answer, "The answer carries the database's own error text"
    assert _DRIVER_TEXT not in answer, "The answer carries the database driver's error"


@then("the database refused the write once")
def then_database_refused_once(ctx: dict) -> None:
    raised = _env(ctx).database_faults_raised()
    assert raised == 1, f"The injected fault refused {raised} writes; the route did not fail on it"


@then(parsers.parse('the database contains no account named "{name}"'))
def then_no_account_named(ctx: dict, name: str) -> None:
    assert _env(ctx).get_account_from_db(name=name) is None, f"An account named {name!r} was stored"


# ── API callers, the business-rules fetch, sync jobs ────────────────────────


def _other_tenant_id(ctx: dict) -> str:
    return ctx["admin_other_tenant_id"]


@given("another tenant of this seller")
def given_another_tenant(ctx: dict) -> None:
    ctx["admin_other_tenant_id"] = _env(ctx).seed_tenant()


@given("another tenant of this seller, onboarded to Google Ad Manager")
def given_another_gam_tenant(ctx: dict) -> None:
    ctx["admin_other_tenant_id"] = _env(ctx).seed_tenant(gam=True)


@given("another tenant of this seller, with no ad server chosen")
def given_another_tenant_without_ad_server(ctx: dict) -> None:
    ctx["admin_other_tenant_id"] = _env(ctx).seed_tenant(adapter_type=None)


@given(parsers.parse('another tenant of this seller, whose record names the "{adapter_type}" ad server'))
def given_another_tenant_naming_ad_server(ctx: dict, adapter_type: str) -> None:
    ctx["admin_other_tenant_id"] = _env(ctx).seed_tenant(adapter_type=adapter_type)


def script_accept(accept: str) -> str | None:
    """The ``Accept`` a scenario's "sending Accept" names: ``(none)`` sends no ``Accept`` at all."""
    return None if accept == "(none)" else accept


@when(parsers.parse('a script starts that tenant\'s inventory sync with no body, sending Accept "{accept}"'))
def when_script_starts_inventory_sync(ctx: dict, accept: str) -> None:
    ctx["admin_page"] = _env(ctx).start_inventory_sync_as_script(_other_tenant_id(ctx), script_accept(accept))


@given(parsers.parse("the AI provider answers the connection test with HTTP {status:d}"))
def given_ai_provider_answers_with_status(ctx: dict, status: int) -> None:
    ctx["admin_ai_api_key"] = _env(ctx).script_ai_connection_test({"fail_status": status})


@given("the AI provider answers the connection test only after the test stops waiting")
def given_ai_provider_answers_too_late(ctx: dict) -> None:
    from src.admin.blueprints.settings import AI_CONNECTION_TEST_TIMEOUT_SECONDS

    entry = {"delay_seconds": AI_CONNECTION_TEST_TIMEOUT_SECONDS + 1, "output": {"word": "late"}}
    ctx["admin_ai_api_key"] = _env(ctx).script_ai_connection_test(entry)


@when("the settings page tests the AI connection with that key")
def when_test_ai_connection_with_scripted_key(ctx: dict) -> None:
    body = {"provider": "gemini", "api_key": ctx["admin_ai_api_key"]}
    ctx["admin_page"] = _env(ctx).post_ai_connection_test(body)


@given("the database refuses to change that tenant")
def given_database_refuses_tenant_change(ctx: dict) -> None:
    _env(ctx).fail_writes_of("tenants", column="tenant_id", value=_other_tenant_id(ctx), message=_FAULT_TEXT)


@given(parsers.parse('the database refuses to store the order name template "{template}"'))
def given_database_refuses_order_name_template(ctx: dict, template: str) -> None:
    _env(ctx).fail_writes_of("tenants", column="order_name_template", value=template, message=_FAULT_TEXT)


@given("the database refuses to mark that tenant's sync jobs running")
def given_database_refuses_running_sync_jobs(ctx: dict) -> None:
    where = {"tenant_id": _other_tenant_id(ctx), "status": "running"}
    _env(ctx).fail_writes_of_rows("sync_jobs", where=where, message=_FAULT_TEXT)


@when("a script deletes that tenant through the tenant management API, accepting any format")
def when_script_deletes_tenant(ctx: dict) -> None:
    ctx["admin_page"] = _env(ctx).delete_tenant_by_management_api(_other_tenant_id(ctx))


@when("the settings page posts the business rules form by fetch with:")
def when_settings_page_posts_business_rules(ctx: dict, datatable: list) -> None:
    ctx["admin_page"] = _env(ctx).post_business_rules_by_fetch(_datatable_to_form(datatable))


@when("the sync API is asked to sync that tenant's inventory")
def when_sync_api_syncs_inventory(ctx: dict) -> None:
    body = {"sync_type": "inventory", "force": True}
    ctx["admin_page"] = _env(ctx).trigger_sync_by_api(_other_tenant_id(ctx), body)


@then("the JSON error is that tenant's inventory sync failure with a reference")
def then_json_error_is_sync_failure(ctx: dict) -> None:
    # The context recording_job_failure's caller names (GAMSyncManager.inventory).
    _assert_json_error_is_logged_failure(ctx, f"Inventory sync failed for tenant {_other_tenant_id(ctx)}")


@then("the sync API reports the answered sync job as failed, with the answered error")
def then_sync_job_recorded_failed(ctx: dict) -> None:
    answer = _require_admin_page(ctx).get_json()
    job = _env(ctx).sync_job_by_api(answer["sync_id"])
    assert job["status"] == "failed", f"The job is {job['status']!r}, so the failure was not recorded"
    assert job.get("error") == answer["error"], f"The job stores {job.get('error')!r}, not {answer['error']!r}"


@given("that tenant's inventory sync has been running for two hours with no progress")
def given_other_tenant_sync_stale(ctx: dict) -> None:
    tenant_id = _other_tenant_id(ctx)
    ctx["admin_running_sync_id"] = f"sync_stale_{tenant_id}"
    started_at = datetime.now(UTC) - timedelta(hours=2)
    _env(ctx).seed_running_inventory_sync(
        ctx["admin_running_sync_id"], tenant_id=tenant_id, started_at=started_at, progress=None
    )


def _tenant_named(ctx: dict, whose: str) -> str:
    """The id of "that tenant" (the scenario's other tenant), or of a further tenant, stored on first use."""
    if whose == "that tenant":
        return _other_tenant_id(ctx)
    if "admin_further_tenant_id" not in ctx:
        ctx["admin_further_tenant_id"] = _env(ctx).seed_tenant()
    return ctx["admin_further_tenant_id"]


@given(
    parsers.re(
        r"(?P<whose>that tenant|a further tenant)'s inventory sync started three hours ago and "
        r"(?P<reported>last reported progress two hours ago|reported progress just now)"
    )
)
def given_tenant_sync_started_and_reported(ctx: dict, whose: str, reported: str) -> None:
    env, tenant_id = _env(ctx), _tenant_named(ctx, whose)
    sync_id = f"sync_reported_{tenant_id}"
    if whose == "that tenant":
        ctx["admin_running_sync_id"] = sync_id
    if reported == "reported progress just now":
        env.seed_running_job(sync_id, tenant_id=tenant_id, started=timedelta(hours=3))
        env.report_sync_progress(sync_id)
    else:
        env.seed_running_job(sync_id, tenant_id=tenant_id, started=timedelta(hours=3), last_write=timedelta(hours=2))


@given(
    parsers.re(
        r'(?P<whose>that tenant|a further tenant) has an "(?P<sync_type>[a-z_]+)" job left running two hours ago'
    )
)
def given_tenant_job_left_running(ctx: dict, whose: str, sync_type: str) -> None:
    tenant_id = _tenant_named(ctx, whose)
    sync_id = ctx[f"admin_left_running_id:{tenant_id}:{sync_type}"] = f"{sync_type}_left_{tenant_id}"
    _env(ctx).seed_running_job(sync_id, sync_type, tenant_id=tenant_id, started=timedelta(hours=2))


def _reported_by_sync_api(ctx: dict, sync_id: str) -> tuple[str, str | None]:
    """The (status, error) the sync API reports for the job *sync_id*."""
    job = _env(ctx).sync_job_by_api(sync_id)
    return job["status"], job.get("error")


def _left_running_reported(ctx: dict, whose: str, sync_type: str) -> tuple[str, str | None]:
    """The (status, error) the sync API reports for the *sync_type* job that tenant was left with."""
    return _reported_by_sync_api(ctx, ctx[f"admin_left_running_id:{_tenant_named(ctx, whose)}:{sync_type}"])


@then(
    parsers.re(
        r"the sync API reports (?P<whose>that tenant|the further tenant)'s "
        r'"(?P<sync_type>[a-z_]+)" job as failed with "(?P<error>.+)"'
    )
)
def then_job_left_running_recorded_failed(ctx: dict, whose: str, sync_type: str, error: str) -> None:
    reported = _left_running_reported(ctx, whose, sync_type)
    assert reported == ("failed", error), f"Expected the {sync_type} job failed with {error!r}, got {reported!r}"


@then(
    parsers.re(
        r"the sync API reports (?P<whose>that tenant|the further tenant)'s "
        r'"(?P<sync_type>[a-z_]+)" job as still running'
    )
)
def then_job_left_running_still_running(ctx: dict, whose: str, sync_type: str) -> None:
    reported = _left_running_reported(ctx, whose, sync_type)
    assert reported == ("running", None), f"Expected the {sync_type} job still running, got {reported!r}"


@when("the operator opens that tenant's settings page")
def when_operator_opens_other_tenant_settings(ctx: dict) -> None:
    ctx["admin_page"] = _env(ctx).open_page(f"/tenant/{_other_tenant_id(ctx)}/settings")


#: What the settings page shows for each state: (the Full Reset button is disabled, the page resumes the sync).
_SYNC_STATE_SHOWN = {"ready to start": (False, False), "in progress": (True, True)}


@then(parsers.parse('the settings page shows that tenant\'s inventory sync as "{state}"'))
def then_settings_page_shows_sync_state(ctx: dict, state: str) -> None:
    page = _require_admin_page(ctx)
    full_reset = BeautifulSoup(page.data, "html.parser").select_one("button[onclick=\"syncGAMInventory('full')\"]")
    assert full_reset is not None, "The settings page has no Full Reset button"
    shown = (full_reset.has_attr("disabled"), ctx["admin_running_sync_id"].encode() in page.data)
    assert shown == _SYNC_STATE_SHOWN[state], f"Expected the sync {state}: {_SYNC_STATE_SHOWN[state]!r}, got {shown!r}"


@then("the JSON response names that tenant's running sync as the one reset")
def then_json_names_reset_sync(ctx: dict) -> None:
    reset = _require_admin_page(ctx).get_json().get("reset_sync_id")
    assert reset == ctx["admin_running_sync_id"], f"Expected {ctx['admin_running_sync_id']!r} reset, got {reset!r}"


@then(parsers.parse('the sync API reports that tenant\'s running sync as failed with "{error}"'))
def then_running_sync_recorded_failed(ctx: dict, error: str) -> None:
    reported = _reported_by_sync_api(ctx, ctx["admin_running_sync_id"])
    assert reported == ("failed", error), f"Expected the job failed with {error!r}, got {reported!r}"


@then("the sync API reports the started sync as failed with a reference")
def then_started_sync_recorded_failed(ctx: dict) -> None:
    sync_id = _require_admin_page(ctx).get_json()["sync_id"]
    assert sync_id != ctx["admin_running_sync_id"], f"The answer names the stale sync {sync_id!r}, not a new one"
    job = _env(ctx).wait_for_sync_to_finish(sync_id)
    assert job["status"] == "failed", f"Expected the started sync failed, got {job['status']!r}"
    error = job.get("error")
    context = f"Inventory sync {sync_id} failed"
    assert isinstance(error, str) and logged_failure_pattern(context).fullmatch(error), (
        f"Expected {context!r} with a reference, got {error!r}"
    )


@when(parsers.parse('the settings page tests the AI connection with the JSON body "{body}"'))
def when_test_ai_connection_with_body(ctx: dict, body: str) -> None:
    ctx["admin_page"] = _env(ctx).post_ai_connection_test(json.loads(body))


@then("the JSON error is an unexpected error with a reference")
def then_json_error_is_unexpected_error(ctx: dict) -> None:
    _assert_json_error_is_logged_failure(ctx, GENERIC_OPERATOR_MESSAGE)


# ── The audit row of a failed action, as the activity feed shows it ─────────


def _assert_failed_activity(ctx: dict, action: str, message: str) -> None:
    activities = _require_admin_page(ctx).get_json()["activities"]
    failed = [a for a in activities if a["operation"].endswith(action) and not a["success"]]
    assert len(failed) == 1, f"Expected one failed {action} activity, got {failed!r}"
    assert failed[0]["full_details"].get("error_details") == message, (
        f"Expected the audit row to record {message!r}, got {failed[0]['full_details']!r}"
    )


@when("the operator reads the tenant's recent activity")
def when_read_recent_activity(ctx: dict) -> None:
    ctx["admin_page"] = _env(ctx).get_recent_activities()


@then("the activity feed shows the create account action as failed with the fixed audit text")
def then_feed_shows_failed_action(ctx: dict) -> None:
    from src.admin.utils.audit_decorator import _RAISED_MESSAGE

    _assert_failed_activity(ctx, "create_account", _RAISED_MESSAGE)


@when(parsers.parse('the settings page detects this tenant\'s GAM network with the refresh token "{token}"'))
def when_detect_own_gam_network(ctx: dict, token: str) -> None:
    env = _env(ctx)
    ctx["admin_page"] = env.detect_gam_network(env.tenant_id, token)


@then(parsers.parse('the activity feed shows the "{action}" action as failed with the "{refusal}" refusal\'s message'))
def then_feed_shows_refusal_message(ctx: dict, action: str, refusal: str) -> None:
    from tests.helpers.operator_refusals import operator_refusal_classes

    message = operator_refusal_classes()[refusal].MESSAGE
    _assert_failed_activity(ctx, action, message)


@then("the activity feed does not carry the database fault's text")
def then_feed_does_not_carry_fault(ctx: dict) -> None:
    feed = json.dumps(_require_admin_page(ctx).get_json())
    assert _FAULT_TEXT not in feed, "The activity feed carries the database's own error text"
    assert _DRIVER_TEXT not in feed, "The activity feed carries the database driver's error"
