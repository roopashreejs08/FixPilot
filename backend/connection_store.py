
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any


# --------------------------------------------------
# Configuration
# --------------------------------------------------

BACKEND_DIR = Path(__file__).resolve().parent
DEFAULT_STORE_PATH = BACKEND_DIR / "data" / "connections.json"

# Only these fields may be persisted.
ALLOWED_FIELDS = {
    "repository_id",
    "repository_name",
    "owner",
    "account",
    "installation_id",
}


# --------------------------------------------------
# Internal helpers
# --------------------------------------------------

def _store_path(storage_path: str | Path | None = None) -> Path:
    """Resolve the metadata store path."""

    if storage_path is None:
        return DEFAULT_STORE_PATH

    return Path(storage_path).expanduser().resolve()


def _read_connections(path: Path) -> dict[str, dict[str, Any]]:
    """Read stored connections, returning an empty store if absent."""

    if not path.exists():
        return {}

    try:
        with path.open("r", encoding="utf-8") as file:
            data = json.load(file)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"Connection metadata file contains invalid JSON: {path}"
        ) from exc

    if not isinstance(data, dict):
        raise RuntimeError("Connection metadata must be a JSON object.")

    connections = data.get("connections", {})

    if not isinstance(connections, dict):
        raise RuntimeError("'connections' must be a JSON object.")

    return connections


def _write_connections(
    path: Path,
    connections: dict[str, dict[str, Any]],
) -> None:
    """Write metadata atomically to reduce the risk of file corruption."""

    path.parent.mkdir(parents=True, exist_ok=True)

    payload = {
        "schema_version": 1,
        "connections": connections,
    }

    temporary_path = None

    try:
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=".connections-",
            suffix=".tmp",
            delete=False,
        ) as file:
            temporary_path = Path(file.name)
            json.dump(payload, file, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())

        os.replace(temporary_path, path)

    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def _validate_connection(connection: dict[str, Any]) -> dict[str, Any]:
    """Validate and sanitize GitHub connection metadata."""

    if not isinstance(connection, dict):
        raise TypeError("connection must be a dictionary")

    missing = ALLOWED_FIELDS - connection.keys()

    if missing:
        raise ValueError(
            "Missing required connection fields: "
            + ", ".join(sorted(missing))
        )

    clean = {
        field: connection[field]
        for field in ALLOWED_FIELDS
    }

    for field in ("repository_name", "owner", "account"):
        value = clean[field]

        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} must be a non-empty string")

        clean[field] = value.strip()

    for field in ("repository_id", "installation_id"):
        value = clean[field]

        if (
            isinstance(value, bool)
            or not isinstance(value, (int, str))
            or not str(value).strip().isdigit()
            or int(value) <= 0
        ):
            raise ValueError(f"{field} must be a positive integer")

        clean[field] = int(value)

    return clean


# --------------------------------------------------
# Save connection metadata
# --------------------------------------------------

def save_connection(
    connection: dict[str, Any],
    storage_path: str | Path | None = None,
) -> dict[str, Any]:
    """
    Save or update a repository connection.

    Accepts the metadata returned by GitHub authentication.
    Tokens and private keys are deliberately not persisted.
    """

    clean = _validate_connection(connection)
    path = _store_path(storage_path)

    connections = _read_connections(path)
    repository_key = str(clean["repository_id"])

    existing = connections.get(repository_key, {})
    now = datetime.now(timezone.utc).isoformat()

    record = {
        **clean,
        "status": "connected",
        "created_at": existing.get("created_at", now),
        "last_verified_at": now,
    }

    connections[repository_key] = record
    _write_connections(path, connections)

    return record.copy()


# --------------------------------------------------
# Retrieve one connection
# --------------------------------------------------

def get_connection(
    repository_id: int | str,
    storage_path: str | Path | None = None,
) -> dict[str, Any] | None:
    """Return metadata for one repository, or None if not found."""

    if (
        isinstance(repository_id, bool)
        or not str(repository_id).isdigit()
        or int(repository_id) <= 0
    ):
        raise ValueError("repository_id must be a positive integer")

    path = _store_path(storage_path)
    connections = _read_connections(path)

    record = connections.get(str(int(repository_id)))

    return record.copy() if record is not None else None


# --------------------------------------------------
# List saved connections
# --------------------------------------------------

def list_connections(
    storage_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Return all saved repository connections."""

    path = _store_path(storage_path)
    connections = _read_connections(path)

    return [
        record.copy()
        for record in connections.values()
    ]


# --------------------------------------------------
# Remove a connection
# --------------------------------------------------

def remove_connection(
    repository_id: int | str,
    storage_path: str | Path | None = None,
) -> bool:
    """Remove a saved connection. Return False if it does not exist."""

    if (
        isinstance(repository_id, bool)
        or not str(repository_id).isdigit()
        or int(repository_id) <= 0
    ):
        raise ValueError("repository_id must be a positive integer")

    path = _store_path(storage_path)
    connections = _read_connections(path)
    repository_key = str(int(repository_id))

    if repository_key not in connections:
        return False

    del connections[repository_key]
    _write_connections(path, connections)

    return True
