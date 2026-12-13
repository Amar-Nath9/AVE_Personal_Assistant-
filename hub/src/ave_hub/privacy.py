"""Short-lived, request-local substitution of recognized identifiers."""
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re
import unicodedata


class PrivacyBlocked(ValueError):
    def __init__(self):
        super().__init__("External release unavailable")


LABELS = {
    "PERSON": "PERSON", "PHONE_NUMBER": "PHONE", "EMAIL_ADDRESS": "EMAIL",
    "CREDIT_CARD": "CARD", "IBAN_CODE": "IBAN", "IBAN": "IBAN",
    "IN_PAN": "PAN", "API_KEY": "SECRET", "SECRET": "SECRET",
}
LOCAL_ONLY = {"CARD", "IBAN", "PAN", "SECRET"}
PLACEHOLDER = re.compile(r"\[[A-Z][A-Z0-9_]*_[0-9]+\]")
SECRET = re.compile(
    r"(?i)\b(?:api[_ -]?key|access[_ -]?token|password|client[_ -]?secret)\s*[:=]\s*[^\s,;]+"
    r"|\bbearer\s+[A-Za-z0-9._~-]{8,}|\b(?:sk-[A-Za-z0-9_-]{10,}|gh[pousr]_[\w]{12,}|AKIA[A-Z0-9]{16})\b"
    r"|-----BEGIN [^-\r\n]*PRIVATE KEY-----[\s\S]*?-----END [^-\r\n]*PRIVATE KEY-----"
)


@dataclass(frozen=True, slots=True)
class Span:
    start: int
    end: int
    kind: str


class Vault:
    def __init__(self, detect, replace=None):
        self.detect = detect
        self.replace = replace
        self.values = {}
        self.slots = {}
        self.counts = Counter()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.values.clear()
        self.slots.clear()
        self.counts.clear()

    @property
    def local_only(self):
        return any(label in LOCAL_ONLY for label, _ in self.slots)

    def mask(self, fields):
        masked = []
        for value in fields:
            value = unicodedata.normalize("NFC", value)
            if PLACEHOLDER.search(value):
                raise PrivacyBlocked()
            spans = sorted(set(self.detect(value)), key=lambda span: (span.start, span.end, span.kind))
            pieces = []
            position = 0
            substitutions = []
            for span in spans:
                if not position <= span.start < span.end <= len(value) or span.kind not in LABELS:
                    raise PrivacyBlocked()
                label = LABELS[span.kind]
                original = value[span.start:span.end]
                key = (label, original)
                if key not in self.slots:
                    self.counts[label] += 1
                    placeholder = f"[{label}_{self.counts[label]}]"
                    self.slots[key] = placeholder
                    self.values[placeholder] = original
                placeholder = self.slots[key]
                pieces.extend((value[position:span.start], placeholder))
                substitutions.append((span, placeholder))
                position = span.end
            pieces.append(value[position:])
            masked.append(self.replace(value, substitutions) if self.replace else "".join(pieces))
        for text in masked:
            residual = PLACEHOLDER.sub(" ", text)
            if any(value in residual for value in self.values.values()) or self.detect(residual):
                raise PrivacyBlocked()
        return tuple(masked)

    def restore(self, answer):
        def replace(match):
            token = match.group()
            if token not in self.values:
                raise PrivacyBlocked()
            return self.values[token]

        stripped = PLACEHOLDER.sub("", answer)
        if re.search(r"\[\s*(?:PERSON|PHONE|EMAIL|CARD|IBAN|PAN|SECRET)\b", stripped, re.I):
            raise PrivacyBlocked()
        result = PLACEHOLDER.sub(replace, answer)
        if not 1 <= len(result) <= 4096:
            raise PrivacyBlocked()
        return result


@lru_cache(maxsize=1)
def presidio(model_path):
    from presidio_analyzer import AnalyzerEngine
    from presidio_analyzer.nlp_engine import NlpEngineProvider
    from presidio_anonymizer import AnonymizerEngine
    from presidio_anonymizer.entities import OperatorConfig, RecognizerResult

    model = Path(model_path)
    if not (model / "config.cfg").is_file():
        raise PrivacyBlocked()
    engine = NlpEngineProvider(nlp_configuration={
        "nlp_engine_name": "spacy", "models": [{"lang_code": "en", "model_name": str(model)}],
    }).create_engine()
    analyzer = AnalyzerEngine(nlp_engine=engine, supported_languages=["en"])
    anonymizer = AnonymizerEngine()

    def detect(text):
        if not text.isascii():
            # This release only enables cloud release for the provisioned English profile.
            raise PrivacyBlocked()
        secrets = [Span(match.start(), match.end(), "API_KEY") for match in SECRET.finditer(text)]
        found = analyzer.analyze(text=text, language="en", score_threshold=0.35,
                                 entities=list(LABELS.keys() - {"API_KEY", "SECRET", "IBAN"}))
        return secrets + [Span(item.start, item.end, item.entity_type) for item in found]

    def replace(text, substitutions):
        findings = [RecognizerResult(f"slot{index}", span.start, span.end, 1)
                    for index, (span, _) in enumerate(substitutions)]
        operators = {f"slot{index}": OperatorConfig("replace", {"new_value": slot})
                     for index, (_, slot) in enumerate(substitutions)}
        return anonymizer.anonymize(text=text, analyzer_results=findings, operators=operators).text

    return detect, replace
