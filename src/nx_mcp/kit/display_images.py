"""Image files placed in the model: their pixel size, and image builders that leave no
expressions behind.

    size = display_images.pixel_size(path)                      # (width, height) or None
    with display_images.building(tx, factory, image) as b:      # builders.build, tidied

NX 2406 measured on decal stickers: each image builder makes its own width, height and
rotation expressions and keeps them in the part after ``Destroy``, while the object stores
plain values. ``building`` deletes the unused ones again.
"""

from __future__ import annotations

import contextlib
import struct
from pathlib import Path

from nx_mcp.kit import builders, expr, files

# JPEG start-of-frame markers (every coding process but the DHT, JPG and DAC markers).
_FRAMES = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


def pixel_size(path) -> tuple[int, int] | None:
    """``(width, height)`` of a PNG or JPEG file; None for any other or a damaged file."""
    try:
        size = files.png_size(path) or _jpeg_size(Path(path))
    except (OSError, struct.error):
        return None
    return size if size and min(size) > 0 else None


def _jpeg_size(path: Path) -> tuple[int, int] | None:
    with path.open("rb") as stream:
        if stream.read(2) != b"\xff\xd8":
            return None
        while True:
            marker = stream.read(2)
            if len(marker) < 2 or marker[0] != 0xFF:
                return None
            if marker[1] == 0xFF:  # a fill byte before the marker
                stream.seek(-1, 1)
                continue
            length = struct.unpack(">H", stream.read(2))[0]
            if marker[1] in _FRAMES:
                _bits, height, width = struct.unpack(">BHH", stream.read(5))
                return width, height
            stream.seek(length - 2, 1)


@contextlib.contextmanager
def building(tx, factory, *args):
    """``builders.build(tx, factory, *args)``, then the expressions the builder left in the
    part and nothing uses are deleted, also when the block fails."""
    before = {int(e.Tag) for e in tx.part.Expressions}
    try:
        with builders.build(tx, factory, *args) as b:
            yield b
    finally:
        for made in [e for e in tx.part.Expressions if int(e.Tag) not in before]:
            with contextlib.suppress(Exception):  # one in use stays: never fatal
                if not expr.dependents(made):
                    tx.part.Expressions.Delete(made)
