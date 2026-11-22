"""Separate synthetic capacity checks (no credentials or user documents)."""
import asyncio
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))


def pdf_fixture(path, page_count=3, padding=0, empty_pages=()):
    offsets = [0]
    with path.open('wb') as stream:
        stream.write(b'%PDF-1.4\n')
        def obj(number, body):
            assert number == len(offsets)
            offsets.append(stream.tell())
            stream.write(f'{number} 0 obj\n'.encode() + body + b'\nendobj\n')
        obj(1, b'<< /Type /Catalog /Pages 2 0 R >>')
        kids = ' '.join(f'{4+2*i} 0 R' for i in range(page_count))
        obj(2, f'<< /Type /Pages /Count {page_count} /Kids [{kids}] >>'.encode())
        obj(3, b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>')
        for i in range(page_count):
            pid = 4 + 2*i
            obj(pid, f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents {pid+1} 0 R >>'.encode())
            content = b'' if i in empty_pages else f'BT /F1 12 Tf 50 700 Td (Synthetic reference page {i+1}) Tj ET'.encode()
            obj(pid+1, f'<< /Length {len(content)} >>\nstream\n'.encode()+content+b'\nendstream')
        if padding:
            number = len(offsets)
            offsets.append(stream.tell())
            stream.write(f'{number} 0 obj\n<< /Length {padding} >>\nstream\n'.encode())
            remaining = padding
            while remaining:
                count = min(1024*1024, remaining)
                stream.write(b'0'*count)
                remaining -= count
            stream.write(b'\nendstream\nendobj\n')
        xref = stream.tell()
        stream.write(f'xref\n0 {len(offsets)}\n0000000000 65535 f \n'.encode())
        for offset in offsets[1:]:
            stream.write(f'{offset:010d} 00000 n \n'.encode())
        stream.write(f'trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode())


async def run():
    from starlette.datastructures import UploadFile
    from services.document_parse_service import parse_isolated
    from services.knowledge_chunk_service import prepare_chunks
    from services.knowledge_import_service import KnowledgeImportService, load_config
    from rag.unified_lightrag_adapter import ImportFailure
    root = Path(tempfile.mkdtemp(prefix='scenario-import-capacity-'))
    config = load_config()
    pdf = root / 'large.pdf'
    pdf_fixture(pdf,847,padding=26*1024**2)
    parsed = await parse_isolated(pdf,'.pdf',config)
    assert len(parsed['pages']) == 847 and len(parsed['blocks']) == 847
    md = root / 'long.md'
    md.write_text('# Synthetic\n' + '汉字说明。'*190000 + '\n' + '长行说明。'*2880,encoding='utf-8')
    parsed = await parse_isolated(md,'.md',config)
    chunks = prepare_chunks(parsed,'doc-capacity',config)
    assert parsed['characters'] > 932986 and 0 < len(chunks) < config['max_chunks']
    # No arbitrary character fallback: malformed oversized sentences have an
    # explicit limit error instead of producing apparently valid fragments.
    unpunctuated = dict(blocks=[dict(content='长行'*7200, location={})])
    try:
        prepare_chunks(unpunctuated, 'doc-unpunctuated', config)
    except ImportFailure as exc:
        assert exc.code == 'DOCUMENT_LIMIT_EXCEEDED'
    else:
        raise AssertionError('Oversized unpunctuated text was silently split')
    service = KnowledgeImportService(root/'store')
    uploads = [UploadFile(filename=f'reference-{i}.md',file=md.open('rb')) for i in range(14)]
    try:
        batch = await service.upload(uploads,'fourteen')
        assert len(batch['documents']) == 14 and batch['status'] == 'awaiting_configuration'
        print(f'PASS: {pdf.stat().st_size} byte PDF, 847 text pages; {parsed["characters"]} Markdown characters, {len(chunks)} chunks; 14-file upload; no models invoked. Temporary root: {root}')
    finally:
        for upload in uploads:
            await upload.close()
        await service.close()


if __name__ == '__main__':
    asyncio.run(run())
