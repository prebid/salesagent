"""A refused two-package update restores the first budget on the wire and in GAM."""

from pytest_bdd import scenarios

scenarios("features/local-gam-update-compensation.feature")
