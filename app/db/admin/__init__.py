"""Cross-user admin data access.

Only routers/services/jobs named ``admin`` may import this package. A test
enforces that boundary because standard user queries must always use user_id.
"""
