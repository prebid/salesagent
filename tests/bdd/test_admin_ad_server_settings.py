"""BDD scenario binding for BR-ADMIN-AD-SERVER-SETTINGS (#2523).

An ad server's settings saved on the settings page build its adapter, driven through
``AdminAccountEnv`` on both admin transports. Step definitions are in
tests/bdd/steps/domain/admin_ad_server_settings.py.
"""

from __future__ import annotations

from pytest_bdd import scenarios

scenarios("features/BR-ADMIN-AD-SERVER-SETTINGS.feature")
