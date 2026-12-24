"""BDD binding for the locally-added UC-006 feature on the AI reviewer's saved settings.

An operator saves thresholds and categories in the settings page's Creative Review section.
These scenarios grade that the background AI reviewer applies what was saved, on every
transport: the model's answer is scripted, and everything else is production's own.
"""

from __future__ import annotations

from pytest_bdd import scenarios

scenarios("features/local-uc006-ai-review-policy.feature")
