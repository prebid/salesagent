"""Guard: among the repository modules, only media_buy.py selects MediaPackage.

All MediaPackage access goes through MediaBuyRepository. Outside the repositories package
that is the raw-select ban's rule (``test_architecture_no_raw_select.py``): it grades every
module there for every mapped class, MediaPackage included, and its allowlist names the one
function that still selects MediaPackage raw. The ban exempts the repositories package
whole, so this guard states the rule the ban does not: within that package, only the module
that owns MediaPackage selects it.
"""

from collections.abc import Callable

import pytest

from tests.unit._architecture_helpers import find_raw_select_violations

#: The repositories package, which the raw-select ban exempts.
REPOSITORIES_DIR = "src/core/database/repositories/"

#: The one module in it that selects MediaPackage.
REPOSITORY_FILE = REPOSITORIES_DIR + "media_buy.py"


def _media_package_selects(in_scope: Callable[[str], bool]) -> list[tuple[str, str, str, int]]:
    """``(path, function, model, line)`` per raw ``select`` on MediaPackage, the class resolved
    by import under any alias, in the repository modules *in_scope* names."""
    return find_raw_select_violations(
        skip=lambda relpath: not (relpath.startswith(REPOSITORIES_DIR) and in_scope(relpath)),
        models={"MediaPackage"},
    )


@pytest.mark.arch_guard
def test_only_the_media_buy_repository_selects_media_package() -> None:
    found = _media_package_selects(lambda relpath: relpath != REPOSITORY_FILE)
    assert found == [], (
        "A repository module other than media_buy.py selects MediaPackage:\n"
        + "\n".join(f"  {path}:{line} in {function}()" for path, function, _, line in found)
        + "\nUse MediaBuyRepository.get_package() or get_packages() instead. See CLAUDE.md Pattern #3."
    )


@pytest.mark.arch_guard
def test_the_scan_reads_the_selects_in_the_media_buy_repository() -> None:
    """The same scan, pointed at the module it leaves out: it reports that module's selects, so
    an empty result for the rest of the package is a clean package and not a blind scan."""
    found = _media_package_selects(lambda relpath: relpath == REPOSITORY_FILE)
    assert found and {path for path, _, _, _ in found} == {REPOSITORY_FILE}
