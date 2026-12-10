"""Preflight revision f1c52c44a379 on a database at 578f77e0aae3.

Run from the checkout with DATABASE_URL pointing to the production copy:
    uv run python -m scripts.ops.preflight_booked_product_versions --evidence FILE

Each JSON array entry has tenant_id, media_buy_id, package_id, a booking-time
source reference, and its complete published terms. Each connection in the terms
records the original adapter_key, document and review policy. Apply the same
file with alembic -x booked_product_evidence=FILE upgrade head.
"""

import argparse
import json
from pathlib import Path

from sqlalchemy import text

from src.core.database.database_session import get_engine
from src.core.database.product_version_preflight import historical_bindings


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path)
    path = parser.parse_args().evidence
    with get_engine().begin() as db:
        # The connection listener already SET statement_timeout in this transaction.
        # Set transaction modes in SQL before reading, rather than changing psycopg2 session flags.
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        packages = historical_bindings(db, json.loads(path.read_text()) if path else [])
    print(f"All historical packages matched booking-time evidence ({len(packages)} total).")


if __name__ == "__main__":
    main()
