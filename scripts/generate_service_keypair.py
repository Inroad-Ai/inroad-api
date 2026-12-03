"""Print a fresh A-03 service keypair. Writes nothing: paste the private key
into this repo's .env and the public key into inroad-sourcing's .env."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

# `uv run python scripts/...` sets sys.path[0] to this scripts directory, not
# the repository root.  Add the root explicitly so the documented direct
# command can import the application package without requiring PYTHONPATH.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.service_tokens import generate_keypair


def _read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip("'\"")
    return values


def _write_env(path: Path, updates: dict[str, str]) -> None:
    lines = path.read_text().splitlines()
    pending = dict(updates)
    for index, line in enumerate(lines):
        key = line.split("=", 1)[0].strip()
        if key in pending and not line.lstrip().startswith("#"):
            lines[index] = f"{key}='{pending.pop(key)}'"
    lines.extend(f"{key}='{value}'" for key, value in pending.items())
    path.write_text("\n".join(lines) + "\n")
    path.chmod(0o600)


def _with_api_issuer(raw: str, *, key_id: str, public_key: str) -> str:
    try:
        entries = json.loads(raw) if raw else []
    except json.JSONDecodeError as exc:
        raise SystemExit("inroad-sourcing/.env has invalid SERVICE_AUTH_TRUSTED_ISSUERS") from exc
    if not isinstance(entries, list):
        raise SystemExit("inroad-sourcing/.env SERVICE_AUTH_TRUSTED_ISSUERS must be a JSON list")
    entries = [entry for entry in entries if entry.get("issuer") != "inroad-api"]
    entries.append(
        {"issuer": "inroad-api", "subjects": ["inroad-api"], "keys": {key_id: public_key}}
    )
    return json.dumps(entries, separators=(",", ":"))


def write_local_configuration() -> None:
    """Create the local API identity and public Sourcing trust record once.

    This mode is intentionally opt-in: it writes only ignored .env files,
    refuses to rotate an existing identity, and never writes the private key
    to stdout.
    """

    root = Path(__file__).resolve().parents[1]
    api_env = root / ".env"
    sourcing_env = root.parent / "inroad-sourcing" / ".env"
    if not api_env.is_file() or not sourcing_env.is_file():
        raise SystemExit(
            "create inroad-api/.env and inroad-sourcing/.env before using --write-local"
        )

    api = _read_env(api_env)
    existing_id = api.get("INROAD_SERVICE_TOKEN_KEY_ID", "")
    existing_private = api.get("INROAD_SERVICE_TOKEN_PRIVATE_KEY", "")
    if existing_id or existing_private:
        raise SystemExit("API service identity already exists; refusing to rotate it automatically")

    key_id, private_key, public_key = generate_keypair()
    sourcing = _read_env(sourcing_env)
    _write_env(
        api_env,
        {
            "INROAD_SERVICE_TOKEN_KEY_ID": key_id,
            "INROAD_SERVICE_TOKEN_PRIVATE_KEY": private_key,
        },
    )
    _write_env(
        sourcing_env,
        {
            "SERVICE_AUTH_TRUSTED_ISSUERS": _with_api_issuer(
                sourcing.get("SERVICE_AUTH_TRUSTED_ISSUERS", ""),
                key_id=key_id,
                public_key=public_key,
            ),
            "RESEARCH_COLLECT_CALLERS": '["inroad-api"]',
            "RESEARCH_READ_CALLERS": '["inroad-api"]',
        },
    )
    print("created local API service identity and updated Sourcing public trust")


def main(argv: Sequence[str] = ()) -> None:
    parser = argparse.ArgumentParser(description="Generate Inroad API service-token keys")
    parser.add_argument(
        "--write-local",
        action="store_true",
        help="write a new local identity to ignored API/Sourcing .env files without printing it",
    )
    args = parser.parse_args(argv)
    if args.write_local:
        write_local_configuration()
        return

    key_id, private_key, public_key = generate_keypair()
    print("# inroad-api/.env")
    print(f"INROAD_SERVICE_TOKEN_KEY_ID={key_id}")
    print(f"INROAD_SERVICE_TOKEN_PRIVATE_KEY={private_key}")
    print()
    print("# inroad-sourcing/.env (public key only)")
    trusted = [{"issuer": "inroad-api", "subjects": ["inroad-api"], "keys": {key_id: public_key}}]
    print(f"SERVICE_AUTH_TRUSTED_ISSUERS='{json.dumps(trusted)}'")


if __name__ == "__main__":
    main(sys.argv[1:])
