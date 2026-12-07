"""What a real pytest session collected, published so nobody has to re-collect it.

Four tests used to answer "what does ``tests/bdd`` collect?" by spawning their
own ``pytest --collect-only`` subprocess. Each paid ~58 s of import before
collecting anything, so narrowing their target files could not help -- only
removing the subprocess could. Measured on one full run, those four cost 934.3 s
across 46 tests, 790.1 s of it in a single module whose ``lru_cache`` is
per-PROCESS, so every xdist worker that landed any of its 29 tests paid its own
import plus its own nested collection.

The suite already collects everything, once, for real. This publishes that, and
the four questions become in-process set operations. Off unless an environment
variable names a directory, one file per process, and a reader that folds the
parts.

This module is also the one home for what any plugin writing a per-session artifact
at ``pytest_sessionfinish`` needs: ``write_artifact``, ``read_artifacts``,
``required_dir``, ``scope_fingerprint`` and ``relative_target``. It is stdlib-only
apart from the marker helper, and the root conftest already imports it.

## A record is identified by its SCOPE, not by its suite

Every suite in a run writes into the ONE directory the variable names -- unit,
integration, admin, e2e, ui and the collection env itself, not just the BDD
ones. A reader that cannot say which collection it wants is a reader that
silently answers a different question, so each record stamps:

``target``
    The paths pytest was invoked with, relative to rootdir and sorted. This is
    what makes "the full-tree ``tests/bdd`` record" nameable, and what keeps
    ``tests/unit`` rows out of a BDD observer's input. Without it the only
    available repair is a ``startswith("tests/bdd")`` filter at each call site,
    which is the same defect four times instead of once.

``filter``
    The ``-k``/``-m`` narrowing in force, empty when there is none. This is what
    makes each row's ``selected`` flag interpretable. ``[testenv:bdd_e2e]`` runs
    ``pytest tests/bdd/ -k e2e_rest``, so in ITS record every mcp/rest row is
    deselected by the filter rather than by the conftest exemption that a caller
    might be trying to grade. ``load(filter="")`` demands an unfiltered record
    rather than handing back rows whose deselection means something else.

``e2e_enabled``
    Whether ``BDD_E2E_ENABLED`` was on, which decides whether e2e_rest rows exist
    at all. ``docker-compose.e2e.yml`` defaults it true in-network while a host
    run has it unset, so a caller that needs those rows asks for the stamp and
    gets a loud failure on the wrong path instead of a confidently empty answer.

## Two hooks, because one cannot do it

``retain()`` runs at ``pytest_itemcollected``, which fires during genitems and is
the only point that sees the PRE-deselection population -- the denominator a
caller needs to ask what survived.

``serialize()`` runs at ``pytest_collection_finish``, which
``Session.perform_collect`` calls AFTER every ``pytest_collection_modifyitems``.
That ordering is load-bearing: ``tests/conftest.py`` applies the entity markers
there and ``tests/bdd/conftest.py`` applies the transport xfail markers, so a
marker set captured at ``itemcollected`` would predate marker application. The
routing contract is pinned on ``iter_markers()`` precisely BECAUSE it is the
superset including those auto-applied markers, so recording early would make the
test that grades that superset pass while comparing two equally-truncated sets.

Retaining item references between the two costs nothing: the items are alive for
the whole session either way.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable, Mapping
from functools import cache
from pathlib import Path
from typing import Any, TypedDict

from scripts.ci import shard_split
from tests.helpers.bdd_transport import IN_NETWORK_TRANSPORTS, transport_of
from tests.helpers.marker_names import derive_marker_names

_OUT_DIR = os.environ.get("PYTEST_COLLECTION_MANIFEST")

enabled = bool(_OUT_DIR)

# Items retained at collection, serialized at collection_finish. Holding the
# nodes rather than their marker names is the whole point -- see the module
# docstring on hook ordering.
_retained: list[Any] = []
_record: dict[str, Any] | None = None


def relative_target(config: Any) -> list[str]:
    """The invocation paths, relative to rootdir, normalized and sorted.

    ``pytest tests/bdd/`` and ``pytest tests/bdd`` are the same collection and
    must produce the same target, or a caller asking for the full tree by name
    would miss it over a trailing slash.
    """
    rootdir = Path(str(config.rootdir)).resolve()
    targets = []
    for arg in config.args:
        # A nodeid argument (``path::test``) narrows selection, not the target
        # directory; keep only the path half so the scope stays comparable.
        path = Path(str(arg).split("::", 1)[0])
        try:
            targets.append(path.resolve().relative_to(rootdir).as_posix())
        except ValueError:
            # Outside rootdir (or not a path at all) -- record it verbatim
            # rather than guessing, so an unexpected invocation is visible.
            targets.append(str(arg))
    return sorted(set(targets))


def write_artifact(path: Path, body: str) -> None:
    """Write one per-session artifact, creating its directory.

    A failed write raises, and the session fails with it. A run whose artifact is
    missing has not published the measurement it exists to make.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def read_artifacts(directory: str | Path) -> list[tuple[Path, dict[str, Any]]]:
    """Every per-session file in ``directory``, in a stable order."""
    return [(path, json.loads(path.read_text(encoding="utf-8"))) for path in sorted(Path(directory).glob("*.json"))]


class IncompleteLivenessRun(RuntimeError):
    """The session files on disk do not add up to a measurement of the suite.

    Raised rather than returning what was found. A consumer handed a partial
    artifact asks its question of a partial population and passes, which is the
    failure this whole artifact exists to prevent -- and is what the single
    fixed write path produced for as long as the suite was sharded.
    """


def whole_suite_sessions(
    sessions: Iterable[tuple[Path, dict[str, Any]]], where: str | Path, repo_root: Path | None = None
) -> list[tuple[Path, dict[str, Any]]]:
    """The unfiltered liveness sessions, refused unless together they measured every BDD module.

    A FILTERED session (``-k``/``-m``) is skipped rather than refused: on the fast path
    ``[testenv:bdd_e2e]`` always writes one (``-k e2e_rest``) beside the shards, so
    refusing on its presence would red every such run. It is still excluded from the
    coverage judgement -- bdd_e2e's TARGET is the whole tree, so a path-only check
    would accept it alone. A session whose xdist workers shipped nothing is refused.
    """
    kept: list[tuple[Path, dict[str, Any]]] = []
    covered: set[str] = set()
    for path, payload in sessions:
        scope = payload.get("run", {})
        # Checked before the filter skip: ``merged_records`` admits a filtered session's
        # in-network rows, so a filtered session that lost a worker is partial too.
        missing = scope.get("workers_missing") or []
        if missing:
            raise IncompleteLivenessRun(
                f"{path.name} was written by a session whose workers {missing} shut down "
                "without shipping their records, so the scenarios they ran are absent from "
                "it. The file is a partial measurement wearing a whole run's target list."
            )
        if scope.get("selection") or scope.get("markers"):
            continue
        covered.update(scope.get("target", []))
        kept.append((path, payload))
    if not shard_split.targets_cover_suite("bdd", covered, repo_root=repo_root):
        raise IncompleteLivenessRun(
            f"the liveness sessions in {where} cover {sorted(covered) or 'nothing'}, "
            "which does not account for every BDD module. A partial measurement cannot "
            "be graded as the suite."
        )
    return kept


def merge_record(into: dict[str, Any], other: dict[str, Any]) -> dict[str, Any]:
    """Merge one scenario's liveness record into another. The rule is stated, not implied.

    ``ScenarioLiveness.record_observation``'s precedence is NOT associative across shards,
    so each field's combine is named explicitly:

    * ``observations``  — concatenated; every transport a shard saw is real.
    * ``steps_bound``   — AND. One shard finding an unbound step is decisive.
    * ``unbound_steps`` — union, order-stable.
    * ``ledgered``      — OR. Ledgered anywhere is ledgered.
    * ``harness_wired`` — tri-state with False DOMINANT: an observed
      not-wired beats a live/ledgered observation elsewhere, and ``None``
      (unknown) survives only if no shard ever resolved it.
    * ``tags`` / ``marker_names`` — union; they are properties of the scenario,
      identical on every shard that saw it.

    Records cross the process boundary as DICTS: execnet ships basic types only, so
    dataclasses cannot travel and must not be reconstructed here. It lives here, beside
    ``whole_suite_sessions``, so a reader outside pytest (the coverage scoreboard) folds
    sessions with the same rule the liveness plugin's controller uses for workers.
    """
    merged = dict(into)
    merged["observations"] = list(into.get("observations", [])) + list(other.get("observations", []))
    merged["steps_bound"] = bool(into.get("steps_bound", True)) and bool(other.get("steps_bound", True))
    seen_steps = list(into.get("unbound_steps", []))
    for step in other.get("unbound_steps", []):
        if step not in seen_steps:
            seen_steps.append(step)
    merged["unbound_steps"] = seen_steps
    merged["ledgered"] = bool(into.get("ledgered", False)) or bool(other.get("ledgered", False))
    wired_values = [into.get("harness_wired"), other.get("harness_wired")]
    if False in wired_values:
        merged["harness_wired"] = False
    elif True in wired_values:
        merged["harness_wired"] = True
    else:
        merged["harness_wired"] = None
    for key in ("tags", "marker_names"):
        merged[key] = sorted(set(into.get(key, [])) | set(other.get(key, [])))
    return merged


#: The tox env that measures the in-network transports (``-k e2e_*``, ``BDD_E2E_ENABLED=true``).
IN_NETWORK_SUITE = "bdd_e2e"


class ProducerScope(TypedDict):
    """The producer identity shared by collection and liveness artifacts."""

    suite: str
    e2e_enabled: bool


def producer_scope() -> ProducerScope:
    """Which producer wrote a record: its tox env and whether e2e was enabled.

    Written into both the collection manifest and the liveness session's ``run``, so
    ``in_network_session`` reads the same two fields from either.
    """
    return {
        "suite": os.environ.get("TOX_ENV_NAME", ""),
        "e2e_enabled": os.environ.get("BDD_E2E_ENABLED", "").lower() == "true",
    }


def in_network_session(scope: Mapping[str, Any]) -> bool:
    """True for the record of the in-network session, the one producer of in-network observations.

    ``scope`` is a liveness session's ``run`` or a collection manifest record. A filtered
    session that isn't this one (a local ``-k`` rerun, say) contributes nothing.
    """
    return scope.get("suite") == IN_NETWORK_SUITE and scope.get("e2e_enabled") is True


def _refuse_in_process(where: str, transports: Iterable[str | None]) -> None:
    """Refuse an in-network record that carries an in-process transport."""
    stray = sorted({str(t) for t in transports if t not in IN_NETWORK_TRANSPORTS})
    if stray:
        raise IncompleteLivenessRun(
            f"{where} is the in-network session's record but carries {stray}, which only the "
            "whole-suite sessions measure. Admitting it would let a narrowed run change their outcome."
        )


def merged_records(
    sessions: Iterable[tuple[Path, dict[str, Any]]], where: str | Path, repo_root: Path | None = None
) -> dict[str, dict[str, Any]]:
    """One record per scenario id, folded from exactly the sessions this admits.

    Admitted: every session ``whole_suite_sessions`` keeps (it refuses a set that lost a
    worker or misses a BDD module), and the in-network session (``in_network_session``),
    refused if it carries an observation outside ``IN_NETWORK_TRANSPORTS``. Any other
    ``-k``/``-m`` session contributes nothing, so a stray narrowed run cannot change an
    outcome after the set was validated.
    """
    sessions = list(sessions)
    kept = whole_suite_sessions(sessions, where, repo_root=repo_root)
    kept_ids = {id(payload) for _, payload in kept}
    merged: dict[str, dict[str, Any]] = {}
    for path, payload in sessions:
        if id(payload) not in kept_ids:
            if not in_network_session(payload.get("run", {})):
                continue
            _refuse_in_process(
                path.name,
                (o.get("transport") for record in payload.get("scenarios", []) for o in record.get("observations", [])),
            )
        for record in payload.get("scenarios", []):
            existing = merged.get(record["scenario_id"])
            merged[record["scenario_id"]] = record if existing is None else merge_record(existing, record)
    return merged


def selected_rows(directories: Iterable[str | Path]) -> list[dict[str, Any]]:
    """The selected manifest rows, admitted by the rule ``merged_records`` applies to sessions.

    Every unfiltered record's rows (``load`` refuses a run that wrote none), plus the
    in-network session's, refused if it selected an in-process row.
    """
    directories = list(directories)
    rows = load(directories, filter="", selected_only=True)
    for path, record in (found for one in directories for found in read_artifacts(one)):
        if in_network_session(record):
            picked = [row for row in record["rows"] if row["selected"]]
            _refuse_in_process(path.name, (transport_of(row["nodeid"]) for row in picked))
            rows += picked
    return rows


def required_dir(variable: str, refusal: type[Exception], consequence: str) -> Path:
    """Where a READER finds this run's records. Raises rather than defaulting.

    A reader that silently falls back grades whatever is there, or asks its question of
    an empty set and passes, which is the failure these artifacts exist to remove.
    """
    directory = os.environ.get(variable)
    if not directory:
        raise refusal(f"{variable} is unset, so {consequence}")
    return Path(directory)


def unpublished_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """An environment for a pytest a test starts, which publishes nothing into the run.

    Such a session is the parent test's fixture rather than part of the run, and it
    inherits the variables naming the run's directories, so it would add a narrow slice to
    the records ``load`` and ``load_run`` fold. There is no way to tell from inside: pytest's
    own PYTEST_CURRENT_TEST is set at import by tests/conftest_db.py and inherited by every
    xdist worker. ``test_collection_manifest_scope.py`` grades a real run for strays.
    """
    source = os.environ if env is None else env
    return {k: v for k, v in source.items() if k not in ("PYTEST_COLLECTION_MANIFEST", "BDD_LIVENESS_SESSIONS")}


def scope_fingerprint(*scope: Any) -> str:
    """A short stable name for a session's scope, for use in its file name."""
    return hashlib.sha256(json.dumps(scope, sort_keys=True).encode("utf-8")).hexdigest()[:12]


def _selection_filter(config: Any) -> str:
    """The ``-k``/``-m`` narrowing in force, as one comparable string."""
    parts = []
    for attr in ("keyword", "markexpr"):
        value = getattr(config.option, attr, None) or ""
        if value:
            parts.append(f"{attr}={value}")
    return " ".join(parts)


def retain(item: Any) -> None:
    """Remember a collected item. Called for every item, before any deselection."""
    if enabled:
        _retained.append(item)


def serialize(session: Any) -> None:
    """Build the record, after every ``modifyitems`` hook has run."""
    if not enabled:
        return

    global _record
    config = session.config
    selected = {item.nodeid for item in session.items}
    _record = {
        **producer_scope(),
        "target": relative_target(config),
        "filter": _selection_filter(config),
        "worker": os.environ.get("PYTEST_XDIST_WORKER", "main"),
        "rows": [
            {
                "nodeid": item.nodeid,
                "markers": sorted({marker.name for marker in item.iter_markers()}),
                "derived": sorted(derive_marker_names(item)),
                "selected": item.nodeid in selected,
            }
            for item in _retained
        ],
    }


def on_session_finish() -> None:
    """Write this process's record."""
    if not enabled or _record is None:
        return
    # Named by a fingerprint of the SCOPE, not by the tox env: CI's bdd-tests-shard job
    # runs `.github/actions/_pytest` with paths rather than tox, leaving TOX_ENV_NAME
    # unset, and its two shards' artifacts are downloaded into one directory. The pid
    # keeps two same-scope processes apart; no reader parses the filename, since every
    # field it encodes is in the record too.
    name = f"{scope_fingerprint(_record['target'], _record['filter'])}-{_record['worker']}-{os.getpid()}.json"
    write_artifact(Path(str(_OUT_DIR)) / name, json.dumps(_record))


def manifest_dir() -> Path:
    """Where the records live, for a consumer running in a later suite.

    Raises rather than defaulting. A consumer that silently falls back to an
    empty directory asks its question of an empty set and passes, which is the
    failure this whole artifact exists to remove.
    """
    return required_dir(
        "PYTEST_COLLECTION_MANIFEST",
        ManifestNotFound,
        "no collection record can be read. These tests grade what a real run collected; "
        "run them through `tox -e collection` after a BDD session, or via "
        "run_all_tests.sh, which exports it.",
    )


# The full `tests/bdd` tree, as `target` records it. Both `[testenv:bdd]` and
# `[testenv:bdd_e2e]` are invoked with exactly this path, so a caller asking for
# the whole suite gets a record on either run path.
BDD_TREE = ["tests/bdd"]


class ManifestNotFound(RuntimeError):
    """No record in the directory matches the requested scope.

    Raised rather than returning nothing, because a caller that receives an
    empty collection asks its question of an empty set and passes. Every
    consumer of this artifact exists to catch something; a silent empty answer
    turns all of them green at once.
    """


def load(
    directory: str | Path | Iterable[str | Path],
    *,
    target: list[str] | None = None,
    filter: str | None = None,  # noqa: A002 - matches the record's own field name
    e2e_enabled: bool | None = None,
    selected_only: bool = False,
) -> list[dict[str, Any]]:
    """Every row from the records matching this scope, merged and deduplicated.

    ``target=None`` means any target, which is what a caller wants when the
    record it needs is a shard whose path list moves as files are added.
    ``filter=""`` demands an UNFILTERED record and is not satisfied by a
    filtered one. ``directory`` may be several directories (one per downloaded shard
    artifact), read as one population.
    """
    directories = [directory] if isinstance(directory, str | Path) else list(directory)
    records = []
    for _, record in (found for one in directories for found in read_artifacts(one)):
        if target is not None and record.get("target") != sorted(target):
            continue
        if filter is not None and record.get("filter", "") != filter:
            continue
        if e2e_enabled is not None and record.get("e2e_enabled") is not e2e_enabled:
            continue
        records.append(record)

    if not records:
        raise ManifestNotFound(
            f"no collection record in {', '.join(map(str, directories))} matches "
            f"target={target!r} filter={filter!r} e2e_enabled={e2e_enabled!r}. "
            "This artifact is written by a real pytest session with "
            "PYTEST_COLLECTION_MANIFEST set; a suite that never ran wrote none."
        )

    merged: dict[str, dict[str, Any]] = {}
    for record in records:
        for row in record["rows"]:
            previous = merged.get(row["nodeid"])
            if previous is not None and previous != row:
                # The WHOLE row, not just `selected`: a duplicate nodeid whose
                # markers or derived set disagree is the same kind of unanswered
                # question, and comparing one field would let the other two be
                # decided by whichever record happened to sort last.
                #
                # No such conflict exists today -- shards are disjoint, the
                # plain bdd env and the shards are mutually exclusive in
                # run_all_tests.sh, xdist workers apply identical hooks, and the
                # controller never collects. Asserting keeps it that way rather
                # than silently picking a winner.
                differing = sorted(k for k in row if previous.get(k) != row.get(k))
                raise ManifestNotFound(
                    f"{row['nodeid']} appears in two records disagreeing on {differing}; "
                    "the merge has no rule for that because no run produces it."
                )
            merged[row["nodeid"]] = row

    rows = list(merged.values())
    if selected_only:
        rows = [row for row in rows if row["selected"]]
    return rows


#: The full BDD tree collects ~7.2k in-process items today. A floor well under that still
#: catches a truncated record, which would make every verdict read from it vacuous.
_MINIMUM_IN_PROCESS_BDD_ITEMS = 6000


@cache
def in_process_bdd_rows() -> tuple[dict[str, Any], ...]:
    """Every in-process ``tests/bdd`` item the real run collected, with its marker sets.

    The one reader for the graders that reason about the in-process routing population
    (``tests/collection/test_architecture_env_route_agreement.py`` and
    ``test_architecture_route_xfail_census.py``). Two readers would drift on the e2e
    filter below, which decides whether a count is quoted over three in-process
    transports or four.

    The marker sets are the ones ``iter_markers()`` reports after every
    ``pytest_collection_modifyitems`` hook, because the record is serialized at
    ``pytest_collection_finish`` (see the module docstring). That is the superset the
    routing contract is pinned on.

    The in-network rows are dropped because the record may come from a session that had
    ``BDD_E2E_ENABLED`` on (docker-compose sets it in-network). ``target`` scopes the read
    to the ``tests/bdd`` tree, so rows from other suites cannot pad the floor.
    """
    rows = tuple(row for row in load(manifest_dir(), target=BDD_TREE) if "[e2e_" not in row["nodeid"])
    assert len(rows) > _MINIMUM_IN_PROCESS_BDD_ITEMS, (
        f"the collection record holds only {len(rows)} in-process tests/bdd items "
        f"(expected > {_MINIMUM_IN_PROCESS_BDD_ITEMS}); a grader would be reasoning about a "
        "truncated suite."
    )
    return rows
