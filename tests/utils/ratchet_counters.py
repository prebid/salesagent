"""The ratcheting baselines, their counters, and the assertions over them.

One registry, imported by both suites that grade it: the fast counters run in
``tests/unit`` (every executor slice, every gate, CI), the slow two run in
``tests/quality`` (the full gate). Splitting the REGISTRY as well would let the
two halves drift, which is the failure this whole area keeps producing.

Why any of this is a test rather than only a pre-commit hook: see
``tests/unit/test_architecture_ratchet_enforcement.py``. Short version — the
hooks are staged ``pre-push``, this repo never pushes, and ci.yml triggers only
on push/PR to main|develop, so the hooks ran nowhere (salesagent-aemue.13).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tests.unit._architecture_helpers import load_hook_module, repo_root

#: Key used for single-integer baseline files, which have no per-key structure.
SINGLE_KEY = "count"

#: One counter run per process, keyed by ``hook_id``.
#:
#: Both assertions below need the SAME number, and each used to measure it for
#: itself. For ``check-code-duplication`` one number costs three
#: ``pylint --enable=R0801`` processes (``src/``, ``tests/``, ``scripts/``), so a
#: gate ran SIX — and that made the single-process ``quality`` env the critical
#: path of the whole run: 50.6m of a 62.4m run, 48.9m of it this counter,
#: measured twice (1752.3s + 1183.4s in innet_171026_2038/quality.json). It has
#: been the longest suite in every full run since 2026-09-09, and the run's suite
#: span EQUALS it in each one.
#:
#: Caching is sound because the tree does not change inside a run: both
#: assertions grade the same working tree, and measuring it twice could only
#: ever disagree by being wrong. The two node ids stay separate so per-nodeid
#: gate deltas keep comparing.
_MEASURED: dict[str, dict[str, int]] = {}


@dataclass(frozen=True)
class RatchetCounter:
    """A ratcheting baseline, the counter that measures it, and its hook id."""

    hook_id: str
    module: str
    baseline: str
    #: ``(hook_module, repo_root) -> {key: count}``. The hooks' own counters
    #: differ in arity and return type (one int vs a per-key dict), so each
    #: entry names its own adapter and this registry re-implements no counting
    #: of its own — a second implementation is a second thing that can drift
    #: from the hook it is supposed to mirror.
    measure: Callable[[Any, Path], Mapping[str, int]]

    def current(self) -> dict[str, int]:
        """Count against the working tree, using the hook's own counter.

        Measured once per process (see ``_MEASURED``) and handed out as a copy,
        so a caller cannot mutate the next caller's answer.
        """
        if self.hook_id not in _MEASURED:
            _MEASURED[self.hook_id] = dict(self.measure(load_hook_module(self.module), repo_root()))
        return dict(_MEASURED[self.hook_id])

    def committed(self) -> dict[str, int]:
        """The baseline as committed, normalized to the same per-key shape."""
        raw = (repo_root() / self.baseline).read_text(encoding="utf-8").strip()
        if raw.startswith("{"):
            return {str(key): int(value) for key, value in json.loads(raw).items()}
        return {SINGLE_KEY: int(raw)}


#: File scans and one ruff invocation — measured at well under a second in
#: total, so the unit suite absorbs them without a detectable change.
FAST_RATCHETS = (
    RatchetCounter(
        "type-ignore-no-regression",
        "check_type_ignore_count",
        ".type-ignore-baseline",
        lambda hook, root: {SINGLE_KEY: hook.count_type_ignores(root / hook.SRC_DIR)},
    ),
    RatchetCounter(
        "fixme-citation-no-regression",
        "check_fixme_citation_count",
        ".fixme-citation-baseline",
        lambda hook, root: hook.count_beads_citations(root),
    ),
    RatchetCounter(
        "admin-raw-session-no-regression",
        "check_admin_raw_session_count",
        ".admin-raw-session-baseline",
        lambda hook, root: hook.count_raw_session_usage(root),
    ),
    RatchetCounter(
        "ad-server-id-branch-no-regression",
        "check_ad_server_id_branch_count",
        ".ad-server-id-branch-baseline",
        lambda hook, root: hook.count_id_branches(root),
    ),
    RatchetCounter(
        "multi-code-status-no-regression",
        "check_multi_code_status_count",
        ".multi-code-status-baseline",
        lambda hook, root: hook.count_multi_code_assertions(root),
    ),
    RatchetCounter(
        "adapter-blanket-except-no-regression",
        "check_adapter_blanket_except_count",
        ".adapter-blanket-except-baseline",
        lambda hook, root: {SINGLE_KEY: hook.count_substitute_value_handlers(root / hook.ADAPTERS_DIR)},
    ),
    RatchetCounter(
        "ruff-complexity-no-regression",
        "check_ruff_complexity_count",
        ".ruff-complexity-baseline",
        lambda hook, root: hook.count_rule_violations(root, root / hook.SRC_DIR),
    ),
)

#: A full mypy pass and a full pylint R0801 pass, graded by the ``quality`` tox
#: env rather than by ``tests/unit`` because they are minutes, not seconds, and
#: the unit suite is what every executor runs on every iteration.
#:
#: "Runs in parallel with the others, so it costs no wall-clock" was the original
#: claim and it was never true. ``quality`` has been the LONGEST suite in every
#: full run since 2026-09-09, so the gate's wall-clock IS this env's wall-clock.
#: The claim rested on 12m18s for ONE pass of each counter while the env ran each
#: of them TWICE, which made it arithmetically impossible against the ~12m40s
#: critical path it was compared to. ``_MEASURED`` above removes the second pass;
#: one measurement of each is still minutes, so a counter added here is a direct
#: charge against every full run and has to be budgeted as one.
SLOW_RATCHETS = (
    RatchetCounter(
        "mypy-untyped-defs-no-regression",
        "check_mypy_untyped_defs_count",
        ".mypy-untyped-defs-baseline",
        lambda hook, root: {SINGLE_KEY: hook.count_untyped_defs_errors(root)},
    ),
    RatchetCounter(
        "check-code-duplication",
        "check_code_duplication",
        ".duplication-baseline",
        lambda hook, root: {scope: hook.count_duplications(f"{scope}/") for scope in hook.SCOPES},
    ),
)

ALL_RATCHETS = FAST_RATCHETS + SLOW_RATCHETS


def assert_not_over_baseline(ratchet: RatchetCounter) -> None:
    """The ratchet itself: a count above its committed baseline is a failure."""
    current, committed = ratchet.current(), ratchet.committed()
    over = {key: (value, committed.get(key, 0)) for key, value in current.items() if value > committed.get(key, 0)}

    assert not over, (
        f"{ratchet.baseline} exceeded: "
        + ", ".join(f"{key}={now} > baseline {base}" for key, (now, base) in sorted(over.items()))
        + f"\nFix the new violations. Do NOT raise {ratchet.baseline} — it may only shrink."
    )


def assert_not_slack(ratchet: RatchetCounter) -> None:
    """A baseline above its true count is room a future regression lands in free.

    Not a correctness failure on its own, which is exactly why it goes unnoticed:
    the end state is identical to having raised the baseline by the same amount.
    """
    current, committed = ratchet.current(), ratchet.committed()
    slack = {key: (current.get(key, 0), base) for key, base in committed.items() if current.get(key, 0) < base}

    assert not slack, f"{ratchet.baseline} is slack (committed above actual) — lower it to match:\n" + "\n".join(
        f"  {key}: actual={now} committed={base}" for key, (now, base) in sorted(slack.items())
    )
