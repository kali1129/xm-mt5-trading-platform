"""Initialize the local SQLite audit database."""

from __future__ import annotations

from pathlib import Path

from persistence.sqlite_store import SQLiteAuditStore
from settings.loader import load_settings


def main() -> int:
    repo_root = Path(__file__).resolve().parents[1]
    settings = load_settings(
        mode="demo",
        config_dir=repo_root / "config",
        env_file=repo_root / ".env",
    )
    store = SQLiteAuditStore(settings.monitoring.audit_db_path)
    store.record_payload("db_initialized", "bootstrap", {"db_path": str(settings.monitoring.audit_db_path)})
    store.close()
    print(f"Initialized SQLite audit DB at {settings.monitoring.audit_db_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
