"""Exercise the request and response validator against the installed SDK's schemas."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from tests.factories.format import FormatFactory, FormatIdFactory
from tests.factories.request import OMIT, CreateMediaBuyRequestFactory, GetProductsRequestFactory, PackageRequestFactory
from tests.helpers.adcp_factories import create_test_product
from tests.helpers.adcp_schema_validator import AdCPSchemaValidator, SchemaValidationError

from ._compliance_report import ComplianceReportBase


class AdCPComplianceReport(ComplianceReportBase):
    """Record each check without intercepting failures or changing their traceback."""

    title = "AdCP SCHEMA COMPLIANCE SUMMARY"

    @contextmanager
    def check(self, operation: str, result_type: str) -> Iterator[None]:
        result = {"operation": operation, "type": result_type, "status": "fail", "details": ""}
        self.results.append(result)
        try:
            yield
            result["status"] = "pass"
            self.passed += 1
        except SchemaValidationError as error:
            result["details"] = "; ".join(error.validation_errors)
            raise
        finally:
            if result["status"] == "fail":
                self.failed += 1


@pytest.fixture(scope="module")
def compliance_report() -> Iterator[AdCPComplianceReport]:
    """Save the results of the actual checks, independent of test order."""
    report = AdCPComplianceReport()
    yield report
    report.print_summary()
    path = Path(__file__).parent / "schemas" / "compliance_report.json"
    path.parent.mkdir(exist_ok=True)
    report.save_report(path)


@pytest.fixture
async def schema_validator():
    async with AdCPSchemaValidator() as validator:
        yield validator


@pytest.mark.asyncio
class TestAdCPSchemaCompliance:
    @pytest.mark.parametrize(
        "task",
        [
            "get-products",
            "list-creative-formats",
            "create-media-buy",
            "sync-creatives",
            "update-media-buy",
            "get-media-buy-delivery",
        ],
    )
    async def test_schema_availability(self, schema_validator, compliance_report, task):
        for kind in ("request", "response"):
            with compliance_report.check(task, kind):
                ref = await schema_validator._find_schema_ref_for_task(task, kind)
                assert ref, f"Missing {kind} schema for {task}"
                await schema_validator.get_schema(ref)

    @pytest.mark.parametrize(
        "overrides",
        [
            {"buying_mode": "wholesale", "brief": OMIT},
            {"brief": "display advertising"},
            {"brief": "video ads"},
            {"filters": {"format_kinds": ["video_hosted"]}},
        ],
    )
    async def test_get_products_request(self, schema_validator, compliance_report, overrides):
        with compliance_report.check("get-products", f"request {overrides.get('buying_mode', 'brief')}"):
            await schema_validator.validate_request("get-products", GetProductsRequestFactory.payload(**overrides))

    @pytest.mark.parametrize("empty", [True, False])
    async def test_get_products_response(self, schema_validator, compliance_report, empty):
        with compliance_report.check("get-products", f"response empty={empty}"):
            products = [] if empty else [create_test_product().model_dump(mode="json", exclude_none=True)]
            await schema_validator.validate_response(
                "get-products", {"status": "completed", "cache_scope": "public", "products": products}
            )

    @pytest.mark.parametrize(
        "targeting",
        [
            OMIT,
            {"geo_countries": ["US", "CA"]},
            {"device_type": ["mobile", "desktop"]},
            {"language": ["en"]},
            {"geo_countries_exclude": ["CA"]},
            {"device_type_exclude": ["tablet"]},
        ],
    )
    async def test_create_media_buy_compliance(self, schema_validator, compliance_report, targeting):
        with compliance_report.check("create-media-buy", "request" if targeting is OMIT else f"targeting {targeting}"):
            package = PackageRequestFactory.payload(targeting_overlay=targeting)
            await schema_validator.validate_request(
                "create-media-buy", CreateMediaBuyRequestFactory.payload(packages=[package])
            )

    @pytest.mark.parametrize("format_id", ["display_300x250", "video_30s", "native_sponsored", "audio_15s"])
    async def test_format_compliance(self, schema_validator, compliance_report, format_id):
        with compliance_report.check("list-creative-formats", format_id):
            fmt = FormatFactory.build(format_id=FormatIdFactory.build(id=format_id))
            await schema_validator.validate_response(
                "list-creative-formats",
                {"status": "completed", "formats": [fmt.model_dump(mode="json", exclude_none=True)]},
            )

    @pytest.mark.parametrize("field,bad_value", [("packages", "not-an-array"), ("start_time", 123), ("brand", False)])
    async def test_error_response_compliance(self, schema_validator, compliance_report, field, bad_value):
        with compliance_report.check("error-handling", field):
            request = CreateMediaBuyRequestFactory.payload()
            request[field] = bad_value
            with pytest.raises(SchemaValidationError):
                await schema_validator.validate_request("create-media-buy", request)

    @pytest.mark.parametrize("field", ["account", "brand", "end_time"])
    async def test_required_fields_compliance(self, schema_validator, compliance_report, field):
        with compliance_report.check("required-fields", field):
            request = CreateMediaBuyRequestFactory.payload()
            del request[field]
            with pytest.raises(SchemaValidationError) as exc:
                await schema_validator.validate_request("create-media-buy", request)
            assert any(field in error for error in exc.value.validation_errors)
