"""Explicit maintenance of a configured unified store; never chooses legacy data."""
import argparse
import asyncio
import os
from pathlib import Path
import sys
import json
import shutil
import hashlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))


async def prune_versions(service):
    """Offline only: the running application's writer lock excludes maintenance.

    Administrators must stop standalone graph readers as documented. No live
    publication path deletes revisions or invalidates an in-flight reader.
    """
    root = (service.root / 'versions').resolve()
    versions = sorted(root.glob('rev_*/manifest.json'), key=lambda p:p.stat().st_mtime_ns, reverse=True)
    keep = {p.parent.name for p in versions[:max(3,service.config['published_versions_retained'])]}
    current = service.store.current()
    if current:
        keep.add(current['revision'])
        keep.add(service.store.manifest().get('base_revision'))
    for path in (service.root/'staging').glob('rev_*/manifest.json'):
        keep.add(json.loads(path.read_text(encoding='utf-8')).get('base_revision'))
    for batch in await service.repo.history(limit=100000):
        if batch['status'] != 'succeeded' and not batch.get('checkpoints_removed'):
            keep.add(batch.get('revision'))
    removed = []
    for manifest in versions:
        target = manifest.parent.resolve()
        if target.parent != root:
            raise RuntimeError('版本清理目标越界')
        if target.name not in keep:
            shutil.rmtree(target)
            removed.append(target.name)
    return removed


async def run(args):
    from services.knowledge_import_service import KnowledgeImportService
    from services.unified_knowledge_store import atomic_json
    from rag.unified_lightrag_adapter import UnifiedLightRAGAdapter
    if not os.getenv('SCENARIO_UNIFIED_RAG_ROOT'):
        raise SystemExit('必须显式设置 SCENARIO_UNIFIED_RAG_ROOT')
    service = KnowledgeImportService()
    await service.open(start_worker=False)
    try:
        if args.command == 'cleanup':
            print(await service.cleanup_expired())
            print('清理过期版本：', await prune_versions(service))
        else:
            manifest = service.store.manifest(args.revision)
            path = service.store.revision_path(args.revision)
            UnifiedLightRAGAdapter.validate(path, manifest)
            for name, checksum in manifest['files'].items():
                if Path(name).name != name or hashlib.sha256((path/name).read_bytes()).hexdigest() != checksum:
                    raise RuntimeError('回退版本文件摘要不符')
            atomic_json(service.root / 'current.json', dict(revision=args.revision, import_id=manifest['import_id']))
            print('已切换统一图谱发布指针；生产检索注册不变。')
    finally:
        await service.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('cleanup')
    sub.add_parser('rollback').add_argument('revision')
    asyncio.run(run(parser.parse_args()))
