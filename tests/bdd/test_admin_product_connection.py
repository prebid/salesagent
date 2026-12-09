"""Product authoring through the existing AdminAccountEnv and both admin transports."""

from pytest_bdd import scenarios

scenarios("features/BR-ADMIN-PRODUCT-CONNECTION.feature")
scenarios("features/BR-ADMIN-FORMAT-TEMPLATES.feature")
