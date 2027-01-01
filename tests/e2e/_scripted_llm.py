"""Test-side client for the compose ``scripted-llm`` service (``scripted_llm_origin_service``).

The live e2e server calls the scripted origin for its LLM answers (``GOOGLE_GEMINI_BASE_URL``
in ``docker-compose.e2e.yml``); the test process programs those answers here, over the
origin's plain-HTTP control plane, by the API key the seller's configuration carries.

In-network the origin is the compose service name. ``SCRIPTED_LLM_ORIGIN`` overrides it for a
runner outside the compose network that reaches the service on a published port.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, NamedTuple
from unittest.mock import patch

import httpx

from tests.e2e.scripted_llm_origin_service import SCRIPT_CONTROL_PREFIX, prompt_carries, run_scripted_llm_origin

_CONTROL_TIMEOUT_SECONDS = 10.0

#: The platform's own Gemini key on every e2e server (``GEMINI_API_KEY`` in
#: ``docker-compose.e2e.yml``). Fixed, so a scenario that declares "the platform has an AI
#: credential of its own" can script it like a seller's key; unscripted, the origin refuses it.
E2E_PLATFORM_AI_KEY = "e2e-platform-gemini-key"


def scripted_llm_origin() -> str:
    """Where the TEST reaches the origin's control plane."""
    return os.environ.get("SCRIPTED_LLM_ORIGIN", "http://scripted-llm:8080")


def install_script(api_key: str, *, origin: str | None = None, **entries: dict) -> None:
    """Script the answers the origin gives a call carrying ``api_key``, one entry per question.

    ``entries`` is ``ranking=``, ``policy=``, ``naming=``, ``connection_test=`` and/or ``review=``,
    each an entry as the service module documents it. *origin* is the origin to script, the compose
    service (:func:`scripted_llm_origin`) by default. Raises when the origin does not accept the
    script: a script that silently failed to install would surface as a catalog-order
    mismatch, blaming production.
    """
    url = f"{origin or scripted_llm_origin()}{SCRIPT_CONTROL_PREFIX}{api_key}"
    try:
        response = httpx.put(url, json=entries, timeout=_CONTROL_TIMEOUT_SECONDS)
    except httpx.HTTPError as exc:
        raise RuntimeError(f"scripted-llm control PUT {url} failed: {exc!r}") from exc
    if response.status_code != 200:
        raise RuntimeError(f"scripted-llm control PUT {url} answered {response.status_code}: {response.text}")


#: The reason a scripted review answer gives (:func:`scripted_review`). A verdict that carries
#: it was reached by production's review agent on the scripted answer.
SCRIPTED_REVIEW_REASON = "Scripted review answer"


def scripted_review(decision: str, confidence: str) -> dict[str, Any]:
    """A ``review`` script entry: the review model answers *decision* with *confidence*."""
    return {"output": {"decision": decision, "reason": SCRIPTED_REVIEW_REASON, "confidence": confidence}}


@contextmanager
def in_process_scripted_llm() -> Iterator[str]:
    """Run a scripted origin in this process and point the Gemini client at it; yields the origin's URL.

    The in-process leg of a scenario whose model answer is scripted. Production builds its real
    Gemini model, and ``google-genai`` reads ``GOOGLE_GEMINI_BASE_URL`` when that model's client is
    made, so the call reaches this origin for as long as the context is open. Nothing in
    ``src/`` is replaced. Over e2e the compose ``scripted-llm`` service plays this part.
    """
    with run_scripted_llm_origin(host="127.0.0.1", port=0) as origin:
        with patch.dict(os.environ, {"GOOGLE_GEMINI_BASE_URL": origin}):
            yield origin


class ScriptedFailure(NamedTuple):
    """One way the seller's model fails, declared once for both legs.

    ``entry`` is what the scripted origin answers over e2e; ``exception`` builds what the
    vendor client raises when the origin answers ``entry``, and :meth:`model` raises it
    in-process.
    """

    entry: dict[str, Any]
    exception: Callable[[], Exception]

    def model(self) -> Any:
        """A pydantic-ai model whose every call raises :attr:`exception`, for the in-process leg.

        Production runs its real agent on it, so ``run_agent`` classifies the failure
        in-process exactly as it does over e2e, where the vendor client raises it.
        """
        from pydantic_ai.models.function import FunctionModel

        def _fail(messages: Any, info: Any) -> Any:
            raise self.exception()

        return FunctionModel(_fail)


def scripted_answer_model(arguments: dict[str, Any], require_text: list[str]) -> Any:
    """The in-process twin of an origin ``{"output": arguments, "require_text": [...]}`` entry.

    A pydantic-ai model that answers the agent's output tool with ``arguments`` when the
    user prompt contains every text of ``require_text``, and otherwise fails with the 400
    the origin answers a call no entry matches. Production runs its real agent on it, so
    the prompt graded here is the one production built.
    """
    from pydantic_ai.exceptions import ModelHTTPError
    from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart, UserPromptPart
    from pydantic_ai.models.function import FunctionModel

    def _answer(messages: list[Any], info: Any) -> ModelResponse:
        prompt = "\n".join(
            part.content
            for message in messages
            if isinstance(message, ModelRequest)
            for part in message.parts
            if isinstance(part, UserPromptPart) and isinstance(part.content, str)
        )
        if not prompt_carries(prompt, require_text):
            missing = [text for text in require_text if text not in prompt]
            raise ModelHTTPError(status_code=400, model_name="scripted", body=f"prompt lacks {missing}")
        (output_tool,) = info.output_tools
        return ModelResponse(parts=[ToolCallPart(tool_name=output_tool.name, args=arguments)])

    return FunctionModel(_answer)


def _http_503() -> Exception:
    # What pydantic-ai raises when the provider answers a 5xx.
    from pydantic_ai.exceptions import ModelHTTPError

    return ModelHTTPError(status_code=503, model_name="scripted", body="unavailable")


def _connection_dropped() -> Exception:
    # What pydantic-ai's Gemini model raises when the origin closes the connection unanswered:
    # its ModelConnectionError, caused by the client's httpx2.RemoteProtocolError
    # (tests/e2e/test_scripted_llm_origin_service.py pins both). No OSError.
    import httpx2
    from pydantic_ai.exceptions import ModelConnectionError

    error = ModelConnectionError(model_name="scripted", message="Server disconnected without sending a response.")
    error.__cause__ = httpx2.RemoteProtocolError("Server disconnected without sending a response.")
    return error


def _undecodable_body() -> Exception:
    # What the Gemini client raises, and pydantic-ai passes on unwrapped, when the response
    # body does not decode (the test module above pins it).
    import httpx2

    return httpx2.DecodingError("Error -3 while decompressing data: incorrect header check")


#: The provider answers HTTP 503.
MODEL_UNAVAILABLE = ScriptedFailure({"fail_status": 503}, _http_503)

#: The provider's endpoint closes the connection without answering.
CONNECTION_DROPPED = ScriptedFailure({"drop_connection": True}, _connection_dropped)

#: The provider answers a body its client cannot decode.
UNDECODABLE_BODY = ScriptedFailure({"undecodable_body": True}, _undecodable_body)


def ranking_prompt_prefix(seller_prompt: str) -> str:
    """The ranking prompt up to the buyer's brief, as production builds it for ``seller_prompt``.

    Built by production's own ``build_ranking_prompt`` with the seller's prompt in the seller's
    slot, so a ranking script whose ``require_text`` is this prefix answers only a call that
    put the seller's prompt there. Exchanging ``custom_prompt`` and ``brief`` at the call site
    moves the BRIEF into that slot, and the prefix no longer matches.
    """
    from src.services.ai.agents.ranking_agent import build_ranking_prompt

    brief_marker = "\x00brief\x00"
    return build_ranking_prompt(seller_prompt, brief_marker, []).split(brief_marker)[0]
