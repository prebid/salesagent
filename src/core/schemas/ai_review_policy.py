"""The AI review policy a tenant saved: the shape of ``tenants.ai_policy``.

The column is ``JSONType(model=AIReviewPolicy)``, so every reader gets this model and no
reader gets a dict. A stored row is the complete policy the operator saved in the settings
page's Creative Review section: the model declares no defaults, so a key the operator did
not save is a validation error rather than a value the code supplies, and it forbids
undeclared keys. ``None`` in the column means the tenant has saved no policy, and
:data:`UNSAVED_AI_REVIEW_POLICY` is what applies then. ``Tenant.ai_review_policy`` answers
one or the other, and it is what the AI reviewer and the settings page read.

The policy is implementation-only: AdCP defines where a creative sits in review
(``enums/creative-status.json``) and gives the seller's review policy no input.
"""

from pydantic import BaseModel, ConfigDict, Field

#: The range the settings page's two sliders offer. A stored threshold is always inside it,
#: so the page can always show the value it holds.
MIN_CONFIDENCE_THRESHOLD = 0.5
MAX_CONFIDENCE_THRESHOLD = 1.0


class AIReviewPolicy(BaseModel):
    """A tenant's AI review policy, exactly as the operator saved it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: The least confidence at which the AI's approval takes effect without a person.
    auto_approve_threshold: float = Field(ge=MIN_CONFIDENCE_THRESHOLD, le=MAX_CONFIDENCE_THRESHOLD)
    #: The least confidence at which the AI's rejection takes effect without a person.
    auto_reject_threshold: float = Field(ge=MIN_CONFIDENCE_THRESHOLD, le=MAX_CONFIDENCE_THRESHOLD)
    #: A creative whose category or tags name one of these always waits for a person.
    always_require_human_for: list[str]
    #: Saved from the settings page. No reviewer code reads it.
    learn_from_overrides: bool


#: What the reviewer applies, and the settings page shows, for a tenant that has saved no policy.
UNSAVED_AI_REVIEW_POLICY = AIReviewPolicy(
    auto_approve_threshold=0.90,
    auto_reject_threshold=0.90,
    always_require_human_for=["political", "healthcare", "financial"],
    learn_from_overrides=True,
)
