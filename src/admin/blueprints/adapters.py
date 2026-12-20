"""Adapters management blueprint."""

import logging
from contextlib import AbstractContextManager

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from pydantic import ValidationError
from sqlalchemy.orm import attributes

from src.adapters.base import AdapterSettings
from src.admin.form_validation import form_number, required_values
from src.admin.utils import require_tenant_access
from src.admin.utils.audit_decorator import log_admin_action
from src.core.adapter_factory import edited_settings
from src.core.database.database_session import get_db_session
from src.core.database.models import AdapterConfig, UserRole
from src.core.database.repositories.adapter_config import AdapterConfigRepository, TenantNotConfiguredError
from src.core.database.repositories.product import ProductRepository
from src.core.operator_errors import UNNAMED_ERROR_SENTENCE, FormIssue, InvalidFormInput

logger = logging.getLogger(__name__)

# Create blueprint
adapters_bp = Blueprint("adapters", __name__)


@adapters_bp.route("/adapters/mock/config/<tenant_id>/<product_id>", methods=["GET", "POST"])
@require_tenant_access()
def mock_config(tenant_id, product_id, **kwargs):
    """Configure mock adapter settings for a product."""
    with get_db_session() as session:
        products = ProductRepository(session, tenant_id)
        product = products.require(products.get_by_id, product_id)

        if request.method == "POST":
            # A value the form refuses raises InvalidFormInput, which the admin error handler
            # answers on this page; the session closes without a commit, so nothing is stored.
            config = product.implementation_config or {}

            form = request.form

            # Traffic simulation (with validation)
            config["daily_impressions"] = form_number(
                int, "daily_impressions", form.get("daily_impressions", 100000), 0
            )
            config["fill_rate"] = form_number(float, "fill_rate", form.get("fill_rate", 85.0), 0.0, 100.0)
            config["ctr"] = form_number(float, "ctr", form.get("ctr", 0.5), 0.0, 100.0)
            config["viewability_rate"] = form_number(
                float, "viewability_rate", form.get("viewability_rate", 70.0), 0.0, 100.0
            )

            # Performance simulation (with validation)
            config["latency_ms"] = form_number(int, "latency_ms", form.get("latency_ms", 50), 0, 60000)
            config["error_rate"] = form_number(float, "error_rate", form.get("error_rate", 0.1), 0.0, 100.0)

            # Test scenarios (validated choices)
            test_mode = request.form.get("test_mode", "normal")
            valid_modes = ["normal", "high_demand", "degraded", "outage"]
            if test_mode not in valid_modes:
                raise InvalidFormInput(FormIssue("test_mode", f"test_mode must be one of {', '.join(valid_modes)}"))
            config["test_mode"] = test_mode
            config["price_variance"] = form_number(
                float, "price_variance", form.get("price_variance", 10.0), 0.0, 100.0
            )
            config["seasonal_factor"] = form_number(
                float, "seasonal_factor", form.get("seasonal_factor", 1.0), 0.1, 10.0
            )

            # Delivery simulation (with validation)
            config["delivery_simulation"] = {
                "enabled": "delivery_simulation_enabled" in form,
                "time_acceleration": form_number(
                    int, "time_acceleration", form.get("time_acceleration", 3600), 1, 86400
                ),
                "update_interval_seconds": form_number(
                    float, "update_interval_seconds", form.get("update_interval_seconds", 1.0), 0.1, 60.0
                ),
            }

            # Note: Creative formats are managed in product.format_ids (via add/edit product page)
            # NOT in implementation_config - removing format handling to avoid duplication

            # Debug settings (boolean - safe)
            config["verbose_logging"] = "verbose_logging" in request.form
            config["predictable_ids"] = "predictable_ids" in request.form

            product.implementation_config = config
            attributes.flag_modified(product, "implementation_config")
            session.commit()

            flash("Mock adapter configuration saved successfully!", "success")
            return redirect(url_for("adapters.mock_config", tenant_id=tenant_id, product_id=product_id))

        # GET request - render template with product config
        config = product.implementation_config or {}

        return render_template(
            "adapters/mock_product_config.html",
            tenant_id=tenant_id,
            product=product,
            config=config,
        )


@adapters_bp.route("/api/tenant/<tenant_id>/adapter-config", methods=["POST"])
@log_admin_action("update_adapter_config", audit_fields=("adapter_type",))
@require_tenant_access(role=UserRole.ADMIN)
def save_adapter_config(tenant_id, **kwargs):
    """Save adapter settings, validated by the adapter's own ``Settings``.

    The posted ``config`` is merged into the tenant's stored settings, field by field, so a
    setting the request does not name (the mock's ``test_behavior``) is kept. Choosing another
    adapter starts that adapter's settings afresh.

    Request body:
    {
        "adapter_type": "mock" | "google_ad_manager",
        "config": { ... adapter-specific settings ... }
    }
    """
    # get_json, not json_object_body: a body that is not JSON is refused by Flask (415).
    data = request.get_json()
    if not isinstance(data, dict):
        data = {}
    [adapter_type] = required_values(data, "adapter_type")
    config_data = data.get("config", {})
    if not isinstance(config_data, dict):
        config_data = {}

    with get_db_session() as session:
        repo = AdapterConfigRepository(session, tenant_id)
        with chosen_settings(repo.choose_adapter(adapter_type)) as settings:
            if unknown := [field for field in config_data if field not in type(settings).model_fields]:
                raise InvalidFormInput(
                    *(FormIssue("config", f"config.{field}: {UNNAMED_ERROR_SENTENCE}") for field in unknown)
                )
            try:
                for field, value in config_data.items():
                    setattr(settings, field, value)
            except ValidationError as e:
                # Locations and fixed sentences only: pydantic's own text echoes the submitted
                # values, which can be credentials.
                raise InvalidFormInput(*FormIssue.from_validation_error("config", e, config_data)) from e
        session.commit()
        logger.info(f"Saved adapter config for tenant {tenant_id}: {adapter_type}")

    return jsonify({"success": True, "adapter_type": adapter_type})


def chosen_settings(adapter_config: AdapterConfig) -> AbstractContextManager[AdapterSettings]:
    """The settings of the adapter the operator chose, to change (``edited_settings``); a choice
    naming no ad server is refused.

    Raises:
        InvalidFormInput: The chosen ``adapter_type`` names no adapter this seller runs.
    """
    try:
        return edited_settings(adapter_config)
    except TenantNotConfiguredError as e:
        raise InvalidFormInput(FormIssue("adapter_type", "adapter_type: names no ad server this seller runs")) from e
