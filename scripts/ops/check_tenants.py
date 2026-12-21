#!/usr/bin/env python3
"""
Quick script to check all tenants and their adapter configurations
"""

import json
import os
import sys

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.adapters import gam
from src.core.adapter_factory import seller_ad_servers
from src.core.database.repositories.adapter_config import read_active_sellers
from src.core.database.repositories.uow import SyncJobUoW


def check_all_tenants():
    """List all tenants and their configurations, then each tenant's latest sync."""
    rows = sorted(read_active_sellers(include_inactive=True), key=lambda row: row[1])

    print("📋 All Tenants in Database:")
    print("=" * 80)

    # Each tenant's ad server or its refusal, read once: a tenant the factory refuses is printed
    # with its code, and the others are still checked.
    sellers = seller_ad_servers(rows)
    serving = {seller.tenant_id: seller for seller in sellers.serving}
    refused = {seller.tenant_id: seller for seller in sellers.refused}

    for tenant_id, name, adapter_config in rows:
        print(f"\nTenant: {name}")
        print(f"  ID: {tenant_id}")
        print(f"  Ad Server: {adapter_config.adapter_type if adapter_config else 'None configured'}")
        if tenant_id in refused:
            print(f"  Refused: {refused[tenant_id].code}")
            continue
        settings = serving[tenant_id].account.settings
        if isinstance(settings, gam.Settings):
            print(f"  GAM Network Code: {settings.network_code}")

    print("\n" + "=" * 80)
    print(f"Total tenants: {len(rows)}")

    # Each tenant's own latest sync, newest first.
    latest_syncs = []
    for tenant_id, name, _config in rows:
        with SyncJobUoW(tenant_id) as uow:
            assert uow.sync_jobs is not None
            job = uow.sync_jobs.latest()
            if job is not None:
                latest_syncs.append((name, job.status, job.started_at, job.completed_at, job.summary))
    latest_syncs.sort(key=lambda sync: sync[2], reverse=True)

    if latest_syncs:
        print("\n📊 Latest Sync Status:")
        print("=" * 80)
        for name, status, started_at, completed_at, summary in latest_syncs:
            print(f"\n{name}:")
            print(f"  Status: {status}")
            print(f"  Started: {started_at}")
            if completed_at:
                print(f"  Completed: {completed_at}")
            if summary:
                print(f"  Summary: {json.dumps(json.loads(summary))}")


if __name__ == "__main__":
    check_all_tenants()
