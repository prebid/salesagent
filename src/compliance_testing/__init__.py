"""The sandbox-only ``comply_test_controller`` tool, as a package production images do not carry.

AdCP ``docs/building/by-layer/L3/comply-test-controller.mdx`` (Sandbox gating): sellers
"MUST NOT expose ``comply_test_controller`` on production deployments -- to anyone, on any
surface", and "The canonical pattern is two deployments: one production (no controller
wired), one sandbox/staging". This package is the controller, and two locks keep it off
production:

1. **Build time.** The Dockerfile drops this directory unless the image is built with
   ``INCLUDE_COMPLY_TEST_CONTROLLER=true``. The default image has no code to import.
2. **Run time.** :func:`src.core.tools.registry._install_compliance_testing` is the ONE place
   that imports this package, and only when ``ADCP_COMPLY_TEST_CONTROLLER`` is set (refused
   outright on a production deployment). With either lock closed the registry has no row,
   so MCP ``tools/list``, the A2A card's ``skills[]`` and ``get_adcp_capabilities`` carry
   nothing, and a call by name gets the transport's ordinary unknown-tool error.

No module outside this package imports it except that hook
(``.ast-grep/rules/compliance-testing-imported-only-by-its-install-hook.yml``).

The controller protocol is the ``adcp`` SDK's: its dispatcher validates and routes each
request (:mod:`src.compliance_testing.sdk`) to this seller's ``TestControllerStore``
(:mod:`src.compliance_testing.store`), after this seller's per-request sandbox gate
(:mod:`src.compliance_testing.controller`). A scenario the store does not override answers
``UNKNOWN_SCENARIO``, which the spec makes a coverage gap rather than a failure.
"""

from src.compliance_testing.controller import SCENARIOS, _comply_test_controller_impl
from src.compliance_testing.schemas import ComplyTestControllerRequest

TOOL_NAME = "comply_test_controller"

__all__ = ["SCENARIOS", "TOOL_NAME", "ComplyTestControllerRequest", "_comply_test_controller_impl"]

from src.compliance_testing.sandbox_directives import controller_get_products_impl as controller_get_products_impl
from src.compliance_testing.scenarios.creative_formats import (
    controller_list_formats_impl as controller_list_formats_impl,
)
