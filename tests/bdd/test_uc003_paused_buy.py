"""BDD binding for the locally-added UC-003 feature on a buy paused at buy level.

Grades update_media_buy against a buy the buyer paused with ``paused: true`` (stored
``active`` with ``is_paused`` set), on every transport: a resume, a package update, a second
pause, and every action get_media_buys advertises for it. Retire this file together with
the local feature once the generated BR-UC-003 status partition grades such a buy.
"""

from __future__ import annotations

from pytest_bdd import scenarios

scenarios("features/local-uc003-paused-buy.feature")
