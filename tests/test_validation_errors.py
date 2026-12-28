"""A custom validator's ValueError comes back as a 422, not a 500."""

from __future__ import annotations

from fastapi.testclient import TestClient
from pydantic import BaseModel, field_validator

from app.main import create_app


class _Body(BaseModel):
    name: str

    @field_validator("name")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("name is blank")
        return value


def test_a_value_error_from_a_validator_is_a_422() -> None:
    app = create_app()

    @app.post("/test-only/validate")
    async def _validate(body: _Body) -> dict[str, str]:
        return {"name": body.name}

    response = TestClient(app, raise_server_exceptions=False).post(
        "/test-only/validate", json={"name": "  "}
    )

    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "validation_error"
    assert body["error"]["details"]["errors"][0]["ctx"] == {"error": "name is blank"}
