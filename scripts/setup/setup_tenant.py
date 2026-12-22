#!/usr/bin/env python3
"""Create a tenant: the operator's command for provisioning a seller.

The serving application creates no tenant (#2260). A deployment's tenants come from here, from
a super admin in the Admin UI, or from ``scripts/setup/demo_tenant.py`` for a local demo.

Run once per tenant, by someone with database access::

    python -m scripts.setup.setup_tenant "Acme" --virtual-host sales.acme.com --adapter mock

Running it again for a tenant id, subdomain or virtual host that is already taken refuses and
changes nothing.
"""

from __future__ import annotations

import argparse
import sys

from src.adapters import gam, mock
from src.adapters.base import AdapterSettings
from src.admin.form_validation import validated_form_document
from src.core.adapter_factory import UnknownAdServerError, settings_for_edit
from src.core.database.database_session import get_db_session
from src.core.database.repositories.adapter_config import AdapterConfigRepository
from src.core.operator_errors import InvalidFormInput
from src.services.tenant_provisioning import (
    DEFAULT_CURRENCIES,
    CreatedTenant,
    TenantAlreadyExistsError,
    TenantSetup,
    create_tenant,
)

__all__ = ["DEFAULT_CURRENCIES", "CreatedTenant", "TenantAlreadyExistsError", "TenantSetup", "create_tenant", "main"]


def print_created(setup: TenantSetup, created: CreatedTenant, *, adapter_id: str) -> None:
    """Tell the operator what was created, and show the principal token, once."""
    gam_note = ""
    if adapter_id == gam.ID:
        gam_note = (
            "\n   For GAM, set the advertiser mapping in the Admin UI before this principal\n   can create media buys."
        )
    access = []
    if setup.authorized_domains:
        access.append(f"   Authorized domains: {', '.join(setup.authorized_domains)}")
    if setup.admin_email:
        access.append(f"   Admin user: {setup.admin_email}")
    access_info = "\n".join(access) if access else "   Super admins only (SUPER_ADMIN_EMAILS)"

    print(
        f"""
Tenant created.

Name:          {setup.name}
Tenant ID:     {created.tenant_id}
Virtual host:  {setup.virtual_host}
Adapter:       {adapter_id}
Currencies:    {", ".join(DEFAULT_CURRENCIES)}

Principal token for MCP/A2A/REST (principal {created.principal_id}). It is shown once; store it:

   {created.token}

Use it in the script from docs/quickstart.md step 7. A request names this tenant by
its Host ({setup.virtual_host}) or by the header x-adcp-tenant: {created.tenant_id}{gam_note}

Access control:
{access_info}

Admin UI: /tenant/{created.tenant_id} on this deployment
   (http://localhost:8000/tenant/{created.tenant_id} on the local compose stack)
   {f"Sign in as {setup.admin_email} to manage this publisher" if setup.admin_email else "Sign in with a SUPER_ADMIN_EMAILS address to manage this publisher"}

Next steps (docs/quickstart.md step 6):
1. Call the agent with the principal token above
2. Add products in the Admin UI
3. Create a principal for each further advertiser, and share each its own token

Principals represent advertisers, not the publisher.
"""
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Create a Sales Agent tenant")
    parser.add_argument("name", help='Tenant display name (e.g., "New York Times")')
    parser.add_argument("--tenant-id", help="Tenant ID (default: generated from name)")
    parser.add_argument("--subdomain", help="Subdomain (default: same as tenant ID)")
    parser.add_argument(
        "--virtual-host",
        required=True,
        help="The host this tenant is served at, port included when not the scheme's "
        'default (e.g. "nytimes.example.com" or "nytimes.example.com:8443"). The agent '
        "card publishes this string verbatim, and it is how a request names the tenant.",
    )
    # No list of ids here: the settings store refuses one this seller doesn't run (UnknownAdServerError).
    parser.add_argument("--adapter", default=mock.ID, help="Primary ad server adapter, by its id")
    parser.add_argument(
        "--gam-network-code",
        help="Google Ad Manager network code (optional - will be auto-detected from refresh token)",
    )
    parser.add_argument("--gam-refresh-token", help="Google Ad Manager OAuth refresh token")
    parser.add_argument("--authorized-domain", action="append", help="Authorized domain (can be used multiple times)")
    parser.add_argument("--admin-email", help="Initial admin email address")
    parser.add_argument("--manual-approval", action="store_true", help="Require manual approval for operations")
    parser.add_argument("--auto-approve-all", action="store_true", help="Auto-approve all creative formats")
    return parser


#: The flag that gives each setting.
_FLAGS = {
    "network_code": "--gam-network-code",
    "auth": "--gam-refresh-token",
    "manual_approval_required": "--manual-approval",
}


def _adapter_settings(args: argparse.Namespace, tenant_id: str) -> AdapterSettings:
    """The chosen ad server's settings from the command line, read as that ad server's ``Settings``.

    Raises:
        UnknownAdServerError: ``--adapter`` names no ad server this seller runs.
        InvalidFormInput: The ad server has no setting a flag gives, or refuses its value; each
            issue names the flag.
    """
    with get_db_session() as session:
        defaults = settings_for_edit(AdapterConfigRepository(session, tenant_id), chosen=args.adapter)
    given = {"network_code": args.gam_network_code, "auth": args.gam_refresh_token}
    document = {
        "manual_approval_required": args.manual_approval,
        **{name: value for name, value in given.items() if value is not None},
    }
    return validated_form_document(type(defaults), None, document, posted_as=_FLAGS)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    setup = TenantSetup(
        name=args.name,
        virtual_host=args.virtual_host,
        tenant_id=args.tenant_id,
        subdomain=args.subdomain,
        authorized_domains=tuple(args.authorized_domain) if args.authorized_domain else None,
        admin_email=args.admin_email,
        human_review_required=not args.auto_approve_all,
    )
    try:
        settings = _adapter_settings(args, setup.resolved_tenant_id)
    except UnknownAdServerError:
        parser.error(f"--adapter {args.adapter}: names no ad server this seller runs")
    except InvalidFormInput as refusal:
        parser.error(f"--adapter {args.adapter}: " + "; ".join(issue.text for issue in refusal.issues))
    if not settings.is_configured():
        print(f"Warning: {args.adapter} is not configured; configure it in the Admin UI.")

    try:
        created = create_tenant(setup, settings)
    except TenantAlreadyExistsError as exc:
        print(f"Error: {exc}. Nothing was created.", file=sys.stderr)
        return 1
    print_created(setup, created, adapter_id=args.adapter)
    return 0


if __name__ == "__main__":
    sys.exit(main())
