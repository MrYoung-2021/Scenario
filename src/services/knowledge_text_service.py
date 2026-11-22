"""Deterministic text structure shared by parsing, chunking and classification."""
import re


_PARAGRAPH = re.compile(r'\n[ \t]*\n(?:[ \t]*\n)*')
_ENDING = re.compile(r'[。！？!?]+|(?<!\.)\.(?!\.)')
_CLOSERS = '\"\'”’」』）)]»'
_ABBREVIATIONS = {'mr', 'mrs', 'ms', 'dr', 'prof', 'etc', 'e.g', 'i.e', 'no', 'fig', 'vs'}


def nonsemantic_reason(content: str, heading_path: list[str] | None = None) -> str | None:
    """Discard explicit structural noise, never short facts merely for being short."""
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    if not lines:
        return 'empty'
    if len(lines) == 1 and lines[0] in (heading_path or []):
        return 'heading_only'
    if all(re.fullmatch(r'#{1,6}\s+.+', line) for line in lines):
        return 'heading_only'
    if all(re.fullmatch(r'(?:第\s*[一二三四五六七八九十百零〇\d]+\s*[章节篇部](?:\s+[^。！？!?]{1,30})?|目\s*录)', line) for line in lines):
        return 'heading_only'
    if all(re.fullmatch(r'(?:[-_*#=─━—·.][ \t]*){3,}', line) for line in lines):
        return 'separator_only'
    if all(re.fullmatch(r'(?:第\s*\d+\s*页|[-—–]\s*\d+\s*[-—–]|page\s+\d+(?:\s+of\s+\d+)?)', line, re.I) for line in lines):
        return 'page_marker'
    if all(re.fullmatch(r'.+?(?:\.{3,}|…{2,}|·{3,})\s*\d+', line) for line in lines):
        return 'contents_entry'
    if all(line == '（图片内容未解析）' for line in lines):
        return 'image_placeholder'
    return None


def paragraph_offsets(content: str) -> list[int]:
    """Blank lines delimit paragraphs; a soft line wrap does not."""
    return [match.end() for match in _PARAGRAPH.finditer(content) if match.end() < len(content)]


def sentence_offsets(content: str) -> list[int]:
    """Keep sentence punctuation/closing quotes on the preceding span."""
    offsets = []
    for match in _ENDING.finditer(content):
        end = match.end()
        if match[0].startswith('.'):
            # Decimal numbers, domains, abbreviations and list numbering are
            # not sentence endings. Never split inside a word or number.
            if end < len(content) and not (content[end].isspace() or content[end] in _CLOSERS):
                continue
            prefix = content[max(0, match.start() - 64):match.start()]
            word = re.search(r'([A-Za-z.]+)$', prefix)
            if word and (word[1].lower() in _ABBREVIATIONS or (len(word[1]) == 1 and word[1].isupper())):
                continue
            if (match.start() < 64 or '\n' in prefix) and re.fullmatch(r'\s*\d+', prefix.rsplit('\n', 1)[-1]):
                continue
        while end < len(content) and content[end] in _CLOSERS:
            end += 1
        while end < len(content) and content[end].isspace():
            end += 1
        if end < len(content):
            offsets.append(end)
    return sorted(set(offsets))


def semantic_split_offsets(content: str) -> list[int]:
    return sorted(set(paragraph_offsets(content) + sentence_offsets(content)))
