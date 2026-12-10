"""Real planner/simulator collaborators with external LLM and HTTP observations."""

import json
import os
from unittest.mock import patch

from tests.e2e.scripted_llm_origin_service import _gemini_answer
from tests.harness._base import BareIntegrationEnv
from tests.harness._mixins import LocalOriginMixin


class SandboxBuyEnv(LocalOriginMixin, BareIntegrationEnv):
    """Real planner, simulator, PostgreSQL and the Google client contact an observable test origin."""

    def _enter_pre(self) -> None:
        super()._enter_pre()
        endpoint = patch.dict(os.environ, {"GOOGLE_GEMINI_BASE_URL": self.origin.base_url})
        endpoint.start()
        self._guard("Gemini endpoint", endpoint.stop)
        self.origin.respond_with(body=json.dumps(_gemini_answer({"name": "External naming control"}, {})).encode())

    def recorded_buy(self, simulator, placement):
        """Read and later remove only this test's actual simulator order."""
        self._guard("owned simulator record", lambda: simulator._media_buys.pop(placement.order_id, None))
        return simulator._media_buys[placement.order_id]
