import pytest

from ave_hub.privacy import PrivacyBlocked, Span, Vault


@pytest.mark.parametrize("kind,label", [
    ("PERSON", "PERSON"), ("PHONE_NUMBER", "PHONE"), ("EMAIL_ADDRESS", "EMAIL"),
    ("CREDIT_CARD", "CARD"), ("IBAN_CODE", "IBAN"), ("IN_PAN", "PAN"), ("API_KEY", "SECRET"),
])
def test_tokens_are_scoped_and_reversible(kind, label):
    def detect(text):
        return [Span(0, 5, kind)] if text.startswith("Alice") else []

    with Vault(detect) as vault:
        assert vault.mask(("Alice one", "Alice two")) == (f"[{label}_1] one", f"[{label}_1] two")
        assert vault.restore(f"Hello [{label}_1]") == "Hello Alice"
        with pytest.raises(PrivacyBlocked):
            vault.restore("[PERSON_99]")
    assert not vault.values


def test_overlap_and_preexisting_token_fail_closed():
    with Vault(lambda _: [Span(0, 5, "PERSON"), Span(2, 6, "EMAIL_ADDRESS")]) as vault:
        with pytest.raises(PrivacyBlocked):
            vault.mask(("Alice X",))
        with pytest.raises(PrivacyBlocked):
            vault.mask(("[PERSON_1]",))


@pytest.mark.privacy_model
def test_provisioned_english_presidio_smoke():
    import os

    from ave_hub.privacy import presidio

    model = os.getenv("AVE_TEST_PRIVACY_MODEL_DIR")
    if not model:
        pytest.skip("Set AVE_TEST_PRIVACY_MODEL_DIR to the locally provisioned English model")
    with Vault(*presidio(model)) as vault:
        result, = vault.mask(("Contact joe@example.test for the itinerary.",))
        assert "joe@example.test" not in result and "[EMAIL_1]" in result
        assert vault.restore(result) == "Contact joe@example.test for the itinerary."
