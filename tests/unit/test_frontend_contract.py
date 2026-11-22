"""静态入口、安全渲染与导入记录交互的必要回归检查。"""
from pathlib import Path
import re
import shutil
import subprocess

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from httpx import ASGITransport, AsyncClient
import pytest


ROOT = Path(__file__).parents[2]


@pytest.mark.asyncio
async def test_workflow_page_loads_local_assets_and_sanitizes_markdown() -> None:
    app = FastAPI()
    app.mount("/static", StaticFiles(directory=ROOT / "src/static", html=True), name="static")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        page = await client.get("/static/new_new.html")
        assert page.status_code == 200
        for element in ("stepper", "mission-brief-panel", "knowledge-modal", "knowledge-graph-page", "citation-drawer"):
            assert f'id="{element}"' in page.text
        assets = re.findall(r'(?:src|href)="(/static/[^"#]+)"', page.text)
        paths = {url.split("?", 1)[0] for url in assets}
        assert {
            "/static/scenario.js", "/static/scenario.css",
            "/static/citation.js",
            "/static/knowledge_import.js", "/static/knowledge_import.css",
            "/static/knowledge_graph.js", "/static/knowledge_graph.css",
            "/static/vendor/marked-12.0.2.min.js",
            "/static/vendor/dompurify-3.1.6.min.js",
            "/static/vendor/cytoscape-3.30.4.min.js",
        } <= paths
        for url in assets:
            assert (await client.get(url)).status_code == 200, url

    script = (ROOT / "src/static/scenario.js").read_text(encoding="utf-8")
    assert "DOMPurify.sanitize" in script
    for name in ("knowledge_import.js", "knowledge_graph.js", "citation.js"):
        source = (ROOT / "src/static" / name).read_text(encoding="utf-8")
        assert "innerHTML" not in source


@pytest.mark.parametrize("filename", ["knowledge_import.test.cjs", "knowledge_graph.test.cjs", "citation.test.cjs"])
def test_frontend_interactions(filename):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for frontend interaction regressions")
    result = subprocess.run(
        [node, "--test", str(ROOT / "tests/frontend" / filename)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
