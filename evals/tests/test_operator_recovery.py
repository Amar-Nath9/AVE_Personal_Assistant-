from uuid import uuid4

from ave_node.operator_ledger import Ledger


def test_uncertain_effect_survives_restart(tmp_path):
    path = tmp_path / "effects.db"
    effect = uuid4()
    digest = "a" * 64
    with Ledger(path) as store:
        assert store.receipt(effect, digest) == ("absent", None)
        assert store.start(effect, digest)
    with Ledger(path) as store:
        assert store.receipt(effect, digest) == ("unknown", None)
        assert not store.start(effect, digest)
        store.finish(effect, digest, "handed_off")
    with Ledger(path) as store:
        assert store.receipt(effect, digest) == ("applied", "handed_off")
        assert store.receipt(effect, "b" * 64) == ("unknown", None)
