"""one ai review policy

Revision ID: 8238721bd686
Revises: 5c2e8a1f9b47
Create Date: 2026-12-24 03:26:32.768864

``tenants.ai_policy`` becomes ``JSONType(model=AIReviewPolicy)`` (GH #2603). The settings
page's Creative Review section saved the policy under keys of its own
(``creative_auto_approve_threshold``, ``creative_auto_reject_threshold``,
``sensitive_categories``), and the AI reviewer read ``auto_approve_threshold``,
``auto_reject_threshold`` and ``always_require_human_for``. No code wrote those, so the
reviewer found none and reviewed every creative on its defaults. The model declares the
reviewer's names, has no defaults and forbids undeclared keys, so a row loads only when it
holds exactly the four keys. This revision rewrites every stored row to them.

After keys that hold JSON null are dropped, each key takes the first value that applies:

* ``auto_approve_threshold``: the row's own; else ``creative_auto_approve_threshold`` when it
  lies in 0.5-1.0; else 0.9.
* ``auto_reject_threshold``: the row's own; else ``creative_auto_reject_threshold`` when it
  lies in 0.5-1.0 and is not exactly 0.5; else 0.9.
* ``always_require_human_for``: the row's own; else ``sensitive_categories`` split on commas,
  each entry trimmed and empty entries dropped; else the three default categories.
* ``learn_from_overrides``: the row's own; else true.

0.9 and the three categories are what the reviewer applied to every tenant until now.

Why a reject threshold of exactly 0.5 under the form's key is replaced. The reject slider
started from ``tenants.creative_auto_reject_threshold``, whose default is 0.1, below the
slider's minimum of 0.5. A browser raises such a value to the minimum, and the Business
Rules form posts every field it holds, so any save of that form stored 0.5 while the label
beside the slider read 90%. A stored 0.5 is therefore not known to be a choice, and honoring
it would make a medium-confidence rejection automatic on those tenants. A threshold under
the form's keys that lies outside 0.5-1.0 never took effect and the page could not show it,
so it is replaced the same way.

A row written by hand under the reviewer's own keys did take effect, so its values are kept
as they are, 0.5 included. When such a threshold lies outside 0.5-1.0 the model cannot hold
it, and the upgrade stops instead of changing what a tenant's reviews do.

An empty object becomes NULL: it holds nothing an operator saved. NULL and JSON null stay as
they are: the tenant saved no policy.

The two threshold columns are dropped. Only the settings page read them, and every save that
wrote them wrote the same two values into ``ai_policy``, so they hold nothing this revision
does not already read.

A row this revision cannot read without guessing aborts the upgrade, naming the row: a value
that is not a JSON object, an undeclared key, a declared key of the wrong type, or a
threshold under the reviewer's key outside 0.5-1.0.

Detection: ``_SURVEY_SQL`` lists the rows that block the upgrade, runnable standalone by an
operator.

The downgrade restores the two columns and the form's keys from each stored policy. It does
not restore a 0.5 that the upgrade replaced.
"""

import logging
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from src.core.database.migration_guards import abort_if_rows

# revision identifiers, used by Alembic.
revision: str = "8238721bd686"
down_revision: str | Sequence[str] | None = "5c2e8a1f9b47"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.runtime.migration")

#: The two thresholds under the keys the AI reviewer reads, which are the model's.
_THRESHOLDS = ("auto_approve_threshold", "auto_reject_threshold")
#: The same two under the keys the settings form wrote.
_FORM_THRESHOLDS = ("creative_auto_approve_threshold", "creative_auto_reject_threshold")
_DECLARED = (
    *_THRESHOLDS,
    *_FORM_THRESHOLDS,
    "always_require_human_for",
    "sensitive_categories",
    "learn_from_overrides",
)

#: The range the settings page's sliders offer, inlined: a revision keeps behaving the way it
#: did when it ran, whatever the model becomes.
_IN_SLIDER_RANGE = "BETWEEN 0.5 AND 1.0"


def _sql_list(values: Sequence[str]) -> str:
    """*values* as a comma-separated list of SQL string literals; each is a constant of this module."""
    return ", ".join(f"'{value}'" for value in values)


#: A key of one row's policy that this revision cannot read: undeclared, of the wrong type, or
#: a threshold under the reviewer's key that the model cannot hold. JSON null is not blocking;
#: it counts as a missing key.
_BLOCKING_KEY = f"""
    NOT (kv.key IN ({_sql_list(_DECLARED)}))
    OR (jsonb_typeof(kv.value) <> 'null' AND NOT (
        (kv.key IN ({_sql_list(_FORM_THRESHOLDS)}) AND jsonb_typeof(kv.value) = 'number')
        OR (kv.key IN ({_sql_list(_THRESHOLDS)})
            AND CASE WHEN jsonb_typeof(kv.value) = 'number'
                     THEN (kv.value #>> '{{}}')::numeric {_IN_SLIDER_RANGE}
                     ELSE false END)
        OR (kv.key = 'sensitive_categories' AND jsonb_typeof(kv.value) = 'string')
        OR (kv.key = 'always_require_human_for' AND jsonb_typeof(kv.value) = 'array'
            AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(kv.value) AS e WHERE jsonb_typeof(e) <> 'string'))
        OR (kv.key = 'learn_from_overrides' AND jsonb_typeof(kv.value) = 'boolean')
    ))
"""

#: JSON ``null`` reads as no policy (the driver hands back ``None``), so it is left alone.
_SURVEY_SQL = f"""
    SELECT tenant_id, ai_policy::text AS policy
      FROM tenants
     WHERE ai_policy IS NOT NULL
       AND CASE jsonb_typeof(ai_policy)
             WHEN 'null' THEN false
             WHEN 'object' THEN EXISTS (
                 SELECT 1 FROM jsonb_each(ai_policy) AS kv(key, value) WHERE {_BLOCKING_KEY}
             )
             ELSE true
           END
     ORDER BY tenant_id
"""

#: The approve threshold the form stored, when the page could have been set to it.
_FORM_APPROVE = f"""
    CASE WHEN (s.policy ->> 'creative_auto_approve_threshold')::numeric {_IN_SLIDER_RANGE}
         THEN s.policy -> 'creative_auto_approve_threshold' END
"""

#: The same for the reject threshold, except 0.5: the value a browser raised the column's 0.1 to.
_FORM_REJECT = f"""
    CASE WHEN (s.policy ->> 'creative_auto_reject_threshold')::numeric {_IN_SLIDER_RANGE}
              AND (s.policy ->> 'creative_auto_reject_threshold')::numeric <> 0.5
         THEN s.policy -> 'creative_auto_reject_threshold' END
"""

#: The form's comma-separated categories as a list: each entry trimmed, empty entries dropped.
_FORM_CATEGORIES = """
    CASE WHEN (s.policy -> 'sensitive_categories') IS NOT NULL THEN (
        SELECT COALESCE(jsonb_agg(btrim(part) ORDER BY ord), '[]'::jsonb)
          FROM unnest(string_to_array(s.policy ->> 'sensitive_categories', ',')) WITH ORDINALITY AS c(part, ord)
         WHERE btrim(part) <> ''
    ) END
"""

#: ``s.policy`` is the stored object without the keys that hold JSON null.
_CONVERT_SQL = f"""
    UPDATE tenants AS t
       SET ai_policy = CASE WHEN s.policy = '{{}}'::jsonb THEN NULL ELSE jsonb_build_object(
               'auto_approve_threshold',
               COALESCE(s.policy -> 'auto_approve_threshold', {_FORM_APPROVE}, '0.9'::jsonb),
               'auto_reject_threshold',
               COALESCE(s.policy -> 'auto_reject_threshold', {_FORM_REJECT}, '0.9'::jsonb),
               'always_require_human_for',
               COALESCE(
                   s.policy -> 'always_require_human_for',
                   {_FORM_CATEGORIES},
                   '["political", "healthcare", "financial"]'::jsonb
               ),
               'learn_from_overrides',
               COALESCE(s.policy -> 'learn_from_overrides', 'true'::jsonb)
           ) END
      FROM (
          SELECT tenant_id, jsonb_strip_nulls(ai_policy) AS policy
            FROM tenants
           WHERE jsonb_typeof(ai_policy) = 'object'
      ) AS s
     WHERE t.tenant_id = s.tenant_id
"""

_RESTORE_COLUMNS_SQL = """
    UPDATE tenants
       SET creative_auto_approve_threshold = (ai_policy ->> 'auto_approve_threshold')::double precision,
           creative_auto_reject_threshold = (ai_policy ->> 'auto_reject_threshold')::double precision
     WHERE jsonb_typeof(ai_policy) = 'object'
"""

_RESTORE_FORM_KEYS_SQL = """
    UPDATE tenants
       SET ai_policy = jsonb_build_object(
               'creative_auto_approve_threshold', ai_policy -> 'auto_approve_threshold',
               'creative_auto_reject_threshold', ai_policy -> 'auto_reject_threshold',
               'sensitive_categories', (
                   SELECT COALESCE(string_agg(entry, ', ' ORDER BY ord), '')
                     FROM jsonb_array_elements_text(ai_policy -> 'always_require_human_for')
                          WITH ORDINALITY AS c(entry, ord)
               ),
               'learn_from_overrides', ai_policy -> 'learn_from_overrides'
           )
     WHERE jsonb_typeof(ai_policy) = 'object'
"""


def upgrade() -> None:
    """Refuse a row that cannot be read, convert every other one, then drop the two columns."""
    bind = op.get_bind()
    abort_if_rows(
        bind,
        _SURVEY_SQL,
        describe=lambda row: f"tenant={row.tenant_id} ai_policy={row.policy}",
        headline="Cannot read {count} stored AI review policy row(s) as AIReviewPolicy:",
        remedy=(
            "Each row above is not a JSON object, carries a key this revision does not know, holds a "
            "known key with a value of the wrong type, or holds auto_approve_threshold or "
            "auto_reject_threshold outside 0.5-1.0. Correct or NULL each row by hand, then re-run the "
            "upgrade. This revision does not guess at a policy that decides a tenant's creative reviews."
        ),
    )
    result = bind.execute(sa.text(_CONVERT_SQL))
    logger.info("Converted %d stored AI review policy row(s).", result.rowcount)
    op.drop_column("tenants", "creative_auto_approve_threshold")
    op.drop_column("tenants", "creative_auto_reject_threshold")


def downgrade() -> None:
    """Restore the two columns as revision 2b64218bfe0e created them, and the form's keys."""
    op.add_column(
        "tenants", sa.Column("creative_auto_approve_threshold", sa.Float(), nullable=False, server_default="0.9")
    )
    op.add_column(
        "tenants", sa.Column("creative_auto_reject_threshold", sa.Float(), nullable=False, server_default="0.1")
    )
    bind = op.get_bind()
    bind.execute(sa.text(_RESTORE_COLUMNS_SQL))
    result = bind.execute(sa.text(_RESTORE_FORM_KEYS_SQL))
    logger.info("Restored the form's keys on %d stored AI review policy row(s).", result.rowcount)
