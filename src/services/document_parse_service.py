"""Text-only native parser adaptation, executed in a terminable process."""
import asyncio
from html.parser import HTMLParser
import json
import multiprocessing
from pathlib import Path
import re
import time
import zipfile

from rag.unified_lightrag_adapter import ImportFailure
from services.knowledge_text_service import nonsemantic_reason


class TableText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows, self.row, self.cell = [], [], None

    def handle_starttag(self, tag, attrs):
        if tag in ('td', 'th'):
            self.cell = []
            spans = dict(attrs)
            for key in ('rowspan', 'colspan'):
                if spans.get(key, '1') != '1':
                    self.cell.append(f'[{key}={spans[key]}] ')
        if tag == 'br' and self.cell is not None:
            self.cell.append(' ')

    def handle_data(self, value):
        if self.cell is not None:
            self.cell.append(value)

    def handle_endtag(self, tag):
        if tag in ('td', 'th') and self.cell is not None:
            self.row.append(''.join(self.cell).strip())
            self.cell = None
        if tag == 'tr' and self.row:
            self.rows.append(' | '.join(self.row))
            self.row = []


def table_text(html: str) -> str:
    parser = TableText()
    parser.feed(html)
    return '\n'.join(parser.rows)


def validate_docx(path: Path) -> None:
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > 10000 or sum(e.file_size for e in entries) > 256 * 1024**2:
                raise ValueError('zip budget')
            if not {'word/document.xml', '[Content_Types].xml'}.issubset(archive.namelist()):
                raise ValueError('not docx')
            actual = 0
            for entry in entries:
                name = entry.filename.replace('\\', '/')
                if name.startswith('/') or '..' in name.split('/') or ':' in name or entry.file_size > 64 * 1024**2:
                    raise ValueError('unsafe zip entry')
                if entry.flag_bits & 1:
                    raise ImportFailure('ENCRYPTED_DOCUMENT', '不支持加密文档')
                with archive.open(entry) as stream:
                    size = 0
                    while data := stream.read(1024 * 1024):
                        size += len(data)
                        actual += len(data)
                        if size > 64 * 1024**2 or actual > 256 * 1024**2:
                            raise ValueError('zip expansion')
    except (zipfile.BadZipFile, ValueError, RuntimeError) as exc:
        raise ImportFailure('INVALID_DOCUMENT', 'DOCX 结构损坏或 ZIP 超出安全预算') from exc


def parse_document(path: Path, extension: str, limits: dict, progress=None) -> dict:
    progress = progress or (lambda unit: None)
    progress(0)
    blocks, issues, pages, discarded = [], [], [], []
    if extension in ('.md', '.markdown'):
        from lightrag.parser.markdown.extract import extract_markdown, ResolvedImage
        class NoImages:
            count = 0
            def resolve(self, src):
                self.count += 1
                return ResolvedImage(kind='skip')
        resolver = NoImages()
        try:
            text = path.read_text(encoding='utf-8-sig')
        except UnicodeError as exc:
            raise ImportFailure('INVALID_DOCUMENT', 'Markdown 必须使用 UTF-8 编码') from exc
        if '\x00' in text:
            raise ImportFailure('INVALID_DOCUMENT', '文件不是有效 Markdown 文本')
        # Native image skipping also drops alt text; retain it before parsing,
        # outside fenced code, without resolving or decoding the image URI.
        prepared, fence = [], None
        for line in text.splitlines():
            marker = re.match(r'^\s*(`{3,}|~{3,})', line)
            if marker:
                fence = None if fence == marker[1][0] else marker[1][0]
            if fence is None and not marker:
                line = re.sub(r'!\[([^\]\n]*)\]\(', lambda m: m[1] + '（图片内容未解析）![](', line)
            prepared.append(line)
        text = '\n'.join(prepared)
        parsed = extract_markdown(text, image_resolver=resolver)
        for index, block in enumerate(parsed.blocks):
            progress(index + 1)
            tables = []
            def restore_table(match):
                item = parsed.tables[match[1]]
                value = table_text(item['html']) if item['kind'] == 'html' else '\n'.join(' | '.join(row) for row in item['rows'])
                tables.append(value)
                return value
            content = re.sub(r'<mdtable ref="([^"]+)"/>', restore_table, block['content'])
            content = re.sub(r'<mdequation ref="([^"]+)"/>', lambda m: '$$\n' + parsed.equations[m[1]] + '\n$$', content)
            # Native reference-style images remain verbatim. Remove their URI
            # from indexing as well; never resolve it from the filesystem.
            content = re.sub(r'!\[([^]]*)\]\[[^]]*\]', r'\1（图片内容未解析）', content)
            content = re.sub(r'^\s*\[[^]]+\]:\s*\S+.*$', '', content, flags=re.M)
            content = re.sub(r'<img\b[^>]*>', '（图片内容未解析）', content, flags=re.I)
            location = dict(structure=index + 1, heading_path=block['parent_headings'] + [block['heading']])
            offset = 0
            # Native Markdown repeats the heading in content, even for an
            # empty parent section. Retain its hierarchy only as metadata.
            if block['level'] > 0:
                heading = re.match(r'^#{1,6}[^\n]*(?:\n|$)', content)
                if heading:
                    offset = heading.end()
                    discarded.append(dict(reason='heading_only', location=location))
            for table_index, value in enumerate(tables):
                start = content.find(value, offset)
                if not value or start < 0:
                    continue
                if content[offset:start].strip():
                    blocks.append(dict(content=content[offset:start], location={**location, 'structure_offset':offset}))
                blocks.append(dict(content=value, table_rows=True, location={**location, 'table':table_index + 1, 'structure_offset':start}))
                offset = start + len(value)
            if content[offset:].strip():
                blocks.append(dict(content=content[offset:], location={**location, 'structure_offset':offset}))
        if resolver.count:
            issues.append(dict(code='IMAGES_NOT_PARSED', count=resolver.count))
    elif extension == '.docx':
        validate_docx(path)
        from docx import Document
        from lightrag.parser.docx.parse_document import _read_document_records, parse_styles_outline_levels
        from lightrag.parser.docx.numbering_resolver import NumberingResolver
        warnings = {}
        # The public heading assembler discards body positions for DOCX files
        # without w14:paraId. Reuse its native single read pass, retaining the
        # ordered paragraph/table records before heading aggregation.
        native = _read_document_records(Document(path), NumberingResolver(str(path), warnings=warnings),
            parse_styles_outline_levels(str(path)), None, warnings)
        headings, paragraph_index, table_index, section = [], 0, 0, 0
        for index, record in enumerate(native):
            progress(index + 1)
            if record.kind in ('para', 'empty_para'):
                paragraph_index += 1
            elif record.kind in ('table', 'empty_table'):
                table_index += 1
            if not record.text:
                continue
            if record.outline_level is not None:
                while headings and headings[-1][0] >= record.outline_level:
                    headings.pop()
                headings.append((record.outline_level, record.text))
                section = index + 1
                discarded.append(dict(reason='heading_only', location=dict(structure=index + 1)))
                if not record.demoted_body_text:
                    continue
            content = record.text
            if record.demoted_body_text:
                content = record.demoted_body_text if record.outline_level is not None else content + '\n' + record.demoted_body_text
            # Native DOCX embeds structured table JSON in <table> markers.
            def restore_docx_table(match):
                try:
                    data = json.loads(match[1])
                    rows = data.get('rows', data.get('data', [])) if isinstance(data, dict) else data
                    return '\n'.join(' | '.join(str(c) for c in row) for row in rows)
                except (ValueError, TypeError):
                    return match[0]
            content = re.sub(r'<table>(.*?)</table>', restore_docx_table, content, flags=re.S)
            location = dict(structure=index + 1, section=section, heading_path=[h[1] for h in headings])
            location['table' if record.kind == 'table' else 'paragraph'] = table_index if record.kind == 'table' else paragraph_index
            if record.para_id:
                location['paragraph_id'] = record.para_id
            blocks.append(dict(content=content, location=location, table_rows=record.kind == 'table'))
        if warnings:
            issues.append(dict(code='DOCX_LOCATION_DIAGNOSTICS', details=warnings))
    elif extension == '.pdf':
        import pdfplumber
        from pdfminer.pdfdocument import PDFPasswordIncorrect
        try:
            with pdfplumber.open(path) as pdf:
                if len(pdf.pages) > limits['max_pdf_pages']:
                    raise ImportFailure('DOCUMENT_LIMIT_EXCEEDED', 'PDF 页数超限')
                for index, page in enumerate(pdf.pages):
                    progress(index + 1)
                    content = page.extract_text() or ''
                    pages.append(dict(page=index + 1, characters=len(content), status='empty' if not content.strip() else 'low_text' if len(content.strip()) < 30 else 'text'))
                    if content.strip():
                        blocks.append(dict(content=content, location=dict(page=index + 1)))
                    page.close()
        except PDFPasswordIncorrect as exc:
            raise ImportFailure('ENCRYPTED_DOCUMENT', '不支持加密 PDF') from exc
        except ImportFailure:
            raise
        except Exception as exc:
            raise ImportFailure('INVALID_DOCUMENT', 'PDF 结构损坏或无法读取') from exc
        missing = [p['page'] for p in pages if p['status'] == 'empty']
        if missing:
            issues.append(dict(code='PARTIAL_TEXT_EXTRACTION', pages=missing, requires_acceptance=True))
    else:
        raise ImportFailure('UNSUPPORTED_FILE_TYPE', '请使用 Markdown、DOCX 或带文字层 PDF', 415)
    useful_blocks = []
    for block in blocks:
        reason = None if block.get('table_rows') else nonsemantic_reason(block['content'], block['location'].get('heading_path'))
        if reason:
            discarded.append(dict(reason=reason, location=block['location']))
        else:
            useful_blocks.append(block)
    blocks = useful_blocks
    if discarded:
        issues.append(dict(code='NON_SEMANTIC_CONTENT_SKIPPED', count=len(discarded)))
    characters = sum(len(b['content']) for b in blocks)
    if not characters:
        raise ImportFailure('NO_EXTRACTABLE_TEXT', '没有可导入正文，标题、页码和分隔符不单独导入；扫描资料请先在外部 OCR 后上传')
    if characters > limits['max_text_characters']:
        raise ImportFailure('DOCUMENT_LIMIT_EXCEEDED', '提取文本字符数超限')
    return dict(blocks=blocks, issues=issues, pages=pages, characters=characters, discarded=discarded)


def _parse_child(path, extension, limits, output):
    try:
        progress_path = Path(output + '.progress')
        result = dict(result=parse_document(Path(path), extension, limits,
            lambda unit: progress_path.write_text(str(unit), encoding='ascii')))
    except ImportFailure as exc:
        result = dict(error=dict(code=exc.code, message=exc.message))
    except Exception:
        result = dict(error=dict(code='INVALID_DOCUMENT', message='解析失败，请检查文档及解析依赖'))
    Path(output).write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')


async def parse_isolated(path: Path, extension: str, limits: dict) -> dict:
    import psutil
    output = path.with_suffix('.parsed.pending.json')
    progress = Path(str(output) + '.progress')
    progress.write_text('starting', encoding='ascii')
    process = multiprocessing.get_context('spawn').Process(target=_parse_child, args=(str(path), extension, limits, str(output)))
    process.start()
    started = time.monotonic()
    try:
        while process.is_alive():
            if time.monotonic() - started > limits['parse_timeout']:
                raise ImportFailure('PARSE_TIMEOUT', '文档解析超过时间预算', 503)
            if time.time() - progress.stat().st_mtime > limits['parse_unit_timeout']:
                raise ImportFailure('PARSE_TIMEOUT', '单页或结构单元解析超过时间预算', 503)
            try:
                if psutil.Process(process.pid).memory_info().rss > limits['parse_memory_bytes']:
                    raise ImportFailure('PARSE_MEMORY_LIMIT', '解析进程超过内存预算', 503)
            except psutil.NoSuchProcess:
                pass
            await asyncio.sleep(0.1)
        if process.exitcode != 0 or not output.exists():
            raise ImportFailure('PARSE_WORKER_FAILED', '解析进程异常退出', 503)
        result = json.loads(output.read_text(encoding='utf-8'))
        if 'error' in result:
            raise ImportFailure(**result['error'])
        return result['result']
    finally:
        if process.is_alive():
            process.terminate()
        process.join(timeout=5)
        process.close()
        output.unlink(missing_ok=True)
        progress.unlink(missing_ok=True)
