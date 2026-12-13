from io import BytesIO

import pytest
from PIL import Image

from ave_hub.vision_release import sanitize_png


def test_image_reencoded_and_bounded():
    source = BytesIO()
    Image.new("RGB", (16, 10)).save(source, format="PNG")
    assert sanitize_png(source.getvalue()).startswith(b"\x89PNG")
    with pytest.raises(ValueError):
        sanitize_png(b"not a PNG")
    source = BytesIO()
    Image.new("RGB", (1281, 4)).save(source, format="PNG")
    with pytest.raises(ValueError):
        sanitize_png(source.getvalue())
