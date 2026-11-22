"""Isolated browser acceptance server; only synthetic content and fake models."""
import argparse
from contextlib import asynccontextmanager
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))


def main():
    import numpy as np
    import uvicorn
    from fastapi import FastAPI
    from fastapi.staticfiles import StaticFiles
    from lightrag.utils import EmbeddingFunc
    from api.knowledge_import_routes import router
    from api.knowledge_graph_routes import router as graph_router
    from services.knowledge_import_service import KnowledgeImportService
    from services.knowledge_classification_service import classify_chunk
    from services.knowledge_graph_service import KnowledgeGraphService
    from schemas.knowledge_graph import GraphConfig
    args_parser = argparse.ArgumentParser()
    args_parser.add_argument('--port', type=int, default=8767)
    args_parser.add_argument('--semantic', action='store_true', help='用合成向量验证联合分类及正文向量复用')
    args = args_parser.parse_args()
    root = Path(tempfile.mkdtemp(prefix='scenario-import-browser-'))
    from services.knowledge_import_service import load_config
    config = load_config()
    if args.semantic:
        config['index_model_settings']['dimensions'] = 8
    labels = list(config['classification_semantic']['prototypes'])
    prototypes = {text: np.eye(8)[labels.index(label)]
        for label, texts in config['classification_semantic']['prototypes'].items() for text in texts}
    async def llm(prompt, **kwargs):
        if kwargs.get('response_format', {}).get('type') in ('json_schema', 'json_object'):
            return json.dumps(dict(entities=[
                dict(name='Sample A', type='concept', description='A.'),
                dict(name='Sample B', type='concept', description='B.')],
                relationships=[dict(source='Sample A', target='Sample B', keywords='reference', description='A references B.')]))
        return 'entity<|#|>Sample A<|#|>concept<|#|>A.\nentity<|#|>Sample B<|#|>concept<|#|>B.\nrelation<|#|>Sample A<|#|>Sample B<|#|>reference<|#|>A references B.\n<|COMPLETE|>'
    async def embedding(texts, **kwargs):
        if args.semantic:
            return np.array([prototypes.get(text, np.eye(8)[0]) for text in texts])
        return np.array([[1.,0.5,0.25,0.1] for _ in texts])
    async def classify(chunk, config):
        if chunk.get('source_description') == 'synthetic-classification-failure':
            from rag.unified_lightrag_adapter import ImportFailure
            raise ImportFailure('CLASSIFICATION_INVALID_RESPONSE', '合成故障：自动分类尚未完成，请重试自动处理', 503)
        return await classify_chunk(chunk, config)
    service = KnowledgeImportService(root, config=config, classifier=classify_chunk if args.semantic else classify,
        model_provider=lambda: (llm, EmbeddingFunc(embedding_dim=8 if args.semantic else 4, max_token_size=2048, func=embedding)))
    graph = KnowledgeGraphService(GraphConfig(mode='unified'))
    graph.publication_root = str(root)
    @asynccontextmanager
    async def lifespan(app):
        await service.open()
        if args.semantic:
            from starlette.datastructures import UploadFile
            from schemas.knowledge_import import StartCommand
            with (root / 'browser-sample.md').open('rb') as stream:
                batch = await service.upload([UploadFile(stream, filename='browser-sample.md')], 'browser-semantic')
            await service.command(batch['import_id'], 'start', StartCommand(expected_version=batch['version'],
                preview_before_build=True, documents=[dict(document_id=batch['documents'][0]['document_id'],
                    classification_mode='auto', category='task', side='blue')]))
        yield
        await service.close()
        await graph.close()
    app = FastAPI(lifespan=lifespan)
    app.state.knowledge_import_service = service
    app.state.knowledge_graph_service = graph
    app.include_router(router)
    app.include_router(graph_router)
    app.mount('/static', StaticFiles(directory=Path(__file__).resolve().parents[1] / 'src/static'))
    @app.get('/api/scenarios')
    async def scenarios():
        return []
    @app.get('/api/get_knowledge_bases')
    async def bases():
        return []
    @app.get('/api/knowledge_deduplication')
    async def dedup():
        return {'enabled': True}
    @app.get('/api/health')
    async def health():
        return {'status': 'ok'}
    (root / 'browser-sample.md').write_text('# 地形资料\n\n## 一\n\n通用地形和能见度资料。\n\n## 二\n\n山脉影响通行。\n\n<script>alert("xss")</script>'
        if args.semantic else '# Synthetic reference\n\nSample A references Sample B.\n\n<script>alert("xss")</script>', encoding='utf-8')
    print(f'Synthetic-only workspace: {root}', flush=True)
    uvicorn.run(app, host='127.0.0.1', port=args.port)


if __name__ == '__main__':
    main()
