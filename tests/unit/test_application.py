import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import AsyncMock

import pytest

import application
from services.knowledge_import_service import KnowledgeImportService


def test_application_import_does_not_initialize_models_or_stores(tmp_path):
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[2] / "src"))
    for name in ("DASHSCOPE_API_KEY", "OPENAI_API_KEY"):
        env.pop(name, None)
    result = subprocess.run(
        [sys.executable, "-c", "import sys; import main; "
         "assert 'agents.scenario_generator' not in sys.modules; "
         "assert 'agents.legacy_chat' not in sys.modules; "
         "assert 'agents.runtime' not in sys.modules; "
         "assert 'models.factory' not in sys.modules; "
         "assert 'rag.rag' not in sys.modules"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', [None, "import_open", "location_close"])
async def test_lifespan_releases_acquired_resources(monkeypatch, failure):
    events = []

    def record(name):
        events.append(name)
        if name == failure:
            raise RuntimeError(name)

    class Resource:
        root = True

        def __init__(self, name):
            self.name = name

        async def open(self):
            record(f"{self.name}_open")

        async def close(self):
            record(f"{self.name}_close")

    async def get_store():
        return Resource("sqlite")

    async def start():
        record("deposition_start")

    async def stop():
        record("deposition_stop")

    def create_import():
        record("import_construct")
        return Resource("import")

    monkeypatch.setattr(application, "get_conv_store", get_store)
    monkeypatch.setattr(application, "start_deposition_worker", start)
    monkeypatch.setattr(application, "stop_deposition_worker", stop)
    monkeypatch.setattr(application, "KnowledgeImportService", create_import)
    app = application.create_app()

    async def run():
        async with app.router.lifespan_context(app):
            app.state.location_service = Resource("location")
            app.state.knowledge_graph_service = Resource("graph")
            app.state.tactic_recommendation_service = object()
            record("body")

    if failure:
        with pytest.raises(RuntimeError, match=failure):
            await run()
    else:
        await run()
    assert events[-2:] == ["deposition_stop", "sqlite_close"]
    assert not hasattr(app.state, "sqlite_conn")
    assert not hasattr(app.state, "tactic_recommendation_service")
    if failure not in ("deposition_start", "import_construct"):
        assert "import_close" in events
        assert not hasattr(app.state, "knowledge_import_service")
    if "body" in events:
        assert events[-5:] == ["location_close", "graph_close", "import_close", "deposition_stop", "sqlite_close"]
        assert not hasattr(app.state, "location_service")
        assert not hasattr(app.state, "knowledge_graph_service")


@pytest.mark.asyncio
async def test_failed_import_startup_releases_ledger_and_writer(tmp_path, monkeypatch):
    service = KnowledgeImportService(root=tmp_path)
    monkeypatch.setattr(service.repo, "history", AsyncMock(side_effect=RuntimeError("history failed")))
    with pytest.raises(RuntimeError, match="history failed"):
        await service.open(start_worker=False)
    assert service.repo.conn is None
    assert service.store.writer is None
    assert not service.opened
    await service.close()
    replacement = KnowledgeImportService(root=tmp_path)
    await replacement.open(start_worker=False)
    await replacement.close()
    await replacement.open(start_worker=False)
    assert replacement.opened and not replacement.closing
    await replacement.close()
