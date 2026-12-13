"""Load checksum-verified local model assets without downloads."""
import hashlib
from importlib.metadata import version
from importlib.resources import files
import json
from pathlib import Path
from threading import Lock

from .knowledge import SparseWeights


class Encoder:
    def __init__(self, root):
        self.root = Path(root) if root else None
        self.lock = Lock()
        self.models = None

    def load(self):
        import onnxruntime
        from fastembed import SparseTextEmbedding, TextEmbedding

        onnxruntime.disable_telemetry_events()

        if self.root is None:
            raise OSError("No model directory configured")
        profile = json.loads(files(__package__).joinpath("embedding-profile.json").read_text(encoding="utf-8"))
        if version("fastembed") != profile["fastembed"]:
            raise OSError("FastEmbed version differs from the indexing profile")
        for key in ("dense", "bm25"):
            for name, checksum in profile[key]["files"].items():
                path = self.root / key / name
                kind, expected = checksum.split(":")
                with path.open("rb") as stream:
                    if kind == "git":
                        data = stream.read(4 * 1024**2 + 1)
                        if len(data) > 4 * 1024**2:
                            raise OSError("Invalid model asset length")
                        actual = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
                    else:
                        actual = hashlib.file_digest(stream, "sha256").hexdigest()
                if actual != expected:
                    raise OSError("Model checksum mismatch")
        try:
            return (
                TextEmbedding(profile["dense"]["model"], providers=["CPUExecutionProvider"], threads=1,
                              specific_model_path=str(self.root / "dense"), local_files_only=True),
                SparseTextEmbedding(profile["bm25"]["model"], threads=1,
                                    specific_model_path=str(self.root / "bm25"), local_files_only=True,
                                    **profile["bm25"]["settings"]),
            )
        except Exception as error:
            raise OSError("Local embedding model failed to load") from error

    def encode(self, text, *, query=False):
        with self.lock:
            if self.models is None:
                self.models = self.load()
            dense, sparse = self.models
            fn = (lambda model: model.query_embed(text)) if query else (lambda model: model.passage_embed([text]))
            try:
                vector = next(iter(fn(dense))).tolist()
                lexical = next(iter(fn(sparse)))
                pairs = sorted(zip(lexical.indices.tolist(), lexical.values.tolist(), strict=True))
            except Exception as error:
                raise OSError("Local inference failed") from error
            return vector, SparseWeights(indices=[i for i, _ in pairs], values=[v for _, v in pairs])

    def query(self, text):
        return self.encode(text, query=True)
