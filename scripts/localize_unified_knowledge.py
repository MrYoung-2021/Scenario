"""离线中文化已发布统一图谱；只使用显式根目录、现有模型及同一写者锁。"""
import argparse
import asyncio
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from models.lightrag import index_models
from services.knowledge_import_service import KnowledgeImportService
from services.knowledge_localization_service import KnowledgeLocalizationService
from rag.unified_lightrag_adapter import ImportFailure


async def run(args) -> None:
    if not os.getenv('SCENARIO_UNIFIED_RAG_ROOT'):
        raise ValueError('必须显式设置 SCENARIO_UNIFIED_RAG_ROOT，并停止应用及独立读写任务')
    service = KnowledgeImportService()
    if args.translation_model:
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,127}', args.translation_model):
            raise ValueError('翻译模型名称格式无效')
        service.config['chat_model_name'] = args.translation_model
    # Acquire only the shared writer lock; never open/migrate/reconcile the ledger.
    service.store.acquire()
    try:
        provider_llm, embedding = index_models(chat_model_name=args.translation_model)
        async def llm(prompt: str, **kwargs) -> str:
            if args.disable_thinking:
                kwargs['extra_body'] = {'enable_thinking': False}
            if args.reasoning_effort:
                kwargs['reasoning_effort'] = args.reasoning_effort
            return await provider_llm(prompt, **kwargs)
        service.config['localization_generation_options'] = {'enable_thinking': False} if args.disable_thinking else {}
        if args.reasoning_effort:
            service.config['localization_generation_options']['reasoning_effort'] = args.reasoning_effort
        localizer = KnowledgeLocalizationService(service.store, llm, embedding,
            service.config['index_model_settings'], concurrency=args.concurrency, batch_size=args.batch_size,
            report=lambda message: print(message, flush=True), display_only=args.display_only)
        timestamp = datetime.now().strftime('%Y%m%d-%H%M%S')
        backup = Path(args.backup_directory) if args.backup_directory else service.root.parent / 'Scenario-backups' / ('unified-' + timestamp)
        work, state = localizer.prepare(backup, args.resume)
        manifest = await localizer.run(work, state, publish=args.publish)
        print(json.dumps(dict(revision=manifest['revision'], base_revision=manifest['base_revision'],
            backup=state['backup'], published=service.store.current()['revision'] == manifest['revision'],
            counts=manifest['counts'], localization=manifest.get('localization'),
            display_localization=manifest.get('display_localization')), ensure_ascii=False, indent=2))
    finally:
        service.store.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--resume', help='恢复输出的 rev_完整中文化版本ID')
    parser.add_argument('--publish', action='store_true', help='完整验证通过后原子发布')
    parser.add_argument('--display-only', action='store_true', help='补译节点名称与类型的展示字段，保留原生名称及全部向量')
    parser.add_argument('--backup-directory', help='首次执行时的完整备份目录，必须在统一根目录外')
    parser.add_argument('--concurrency', type=int, default=4)
    parser.add_argument('--batch-size', type=int, default=32)
    parser.add_argument('--translation-model', help='仅本进程使用的同供应商翻译模型；保留原 embedding 配置')
    parser.add_argument('--disable-thinking', action='store_true', help='对支持此参数的翻译模型关闭思考模式')
    parser.add_argument('--reasoning-effort', choices=('low', 'high', 'max'), help='对支持此参数的翻译模型设置推理强度')
    try:
        asyncio.run(run(parser.parse_args()))
    except Exception as exc:
        # Provider exception messages can contain request bodies; only emit the error class.
        detail = str(exc) if isinstance(exc, (ValueError, ImportFailure)) else f'供应商/系统状态码 {getattr(exc, "status_code", "不可用")}'
        print(f'中文化未完成：{type(exc).__name__}：{detail}。原指针保留（如指针已切换可对账）；断点保留。', file=sys.stderr)
        for frame in traceback.extract_tb(exc.__traceback__):
            if Path(frame.filename).name in ('localize_unified_knowledge.py', 'knowledge_localization_service.py'):
                print(f'定位：{Path(frame.filename).name}:{frame.lineno} {frame.name}', file=sys.stderr)
        sys.exit(1)
