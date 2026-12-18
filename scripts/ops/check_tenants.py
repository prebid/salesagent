#!/usr/bin/env python3
"""
Quick script to check all tenants and their adapter configurations
"""

import os
import sys

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.adapters import gam
from src.core.adapter_factory import settings_of
from src.core.database.database_session import get_db_session
from src.core.database.models import AdapterConfig, SyncJob, Tenant


def check_all_tenants():
    """List all tenants and their configurations"""
    with get_db_session() as session:
        # Get all tenants with their adapter configs
        tenants_with_adapters = (
            session.query(Tenant, AdapterConfig)
            .outerjoin(AdapterConfig, Tenant.tenant_id == AdapterConfig.tenant_id)
            .order_by(Tenant.name)
            .all()
        )

        print("📋 All Tenants in Database:")
        print("=" * 80)

        for tenant, adapter_config in tenants_with_adapters:
            print(f"\nTenant: {tenant.name}")
            print(f"  ID: {tenant.tenant_id}")
            print(f"  Subdomain: {tenant.subdomain or 'None'}")
            print(f"  Ad Server: {adapter_config.adapter_type if adapter_config else 'None configured'}")
            if adapter_config and adapter_config.adapter_type == gam.ID:
                print(f"  GAM Network Code: {settings_of(gam, adapter_config).network_code}")

        print("\n" + "=" * 80)
        print(f"Total tenants: {len(tenants_with_adapters)}")

        # Check for sync status - get latest sync for each tenant
        latest_syncs = (
            session.query(SyncJob, Tenant)
            .join(Tenant, SyncJob.tenant_id == Tenant.tenant_id)
            .filter(
                SyncJob.sync_id.in_(
                    session.query(SyncJob.sync_id)
                    .filter_by(
                        sync_id=session.query(SyncJob.sync_id)
                        .filter(SyncJob.tenant_id == SyncJob.tenant_id)
                        .order_by(SyncJob.started_at.desc())
                        .limit(1)
                    )
                    .subquery()
                )
            )
            .order_by(SyncJob.started_at.desc())
            .all()
        )

        if latest_syncs:
            print("\n📊 Latest Sync Status:")
            print("=" * 80)
            for sync, tenant in latest_syncs:
                print(f"\n{tenant.name}:")
                print(f"  Status: {sync.status}")
                print(f"  Started: {sync.started_at}")
                if sync.completed_at:
                    print(f"  Completed: {sync.completed_at}")
                if sync.summary:
                    import json

                    try:
                        summary = json.loads(sync.summary) if isinstance(sync.summary, str) else sync.summary
                        print(
                            f"  Inventory: {summary.get('ad_units', 0)} ad units, "
                            f"{summary.get('custom_targeting_keys', 0)} targeting keys"
                        )
                    except:
                        print(f"  Summary: {sync.summary}")


if __name__ == "__main__":
    check_all_tenants()
