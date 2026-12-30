"""Database configuration - PostgreSQL only.

Production exclusively uses PostgreSQL. No SQLite support.
This aligns with our principle: "No fallbacks - if it's in our control, make it work."
"""

from typing import Any
from urllib.parse import urlparse

from src.core.config import get_settings

_SQLALCHEMY_SCHEME = "postgresql+psycopg2"
_POSTGRES_SCHEMES = {"postgres", "postgresql", _SQLALCHEMY_SCHEME}


def sqlalchemy_url(dsn: str) -> str:
    """Select psycopg2 for SQLAlchemy 2.1 while keeping libpq DSNs driver-neutral."""
    scheme, separator, address = dsn.partition("://")
    if not separator or scheme not in _POSTGRES_SCHEMES:
        raise ValueError("Expected a PostgreSQL connection URL")
    # Preserve percent-encoded credentials, socket paths and connection options verbatim.
    return f"{_SQLALCHEMY_SCHEME}://{address}"


class DatabaseConfig:
    """PostgreSQL database configuration, read off the settings."""

    @staticmethod
    def get_db_config() -> dict[str, Any]:
        """The connection parameters: DATABASE_URL when set, the DB_* fields otherwise."""
        db = get_settings().database
        if db.database_url:
            return DatabaseConfig._parse_database_url(db.database_url)

        return {
            "type": "postgresql",
            "host": db.db_host,
            "port": db.db_port,
            "database": db.db_name,
            "user": db.db_user,
            "password": db.db_password,
            "sslmode": db.db_sslmode,
        }

    @staticmethod
    def _parse_database_url(url: str) -> dict[str, Any]:
        """Parse DATABASE_URL into configuration dict.

        Supports both TCP connections and Cloud SQL socket connections:
        - TCP: postgresql://user:pass@host:port/dbname
        - Cloud SQL: postgresql://user:pass@/dbname?host=/cloudsql/project:region:instance
        """
        from urllib.parse import parse_qs

        parsed = urlparse(url)

        if parsed.scheme not in _POSTGRES_SCHEMES:
            raise ValueError(
                f"Unsupported database scheme: {parsed.scheme}. Only PostgreSQL is supported. Use 'postgresql://' URLs."
            )

        # Parse query string for socket path (Cloud SQL format)
        query_params = parse_qs(parsed.query)
        socket_path = query_params.get("host", [None])[0]

        # Determine host - use socket path if no hostname (Cloud SQL style)
        host = parsed.hostname
        if not host and socket_path:
            # Cloud SQL socket connection
            host = socket_path
        elif not host:
            raise ValueError(
                "DATABASE_URL missing host. Use either:\n"
                "  - TCP: postgresql://user:pass@HOST:5432/dbname\n"
                "  - Cloud SQL socket: postgresql://user:pass@/dbname?host=/cloudsql/PROJECT:REGION:INSTANCE"
            )

        return {
            "type": "postgresql",
            "host": host,
            "port": parsed.port or 5432,
            "database": parsed.path.lstrip("/"),
            "user": parsed.username,
            "password": parsed.password or "",
            "sslmode": "require" if "sslmode=require" in url else "prefer",
        }

    @staticmethod
    def get_connection_string() -> str:
        """Get connection string for SQLAlchemy.

        Handles both TCP and Unix socket connections:
        - TCP: postgresql+psycopg2://user:pass@host:port/dbname?sslmode=...
        - Unix socket: postgresql+psycopg2://user:pass@/dbname?host=/path/to/socket
        """
        config = DatabaseConfig.get_db_config()

        password = config["password"]
        if password:
            auth = f"{config['user']}:{password}"
        else:
            auth = config["user"]

        host = config["host"]

        # Check if host is a Unix socket path (starts with /)
        if host.startswith("/"):
            # Unix socket: put path in query string, not in authority
            address = f"{auth}@/{config['database']}?host={host}"
        else:
            # TCP connection: standard format
            address = f"{auth}@{host}:{config['port']}/{config['database']}?sslmode={config['sslmode']}"
        return sqlalchemy_url(f"postgresql://{address}")


class DatabaseConnection:
    """PostgreSQL database connection wrapper."""

    def __init__(self):
        self.config = DatabaseConfig.get_db_config()
        self.connection: Any | None = None

    def connect(self):
        """Connect to PostgreSQL database."""
        import psycopg2
        import psycopg2.extras

        self.connection = psycopg2.connect(
            host=self.config["host"],
            port=self.config["port"],
            database=self.config["database"],
            user=self.config["user"],
            password=self.config["password"],
            sslmode=self.config["sslmode"],
            cursor_factory=psycopg2.extras.DictCursor,
        )

        return self.connection

    def execute(self, query: str, params: tuple | None = None):
        """Execute a query with parameter substitution."""
        if self.connection is None:
            raise RuntimeError("Connection not established. Call connect() first.")
        cursor = self.connection.cursor()

        if params:
            cursor.execute(query, params)
        else:
            cursor.execute(query)

        return cursor

    def cursor(self):
        """Get a database cursor."""
        if self.connection is None:
            raise RuntimeError("Connection not established. Call connect() first.")
        return self.connection.cursor()

    def commit(self):
        """Commit the current transaction."""
        if self.connection:
            self.connection.commit()

    def close(self):
        """Close database connection."""
        if self.connection:
            self.connection.close()

    def __enter__(self):
        """Enter context manager."""
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Exit context manager and close connection."""
        self.close()
        return False


def get_db_connection() -> DatabaseConnection:
    """Get a PostgreSQL database connection using current configuration."""
    conn = DatabaseConnection()
    conn.connect()
    return conn
