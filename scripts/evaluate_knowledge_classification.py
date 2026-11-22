"""Compare rule, vector and hybrid decisions against explicit human labels."""
import argparse
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))


def summarize(rows: list[dict], results: list[dict]) -> dict:
    report = {}
    for field in ('category', 'side'):
        accepted = [i for i, result in enumerate(results)
            if result[field] is not None and (field != 'side' or result[field] != 'unknown')]
        correct = sum(results[i][field] == rows[i][field] for i in accepted)
        final_correct = sum((result[field] if i in accepted else row['default_' + field]) == row[field]
            for i, (row, result) in enumerate(zip(rows, results)))
        report[field] = dict(automatic_coverage=len(accepted) / len(rows),
            automatic_accuracy=correct / len(accepted) if accepted else None,
            fallback_rate=1 - len(accepted) / len(rows), final_accuracy=final_correct / len(rows))
    return report


async def evaluate(rows: list[dict], semantic: bool, directory: Path) -> dict:
    from models.lightrag import index_embedding
    from services.knowledge_classification_service import classify_chunk, HybridKnowledgeClassifier
    from services.knowledge_embedding_cache import ImportEmbeddingCache
    from services.knowledge_import_service import load_config

    config = load_config()
    results = [await classify_chunk(row, config) for row in rows]
    report = dict(samples=len(rows), rules=summarize(rows, results))
    if semantic:
        embedding = index_embedding()
        cache = ImportEmbeddingCache(directory / 'bodies', config['index_model_settings'], embedding)
        prototypes = ImportEmbeddingCache(directory / 'prototypes', config['index_model_settings'], embedding)
        for name in ('vector', 'hybrid'):
            options = deepcopy(config)
            if name == 'vector':
                options['classification_semantic']['rule_weight'] = 0.0
            classifier = HybridKnowledgeClassifier(options, cache, prototypes)
            await classifier.prepare(rows)
            results = [await classifier(row, options) for row in rows]
            if classifier.degraded:
                raise RuntimeError('语义评估向量调用失败，不能把降级规则的结果当作语义结果')
            report[name] = summarize(rows, results)
        report['embedding'] = dict(submitted=cache.submitted + prototypes.submitted,
            cache_hits=cache.hits + prototypes.hits)
        report['semantic_config'] = config['classification_semantic']
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path, help='人工标注 JSONL，含 content/category/side/default_category/default_side')
    parser.add_argument('--semantic', action='store_true', help='调用配置的 embedding 服务，可能产生费用；默认仅评估本地规则')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    rows = [json.loads(line) for line in args.input.read_text(encoding='utf-8').splitlines() if line.strip()]
    if not rows:
        parser.error('标注文件不能为空')
    for row in rows:
        if (not isinstance(row.get('content'), str) or not row['content'].strip()
                or any(row.get(key) not in ('environment', 'formation', 'weapon', 'task') for key in ('category', 'default_category'))
                or any(row.get(key) not in ('red', 'blue', 'shared', 'unknown') for key in ('side', 'default_side'))):
            parser.error('标注格式错误；标准答案与文件缺省值必须分别显式提供')
    with tempfile.TemporaryDirectory(prefix='scenario-classification-eval-') as directory:
        result = asyncio.run(evaluate(rows, args.semantic, Path(directory)))
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(text + '\n', encoding='utf-8')
    else:
        print(text)


if __name__ == '__main__':
    main()
