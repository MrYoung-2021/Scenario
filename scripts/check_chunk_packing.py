"""Read-only packing statistics; optional, bounded live comparison in temp stores."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import subprocess
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))


async def live_variant(directory: Path) -> None:
    from models.lightrag import index_models
    from rag.unified_lightrag_adapter import CONTRACT, UnifiedLightRAGAdapter, digest
    from services.knowledge_index_metrics import IndexCallMetrics

    request = json.loads((directory / 'comparison_input.json').read_text(encoding='utf-8'))
    chunks, config = request['chunks'], request['config']
    llm, embedding = index_models()
    documents = {'doc-sample': dict(content='\n\n'.join(c['content'] for c in chunks),
        chunks=chunks, track_id='packing-comparison')}
    manifest = dict(contract=CONTRACT, documents=documents, fingerprint=digest(documents))
    metrics = IndexCallMetrics(llm)
    adapter = UnifiedLightRAGAdapter(directory, manifest, llm=metrics.call,
        embedding=embedding, extraction_config=config)
    try:
        await adapter.build()
        counts = adapter.validate(directory, manifest)
        result = dict(status='succeeded', chunks=len(chunks), counts=counts, **metrics.summary())
    except Exception as exc:
        # Do not echo provider bodies or credentials into the report.
        result = dict(status='failed', error_type=type(exc).__name__,
            status_code=getattr(exc, 'status_code', None), **metrics.summary())
    (directory / 'comparison_result.json').write_text(json.dumps(result), encoding='utf-8')


def live_comparison(sample: list[dict], config: dict, root: Path) -> dict:
    import networkx as nx
    from services.knowledge_chunk_service import pack_classified_chunks

    variants = dict(before=sample, after=pack_classified_chunks(sample, config['chunk_packing'])[0])
    output, graphs = {}, {}
    for name, chunks in variants.items():
        # Bound the whole child process: native worker shutdown can otherwise
        # outlive asyncio.wait_for cancellation while an HTTP request hangs.
        directory = root / name
        directory.mkdir()
        (directory / 'comparison_input.json').write_text(json.dumps(dict(chunks=chunks, config=config)), encoding='utf-8')
        started, timed_out = time.monotonic(), False
        with (directory / 'worker.log').open('w', encoding='utf-8') as log:
            try:
                subprocess.run([sys.executable, str(Path(__file__).resolve()), '--worker', str(directory)],
                    stdout=log, stderr=subprocess.STDOUT, timeout=180, check=False)
            except subprocess.TimeoutExpired:
                timed_out = True
        result_path = directory / 'comparison_result.json'
        output[name] = json.loads(result_path.read_text(encoding='utf-8')) if result_path.exists() else dict(
            status='failed', error_type='TimeoutError' if timed_out else 'WorkerFailed',
            duration_ms=round((time.monotonic() - started) * 1000), llm_token_usage=None)
        if output[name]['status'] != 'succeeded':
            break
        graphs[name] = nx.read_graphml(directory / 'graph_chunk_entity_relation.graphml')
    if len(graphs) == 2:
        before, after = graphs['before'], graphs['after']
        before_edges = {tuple(sorted(edge)) for edge in before.edges}
        after_edges = {tuple(sorted(edge)) for edge in after.edges}
        output['quality_review'] = dict(
            shared_entities=sorted(set(before) & set(after)),
            before_only_entities=sorted(set(before) - set(after)),
            after_only_entities=sorted(set(after) - set(before)),
            shared_relationships=sorted(before_edges & after_edges),
            before_only_relationships=sorted(before_edges - after_edges),
            after_only_relationships=sorted(after_edges - before_edges),
            note='名称差异不等于事实丢失；需结合两份 GraphML 描述与 sample.json 原文人工核对。')
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description='只读统计最终短块；--live 才调用模型，所有建库写入临时目录。')
    parser.add_argument('--manifest', type=Path, required=True, help='现有统一库 manifest.json（只读）')
    parser.add_argument('--live', action='store_true', help='对首份可合并资料的小样本进行真实模型对照，会消耗额度')
    parser.add_argument('--sample-chunks', type=int, choices=range(2, 9), default=4)
    args = parser.parse_args()
    root = Path(tempfile.mkdtemp(prefix='scenario-packing-comparison-'))
    os.environ['SCENARIO_LOG_DIR'] = str(root / 'logs')
    from services.knowledge_chunk_service import pack_classified_chunks
    from services.knowledge_import_service import load_config

    config = load_config()
    manifest = json.loads(args.manifest.read_text(encoding='utf-8'))
    report, sample = dict(documents=[], live=None), None
    for doc in manifest['documents'].values():
        if Path(doc.get('name', '')).suffix.lower() not in ('.md', '.markdown'):
            continue
        chunks = doc['chunks']
        packed, stats = pack_classified_chunks(chunks, config['chunk_packing'])
        report['documents'].append(dict(name=doc.get('name'), **stats))
        if sample is None:
            candidate = next((c for c in packed if len(c.get('packed_from', [])) >= 2), None)
            if candidate:
                ids = set(candidate['packed_from'][:args.sample_chunks])
                sample = [c for c in chunks if c['chunk_id'] in ids]
    if args.live:
        if sample is None:
            parser.error('资料中没有适合对照的已确认相邻短块')
        (root / 'sample.json').write_text(json.dumps(sample, ensure_ascii=False, indent=2), encoding='utf-8')
        report['live'] = live_comparison(sample, config, root)
    path = root / 'report.json'
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    # Full quality details stay in the artifact; stdout is concise.
    summary = {**report, 'live': {k: v for k, v in (report['live'] or {}).items() if k != 'quality_review'}}
    print(json.dumps(dict(report=str(path), **summary), ensure_ascii=False, indent=2))
    if args.live and any(v.get('status') == 'failed' for v in report['live'].values()):
        raise SystemExit(1)


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--worker':
        asyncio.run(live_variant(Path(sys.argv[2])))
    else:
        main()
