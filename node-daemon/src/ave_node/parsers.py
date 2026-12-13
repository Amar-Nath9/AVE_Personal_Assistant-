"""Deterministic, bounded document extraction."""
from io import BytesIO
import sys
import unicodedata
from zipfile import ZipFile

RAW_LIMIT = 16 * 1024**2
TEXT_LIMIT = 511 * 448 + 512
SOURCE = set(".md .txt .py .js .ts .tsx .java .kt .go .rs .c .h .cpp .cs .sh .ps1".split())
SUPPORTED = SOURCE | {".pdf", ".docx"}


def chunk_text(text):
    text = unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))
    if "\0" in text or len(text) > TEXT_LIMIT:
        raise ValueError("Invalid or oversized text")
    chunks = []
    for offset in range(0, len(text), 448):
        chunks.append(text[offset:offset + 512])
        if offset + 512 >= len(text):
            break
    return chunks


def bounded_join(blocks):
    size = 0
    result = []
    for block in blocks:
        size += len(block) + 1
        if size > TEXT_LIMIT * 4:
            raise ValueError("Extract too large")
        result.append(block)
    return "\n".join(result)


def docx_blocks(data):
    from docx import Document
    from docx.text.paragraph import Paragraph

    limit = 32 * 1024**2
    with ZipFile(BytesIO(data)) as archive:
        entries = archive.infolist()
        if len({item.filename for item in entries}) != len(entries) or sum(i.file_size for i in entries) > limit:
            raise ValueError("Invalid ZIP")
        for item in entries:
            with archive.open(item) as member:
                while block := member.read(65536):
                    limit -= len(block)
                    if limit < 0:
                        raise ValueError("Expanded ZIP too large")
    for block in Document(BytesIO(data)).iter_inner_content():
        if isinstance(block, Paragraph):
            yield block.text
        else:
            for row in block.rows:
                yield "\t".join(cell.text for cell in row.cells)


def extract(extension, data):
    if len(data) > RAW_LIMIT:
        raise ValueError("File too large")
    if extension in SOURCE:
        return data.decode("utf-8-sig")
    if extension == ".docx":
        return bounded_join(docx_blocks(data))
    if extension == ".pdf":
        import pymupdf

        with pymupdf.open(stream=data, filetype="pdf") as doc:
            if doc.needs_pass:
                raise ValueError("Encrypted PDF")
            return bounded_join(page.get_text("text", sort=True) for page in doc)
    raise ValueError("Unsupported extension")


if __name__ == "__main__":
    import json

    try:
        result = chunk_text(extract(sys.argv[1], sys.stdin.buffer.read(RAW_LIMIT + 1)))
    except Exception:
        raise SystemExit(2) from None
    sys.stdout.buffer.write(json.dumps(result).encode("ascii"))
