"""Comprehensive import validation tests for all admin blueprints.

These tests validate that all required imports are present in blueprint modules,
preventing NameErrors that would only surface when specific code paths execute.

This approach catches import issues at test time rather than runtime, improving
reliability and catching bugs before they reach production.
"""

import pytest


class TestBlueprintSQLAlchemyImports:
    """Test SQLAlchemy imports across all blueprints."""

    def test_api_blueprint_imports(self):
        """Validate api.py can be imported (its health probe uses check_database_health, not text)."""
        from src.admin.blueprints import api

        assert hasattr(api, "api_bp"), "Missing api_bp blueprint"

    def test_core_blueprint_imports(self):
        """Validate core.py can be imported (its health probe uses check_database_health, not text)."""
        from src.admin.blueprints import core

        assert hasattr(core, "core_bp"), "Missing core_bp blueprint"

    def test_creatives_blueprint_imports(self):
        """Validate creatives.py can be imported (all queries routed through repos)."""
        from src.admin.blueprints import creatives

        # creatives.py no longer uses raw select() — all queries routed through repos
        assert hasattr(creatives, "creatives_bp"), "Missing creatives_bp blueprint"

    def test_inventory_blueprint_imports(self):
        """Validate inventory.py has required SQLAlchemy imports."""
        from src.admin.blueprints import inventory

        # or_() and String left inventory.py when the picker's search moved into
        # GAMInventoryRepository.picker_items; func and select are the SQLAlchemy names
        # the module still calls.
        assert hasattr(inventory, "func"), "Missing required import: func from sqlalchemy"
        assert hasattr(inventory, "select"), "Missing required import: select from sqlalchemy"

    def test_public_blueprint_imports(self):
        """Validate public.py has required SQLAlchemy imports."""
        from src.admin.blueprints import public

        # or_() left public.py when its tenant-uniqueness check moved into
        # TenantLookupRepository.find_by_id_or_subdomain; select is the one SQLAlchemy
        # name the module still calls.
        assert hasattr(public, "select"), "Missing required import: select from sqlalchemy"


class TestBlueprintBasicImports:
    """Test that all blueprints can be imported without errors."""

    @pytest.mark.parametrize(
        "blueprint_name",
        [
            "activity_stream",
            "adapters",
            "api",
            "auth",
            "authorized_properties",
            "core",
            "creatives",
            "gam",
            "inventory",
            "operations",
            "policy",
            "principals",
            "products",
            "public",
            "schemas",
            "settings",
            "tenants",
            "users",
            "workflows",
        ],
    )
    def test_blueprint_imports_successfully(self, blueprint_name):
        """Test that each blueprint can be imported without errors.

        This catches:
        - Missing dependencies
        - Syntax errors
        - Import errors from dependencies
        - Circular import issues
        """
        module = __import__(f"src.admin.blueprints.{blueprint_name}", fromlist=[blueprint_name])
        assert module is not None, f"Failed to import blueprint: {blueprint_name}"


class TestBlueprintFlaskIntegration:
    """Test that all blueprints properly define Flask blueprint objects."""

    @pytest.mark.parametrize(
        "blueprint_name,expected_bp_name",
        [
            ("activity_stream", "activity_stream_bp"),
            ("adapters", "adapters_bp"),
            ("api", "api_bp"),
            ("auth", "auth_bp"),
            ("authorized_properties", "authorized_properties_bp"),
            ("core", "core_bp"),
            ("creatives", "creatives_bp"),
            ("gam", "gam_bp"),
            ("inventory", "inventory_bp"),
            ("operations", "operations_bp"),
            ("policy", "policy_bp"),
            ("principals", "principals_bp"),
            ("products", "products_bp"),
            ("public", "public_bp"),
            ("schemas", "schemas_bp"),
            ("settings", "settings_bp"),
            ("tenants", "tenants_bp"),
            ("users", "users_bp"),
            ("workflows", "workflows_bp"),
        ],
    )
    def test_blueprint_object_exists(self, blueprint_name, expected_bp_name):
        """Test that each blueprint module exports a Blueprint object.

        This ensures blueprints can be properly registered with Flask app.
        """
        module = __import__(f"src.admin.blueprints.{blueprint_name}", fromlist=[expected_bp_name])
        assert hasattr(module, expected_bp_name), f"Blueprint {blueprint_name} missing {expected_bp_name}"

        blueprint_obj = getattr(module, expected_bp_name)
        from flask import Blueprint

        assert isinstance(blueprint_obj, Blueprint), f"{expected_bp_name} is not a Flask Blueprint instance"


class TestCriticalAPIEndpoints:
    """Test that critical API endpoint functions exist and are callable."""

    def test_inventory_list_endpoint_exists(self):
        """Test inventory-list endpoint that had the import bug."""
        from src.admin.blueprints.inventory import get_inventory_list

        assert callable(get_inventory_list), "get_inventory_list should be callable"

    def test_api_health_endpoint_exists(self):
        """Test health check endpoint exists."""
        from src.admin.blueprints.api import api_health

        assert callable(api_health), "api_health should be callable"

    def test_auth_login_endpoint_exists(self):
        """Test login endpoint exists."""
        from src.admin.blueprints.auth import login

        assert callable(login), "login should be callable"
