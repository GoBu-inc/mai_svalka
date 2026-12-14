"""Перцептивная дедупликация dHash (Pillow, без ML)."""
import io

from PIL import Image

from scraper.extract.image_dedup import (
    PerceptualIndex,
    dhash_from_bytes,
    hamming_distance,
)


def _image(color=(120, 30, 30), size=(800, 1000), fmt="JPEG", quality=92) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format=fmt, quality=quality)
    return buffer.getvalue()


def _pattern() -> bytes:
    """Левая половина чёрная, правая — белая: стабильный dHash из 64 единиц."""
    image = Image.new("L", (400, 500), 0)
    for x in range(200, 400):
        for y in range(500):
            image.putpixel((x, y), 255)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def test_identical_images_have_zero_distance():
    data = _pattern()
    assert hamming_distance(dhash_from_bytes(data), dhash_from_bytes(data)) == 0


def test_slightly_recompressed_duplicate_is_detected():
    original = _pattern()
    with Image.open(io.BytesIO(original)) as image:
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, format="JPEG", quality=55)
    recompressed = buffer.getvalue()
    distance = hamming_distance(dhash_from_bytes(original), dhash_from_bytes(recompressed))
    assert distance <= 6


def test_different_images_are_far_apart():
    plain = _image()
    patterned = _pattern()
    assert hamming_distance(dhash_from_bytes(plain), dhash_from_bytes(patterned)) > 6


def test_index_persists_and_dedups(tmp_path):
    path = tmp_path / "hashes.json"
    first = PerceptualIndex(path, max_distance=6)
    assert first.add(dhash_from_bytes(_pattern())) is True
    assert first.add(dhash_from_bytes(_pattern())) is False
    first.save()
    second = PerceptualIndex(path, max_distance=6)
    assert len(second) == 1
    assert second.is_duplicate(dhash_from_bytes(_pattern()))
