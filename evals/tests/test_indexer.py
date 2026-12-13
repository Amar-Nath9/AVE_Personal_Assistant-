import pytest
from ave_node.parsers import chunk_text, extract

@pytest.mark.parametrize(("size", "lengths"), [(0, []), (512, [512]), (513, [512, 65])])
def test_chunk(size, lengths):
    assert [len(x) for x in chunk_text("a" * size)] == lengths

def test_parse():
    assert chunk_text(extract(".md", b"e\xcc\x81\r\n")) == ["é\n"]


def test_incremental_scan(tmp_path):
    import json
    from uuid import uuid4

    from ave_node.indexer import Indexer
    from ave_node.outbox import Outbox
    from ave_shared.knowledge import SparseWeights

    root = tmp_path / "docs"
    root.mkdir()
    state = tmp_path / "state"
    device = uuid4()
    config = tmp_path / "index.toml"
    config.write_text(
        f'device_id="{device}"\nstate_dir={json.dumps(state.as_posix())}\n'
        f'model_dir={json.dumps((tmp_path / "models").as_posix())}\n'
        f'[roots]\ndocs={json.dumps(root.as_posix())}\n', encoding="utf-8"
    )
    indexer = Indexer(config, device, tmp_path / "token")
    calls = []

    def encode(text):
        calls.append(text)
        return [1.] * 384, SparseWeights(indices=[1], values=[1.])

    indexer.encoder.encode = encode
    first, second = root / "a.txt", root / "b.txt"
    first.write_text("abcd", encoding="utf-8")
    second.write_text("abcd", encoding="utf-8")
    (root / ".hidden.txt").write_text("ignored", encoding="utf-8")
    with Outbox(state, device) as queue:
        indexer.scan(queue, "docs", root)
        assert calls == ["abcd"]
        assert queue.db.execute("SELECT count(*) FROM outbox").fetchone()[0] == 2
        indexer.scan(queue, "docs", root)
        assert queue.db.execute("SELECT count(*) FROM outbox").fetchone()[0] == 2
        first.write_text("changed", encoding="utf-8")
        second.unlink()
        from ave_node.indexer import stable_read
        assert stable_read(first)[0] == b'changed'
        indexer.scan(queue, "docs", root)
        assert calls == ["abcd", "changed"]
        bodies = [json.loads(row[0]) for row in queue.db.execute("SELECT body FROM outbox ORDER BY seq")]
        assert bodies[2]["base_seq"] == 1
        assert bodies[3]["tombstone"]["path"] == "docs/b.txt"
        assert bodies[3]["base_seq"] == 2


@pytest.mark.parametrize("extension", [".txt", ".py", ".ts"])
def test_source_parser(extension):
    assert extract(extension, b"\xef\xbb\xbf hello") == " hello"


def test_docx_table():
    from docx import Document
    from io import BytesIO

    doc = Document()
    doc.add_paragraph("Heading")
    cells = doc.add_table(rows=1, cols=2).rows[0].cells
    cells[0].text, cells[1].text = "A", "B"
    doc.add_paragraph("End")
    data = BytesIO()
    doc.save(data)
    assert extract(".docx", data.getvalue()) == "Heading\nA\tB\nEnd"


def test_pdf():
    import pymupdf

    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((50, 50), "Evidence")
        assert extract(".pdf", doc.tobytes()).strip() == "Evidence"
