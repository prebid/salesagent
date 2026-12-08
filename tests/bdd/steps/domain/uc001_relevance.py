"""UC-001 BR-RULE-005 steps: the 0.1 relevance threshold, with and without a brief (#2822).

The threshold and the ranking prompt are implementation-only at the pinned 3.2.7 (the pin has
``brief_relevance`` but no score), and no storyboard grades them. Ranking runs only on a
brief, so a wholesale request (no brief) keeps a product the ranker would score out.
Scores come from the shared ``a product has relevance_score`` Given, and the result is the
shared ``the discovery result should be ...`` (both in ``uc001_discovery.py``).
"""

from __future__ import annotations

from pytest_bdd import given

from tests.bdd.steps.domain.uc001_discovery import _ranking_on


@given("ranking is configured with the seller's AI in ai_config")
def given_ranking_configured(ctx: dict) -> None:
    """The seller's ranking prompt, on the AI configuration the seller saved in ai_config."""
    _ranking_on("in ai_config")(ctx["env"])
