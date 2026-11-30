"""Print a fresh A-03 service keypair. Writes nothing: paste the private key
into this repo's .env and the public key into inroad-sourcing's .env."""

from __future__ import annotations

import json

from app.core.service_tokens import generate_keypair


def main() -> None:
    key_id, private_key, public_key = generate_keypair()
    print("# inroad-api/.env")
    print(f"INROAD_SERVICE_TOKEN_KEY_ID={key_id}")
    print(f"INROAD_SERVICE_TOKEN_PRIVATE_KEY={private_key}")
    print()
    print("# inroad-sourcing/.env (public key only)")
    trusted = [{"issuer": "inroad-api", "subjects": ["inroad-api"], "keys": {key_id: public_key}}]
    print(f"SERVICE_AUTH_TRUSTED_ISSUERS='{json.dumps(trusted)}'")


if __name__ == "__main__":
    main()
