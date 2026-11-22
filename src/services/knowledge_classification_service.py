"""Local rules and prototype embeddings, with independent per-field decisions."""
from functools import lru_cache
import re
import numpy as np
from schemas.knowledge_import import Classification
from rag.unified_lightrag_adapter import ImportFailure


@lru_cache(maxsize=512)
def term_pattern(term: str) -> re.Pattern:
    """English phrases allow whitespace/hyphens; all terms retain word boundaries."""
    escaped = re.escape(term).replace(r'\ ', r'[\s\-\u2010-\u2013]+')
    escaped = escaped.replace("'", "['’]")
    left = r'(?<![a-zA-Z0-9_])' if term[0].isascii() and term[0].isalnum() else ''
    right = r'(?![a-zA-Z0-9_])' if term[-1].isascii() and term[-1].isalnum() else ''
    return re.compile(left + escaped + right, re.I)


def category_scores(text: str, rules: dict) -> dict[str, int]:
    return {category: sum(weight for group, weight in (('strong', 3), ('weak', 1))
        for term in keywords[group] if term_pattern(term).search(text))
        for category, keywords in rules['category_keywords'].items()}


def category_evidence(text: str, rules: dict, *, context: bool = False) -> tuple[str | None, bool]:
    """Distinct keywords vote once; close competing categories remain unresolved."""
    scores = category_scores(text, rules)
    ranked = sorted(scores, key=scores.get, reverse=True)
    best, second = ranked[:2]
    minimum = 1 if context else rules['category_min_score']
    margin = 1 if context else rules['category_min_margin']
    if scores[best] >= minimum and scores[best] - scores[second] >= margin:
        return best, False
    # Strong but conflicting evidence must not be overridden by a broad heading.
    return None, scores[best] >= minimum


def subject_fragments(text: str) -> list[str]:
    """Discard citation and opponent clauses before ownership inference."""
    # Treat single line breaks inside English prose as layout wrapping.
    text = re.sub(r'(?<=[a-zA-Z])\r?\n(?=[a-zA-Z])', ' ', text)
    subjects = []
    # Split English sentences without splitting uppercase abbreviations (U.S.).
    for sentence in re.split(r'[。！？!?;；\n]|(?<=[a-z0-9])\.(?=\s+[A-Z])', text):
        subject = sentence.strip().lstrip('#>*-0123456789.、（）() ')
        subject = re.sub(r'^(?:第[一二三四五六七八九十百\d]+[章节部分]|chapter\s+\d+)\s*', '', subject, flags=re.I)
        if re.match(r'^(?:(?:据|根据|依据|按照).{0,24}(?:资料|文献|报道|报告)|according to\b|citing\b)', subject, re.I):
            continue
        # A mentioned opponent or quoted/reference material is not ownership.
        subject = re.split(r'针对|对抗|应对|打击|对手|敌方|引用|援引|参考|参照|借鉴|“|「|"|\b(?:against|opponents?|adversar(?:y|ies)|enemy|target(?:s|ed|ing)?|counter(?:s|ed|ing)?|quot(?:e|es|ed|ing)|cit(?:e|es|ed|ing)|referenc(?:e|es|ed|ing))\b', subject, maxsplit=1, flags=re.I)[0]
        if subject.strip():
            subjects.append(subject.strip())
    return subjects


def side_details(text: str, rules: dict, *, context: bool = False) -> tuple[str | None, str, list[str]]:
    countries, roles = set(), set()
    subjects = subject_fragments(text)
    for subject in subjects:
        for names, target in ((('red_terms', 'blue_terms'), countries), (('red_roles', 'blue_roles'), roles)):
            matches = [(side, match.start()) for side, key in zip(('red', 'blue'), names)
                for term in rules[key] if (match := term_pattern(term).search(subject))]
            # In prose, late country mentions cannot establish the subject.
            if matches and (context or min(start for _, start in matches) <= 12):
                target.update(side for side, _ in matches)
    evidence = countries or roles  # National ownership precedes scenario roles.
    kind = 'country' if countries else 'role'
    if len(evidence) > 1:
        return 'unknown', 'mixed', subjects
    if evidence:
        return next(iter(evidence)), kind, subjects
    if any(term_pattern(term).search(text) for term in rules['shared_terms']):
        return 'shared', 'shared', subjects
    return None, 'none', subjects


def side_evidence(text: str, rules: dict, *, context: bool = False) -> str | None:
    return side_details(text, rules, context=context)[0]


async def classify_chunk(chunk: dict, config: dict) -> dict:
    """Classify each field independently; missing evidence is resolved by the caller."""
    rules = config['classification_rules']
    content = chunk['content']
    headings = list(reversed(chunk.get('location', {}).get('heading_path', [])))
    contexts = [*headings, chunk.get('source_description', '')]
    category, conflict = category_evidence(content, rules)
    side = side_evidence(content, rules)
    reasons = []
    if category:
        reasons.append('正文类别关键词：' + category)
    elif not conflict:
        for context in contexts:
            category, conflict = category_evidence(context, rules, context=True)
            if category or conflict:
                if category:
                    reasons.append('章节/来源类别关键词：' + category)
                break
    if side is None:
        for context in contexts:
            side = side_evidence(context, rules, context=True)
            if side is not None:
                break
    if side and side != 'unknown':
        reasons.append('明确主体/通用标记：' + side)
    if not category:
        reasons.append('类别证据不足或冲突')
    if side is None or side == 'unknown':
        reasons.append('阵营证据不足或混合')
    return Classification(category=category, side=side or 'unknown',
        confidence=0.95 if category or (side and side != 'unknown') else 0,
        reason='；'.join(reasons), split_offsets=[]).model_dump(
            exclude={'category_score', 'side_score', 'classification_evidence'})


def index_models():
    """兼容旧入口，模型定义统一从 models.yml 读取。"""
    from models.lightrag import index_models as configured_models
    try:
        return configured_models()
    except ValueError as exc:
        raise ImportFailure('MODEL_UNAVAILABLE', '构建需要配置服务端模型及其密钥', 503) from exc


class HybridKnowledgeClassifier:
    """Combine evidence scores; cosine/softmax scores are not calibrated probabilities."""

    def __init__(self, config: dict, cache, prototype_cache):
        self.options = config['classification_semantic']
        self.cache, self.prototype_cache = cache, prototype_cache
        self.prototypes = None
        self.degraded = False

    async def prepare(self, chunks: list[dict]) -> None:
        """Batch the final bodies once; disk cache survives classification interruptions."""
        try:
            texts = [text for values in self.options['prototypes'].values() for text in values]
            values = await self.prototype_cache.embed(texts, context='document')
            values = values / np.linalg.norm(values, axis=1, keepdims=True)
            offset, self.prototypes = 0, {}
            for label, examples in self.options['prototypes'].items():
                self.prototypes[label] = values[offset:offset + len(examples)]
                offset += len(examples)
            await self.cache.embed([c['content'] for c in chunks
                if not c.get('classified') and not c.get('reviewed')], context='document')
        except Exception:
            self.degraded = True

    def fuse(self, vector: np.ndarray, labels: list[str], rule_scores: dict,
            rule_label: str | None) -> tuple[str | None, dict]:
        vector = vector / np.linalg.norm(vector)
        similarities = {label: float(np.mean(np.sort(self.prototypes[label] @ vector)[-2:])) for label in labels}
        raw = np.array([similarities[label] for label in labels])
        values = np.exp((raw - raw.max()) / self.options['temperature'])
        values /= values.sum()
        rules = np.array([rule_scores.get(label, 0) for label in labels], dtype=float)
        rules = rules / rules.sum() if rules.sum() else values
        weight = self.options['rule_weight']
        scores = weight * rules + (1 - weight) * values
        ranked = np.argsort(-scores)
        first, second = int(ranked[0]), int(ranked[1])
        label = labels[first]
        override = bool(rule_label and rule_label != label)
        prefix = 'override_' if override else 'min_'
        other_similarity = max(similarities[other] for other in labels if other != label)
        accepted = (similarities[label] >= self.options[prefix + 'similarity']
            and similarities[label] - other_similarity >= self.options[prefix + 'similarity_margin']
            and scores[first] >= self.options[prefix + 'score']
            and scores[first] - scores[second] >= self.options[prefix + 'margin'])
        return label if accepted else None, dict(rule=rule_label,
            rule_scores={label: rule_scores.get(label, 0) for label in labels},
            similarities={k: round(v, 4) for k, v in similarities.items()},
            scores={k: round(float(v), 4) for k, v in zip(labels, scores)},
            candidate=label, score=round(float(scores[first]), 4),
            selected=label if accepted else None,
            margin=round(float(scores[first] - scores[second]), 4),
            accepted=bool(accepted), overrode_rule=bool(accepted and override))

    async def __call__(self, chunk: dict, config: dict) -> dict:
        result = await classify_chunk(chunk, config)
        if self.degraded:
            return {**result, 'classification_evidence': {'mode': 'rules_fallback'},
                'reason': result['reason'] + '；向量服务不可用，降级规则分类'}
        try:
            rules = config['classification_rules']
            headings = list(reversed(chunk.get('location', {}).get('heading_path', [])))
            contexts = [*headings, chunk.get('source_description', '')]
            scores = category_scores(chunk['content'], rules)
            body_category, conflict = category_evidence(chunk['content'], rules)
            if not body_category and not conflict:
                for context in contexts:
                    context_category, conflict = category_evidence(context, rules, context=True)
                    if context_category or conflict:
                        scores = category_scores(context, rules)
                        break
            body = (await self.cache.embed([chunk['content']], context='document'))[0]
            rule_category = result['category'] if self.options['rule_weight'] else None
            category, category_info = self.fuse(body, list(rules['category_keywords']), scores, rule_category)
            side, kind, subjects = side_details(chunk['content'], rules)
            if side is None:
                for context in contexts:
                    side, kind, context_subjects = side_details(context, rules, context=True)
                    if side is not None:
                        subjects = context_subjects
                        break
            side_info = dict(rule=side, constraint=kind, accepted=False, score=0.0)
            if side and side != 'unknown':
                subject = (await self.cache.embed(['。'.join(subjects) or chunk['content']], context='document'))[0]
                selected, side_info = self.fuse(subject, ['red', 'blue', 'shared'], {side: 1}, side)
                side_info['constraint'] = kind
                if kind in ('country', 'shared'):
                    # Semantic similarity never reverses explicit ownership or universality.
                    side_info.update(accepted=True, selected=side, overrode_rule=False,
                        score=side_info['scores'][side])
                else:
                    side = selected or 'unknown'
            else:
                side = 'unknown'  # No subject evidence is not evidence of shared ownership.
            evidence = dict(mode='hybrid', prototype_version=self.options['prototype_version'],
                category=category_info, side=side_info)
            reason = ('规则与语义联合：类别' + (category or '证据不足')
                + f"（得分{category_info['score']:.3f}，领先{category_info['margin']:.3f}）"
                + '；阵营' + side)
            if kind == 'country':
                reason += '（明确国家归属约束）'
            if category_info['overrode_rule']:
                reason += '；语义证据达到覆盖门槛，覆盖原规则类别' + result['category']
            return {**result, 'category': category, 'side': side,
                'category_score': category_info['score'], 'side_score': side_info['score'],
                'classification_evidence': evidence, 'reason': reason}
        except Exception:
            self.degraded = True
            return {**result, 'classification_evidence': {'mode': 'rules_fallback'},
                'reason': result['reason'] + '；向量服务不可用，降级规则分类'}
