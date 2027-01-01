"""Ensure cross-user admin DB helpers never leak into normal code paths."""

import ast
from pathlib import Path

ALLOWED_PREFIXES = (
    "app/db/admin/",
    "app/routers/admin/",
    "app/services/admin/",
    "app/admin_agent_observability/",
    "app/admin_panel/",
)


def test_only_named_admin_modules_import_cross_user_admin_db():
    app_dir = Path(__file__).resolve().parents[2] / "app"
    offenders: list[str] = []
    for path in app_dir.rglob("*.py"):
        relative = path.relative_to(app_dir.parent).as_posix()
        if relative.startswith(ALLOWED_PREFIXES) or relative == "app/core/admin_auth.py":
            continue
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            is_admin_db_import = (
                isinstance(node, ast.ImportFrom)
                and node.module
                and node.module.startswith("app.db.admin")
            )
            if is_admin_db_import:
                offenders.append(relative)
    assert offenders == []
