from app.core.settings import settings
from app.jobs.admin_worker import WorkerSettings, admin_worker_ready


def test_admin_worker_has_a_dedicated_queue_and_can_start() -> None:
    assert WorkerSettings.queue_name == settings.admin_arq_queue_name
    assert admin_worker_ready in WorkerSettings.functions
