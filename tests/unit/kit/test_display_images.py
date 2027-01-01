"""``kit.display_images`` (pixel sizes, tidy image builders) and ``kit.display_shown``."""

import struct
from types import SimpleNamespace as NS

import pytest

from nx_mcp.core.errors import NXError
from nx_mcp.kit import display_images, display_shown, switching
from tests.kit import fake_nx
from tests.kit.objects import Expression


def test_pixel_size_of_png_jpeg_and_other_files(tmp_path):
    png = tmp_path / "a.png"
    png.write_bytes(
        b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 640, 480)
    )
    assert display_images.pixel_size(png) == (640, 480)
    jpg = tmp_path / "a.jpg"
    app = b"\xff\xe0" + struct.pack(">H", 16) + b"\0" * 14
    table = b"\xff\xc4" + struct.pack(">H", 4) + b"\0\0"  # a Huffman table is no frame
    frame = b"\xff\xff\xc2" + struct.pack(">HBHH", 17, 8, 300, 500) + b"\0" * 10
    jpg.write_bytes(b"\xff\xd8" + app + table + frame)
    assert display_images.pixel_size(jpg) == (500, 300)
    jpg.write_bytes(b"\xff\xd8" + app + b"\xff\xc0\0")  # cut off in the frame header
    assert display_images.pixel_size(jpg) is None
    other = tmp_path / "a.txt"
    other.write_bytes(b"hello")
    assert display_images.pixel_size(other) is None
    assert display_images.pixel_size(tmp_path / "missing.png") is None


def test_building_deletes_only_the_unused_new_expressions():
    nx = fake_nx()
    kept, used, loose = Expression("height"), Expression("p7"), Expression("p8")
    used.dependents = [kept]
    nx.part.Expressions.append(kept)
    builder = NS(Destroy=lambda: None)

    def factory():
        nx.part.Expressions.extend([used, loose])
        return builder

    with pytest.raises(NXError), display_images.building(nx.tx, factory):
        raise ValueError
    assert list(nx.part.Expressions) == [kept, used]


def test_shown_switches_only_when_another_part_is_displayed(monkeypatch):
    nx = fake_nx()
    events = []

    class Switch:
        def __init__(self, _tx, part, mode):
            assert part is nx.part and mode == "display"

        def enter(self):
            events.append("enter")
            return self

        def restore(self):
            events.append("restore")

    monkeypatch.setattr(switching, "Switch", Switch)
    nx.session.Parts.Display = nx.part
    with display_shown.shown(nx.tx) as part:
        assert part is nx.part
    assert events == []
    monkeypatch.setattr(display_shown.display, "same", lambda a, b: False)
    with pytest.raises(ValueError), display_shown.shown(nx.tx):
        raise ValueError
    assert events == ["enter", "restore"]
