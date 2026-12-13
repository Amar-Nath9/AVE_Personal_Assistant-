from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from ave_node.clipboard import ClipboardPair


def test_clipboard_only_shares_cataloged_phrases_and_rejects_replay(tmp_path):
    source, peer, key_id = uuid4(), uuid4(), uuid4()
    now = datetime.now(timezone.utc)
    catalog = frozenset({"Meeting finished", "Code 123456", "Password secret"})
    sender = ClipboardPair(tmp_path / "source.db", key_id, b"a"*32, source, peer, catalog)
    receiver = ClipboardPair(tmp_path / "peer.db", key_id, b"a"*32, source, peer, catalog)
    for text in ("Code 123456", "Password secret", "unknown"):
        with pytest.raises(ValueError):
            sender.seal(text, now, confirmed=True)
    with pytest.raises(ValueError):
        sender.seal("Meeting finished", now, confirmed=False)
    envelope = sender.seal("Meeting finished", now, confirmed=True)
    with pytest.raises(ValueError):
        receiver.open(envelope, now + timedelta(seconds=30), confirmed=True)
    assert receiver.open(envelope, now, confirmed=True) == "Meeting finished"
    with pytest.raises(ValueError):
        receiver.open(envelope, now, confirmed=True)
    sender.close()
    receiver.close()
