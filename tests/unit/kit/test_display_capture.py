"""kit.display (snapshots, camera, sections) and kit.capture (viewport and Studio PNGs)."""

import pytest

from nx_mcp.core.errors import NXError
from nx_mcp.kit import capture, display
from tests.kit import NXException
from tests.unit.display.fakes import WINDOW, display_nx, show_sheet


def test_snapshots_restore_newest_first_per_part():
    store = display.Snapshots()
    a1 = store.save("pa", [{"object": {"id": "b:1"}, "blanked": True}])
    b1 = store.save("pb", [])
    a2 = store.save("pa", [], camera={"scale": 2})
    assert store.latest("pa") == a2 and store.latest("pb") == b1
    with pytest.raises(NXError) as order:
        store.get(a1, "pa")
    assert order.value.code == "NX_DEPENDENCY_ORDER" and order.value.details["restore_first"] == a2
    with pytest.raises(NXError) as other:
        store.get(b1, "pa")
    assert other.value.code == "NX_WRONG_PART_CONTEXT"
    assert store.get(a2, "pa")["camera"] == {"scale": 2}
    store.drop(a2)
    assert store.get(a1, "pa")["records"][0]["blanked"] is True
    with pytest.raises(NXError) as stale:
        store.get("display_" + "0" * 32, "pa")
    assert stale.value.code == "NX_STALE_REFERENCE"


def test_snapshots_keep_a_bounded_history():
    store = display.Snapshots()
    first = store.save("p", [])
    for _ in range(display.Snapshots.LIMIT):
        store.save("p", [])
    assert first not in store.items and len(store.items) == display.Snapshots.LIMIT


def test_record_helpers():
    record = {"object": {"id": "fc:3"}, "blanked": False, "color_index": 5, "transparency": 0}
    assert display.record_id(record) == "fc:3" and display.record_id({"object": "b:1"}) == "b:1"
    assert display.state_of(record) == {"blanked": False, "color_index": 5, "transparency": 0}


def test_camera_style_names_and_drawing_views():
    nx = display_nx()
    assert display.camera(nx.tx, nx.work_view)["style"] == "shaded_with_edges"
    nx.work_view.RenderingStyle = 42
    assert display.camera(nx.tx, nx.work_view)["style"] == "nx_42"
    assert display.camera(nx.tx, nx.part.Views.WorkView)["style"] == "drawing"


def test_model_view_refuses_a_shown_sheet():
    nx = display_nx()
    show_sheet(nx)
    with pytest.raises(NXError) as error:
        display.model_view(nx.tx, nx.part)
    assert error.value.code == "NX_WRONG_APPLICATION"


def test_datums_include_coordinate_systems_once():
    nx = display_nx()
    plane = nx.datum_plane()
    nx.part.CoordinateSystems.append(plane)
    assert display.datums(nx.part) == [plane]


def test_viewport_png_returns_the_actual_window_size(tmp_path):
    nx = display_nx()
    target = tmp_path / "v.png"
    assert capture.viewport_png(nx.tx, target, 800, 500, style="wireframe") == WINDOW
    builder = nx.captures[0]
    assert builder.DeviceWidth == 800 and builder.styled == 9 and builder.destroyed
    assert nx.work_view.RenderingStyle == 0


def test_a_style_the_view_already_has_is_not_switched_or_redrawn(tmp_path):
    nx = display_nx()
    redraws = []
    nx.work_view.UpdateDisplay = lambda: redraws.append(nx.work_view.RenderingStyle)
    capture.viewport_png(nx.tx, tmp_path / "v.png", 800, 500, style="shaded_with_edges")
    assert redraws == [] and nx.captures[0].styled == 0
    capture.viewport_png(nx.tx, tmp_path / "v.png", 800, 500, style="shaded")
    assert redraws == [2, 0] and nx.work_view.RenderingStyle == 0


def test_viewport_png_removes_a_partial_file_on_failure(tmp_path):
    nx = display_nx()
    nx.capture_error = NXException(3500001, "graphics failed")
    target = tmp_path / "v.png"
    with pytest.raises(NXError) as error:
        capture.viewport_png(nx.tx, target, 800, 500)
    assert error.value.code == "NX_CAPTURE_FAILED" and not target.exists()
    assert nx.captures[0].destroyed


def test_a_render_of_another_aspect_covers_it_and_keeps_the_middle(tmp_path):
    """Studio draws only the window's frame, letterboxed (NX 2606): an image of another
    aspect is rendered at the window's aspect, covering it, and cropped to its middle."""
    window = 2213 / 1282
    assert capture.cover_size(window, 1200, 300) == (1200, 696)  # wide: full width
    assert capture.cover_size(window, 300, 900) == (1554, 900)  # tall: full height
    assert capture.cover_size(window, 2213, 1282) is None  # same aspect: as rendered
    assert capture.cover_size(None, 1200, 300) is None  # aspect unknown: NX's image
    assert capture.cover_size(window, 300, 4000) is None  # over MAX_RENDER: letterboxed
    rows = [b"".join(bytes([x, y, 0]) for x in range(8)) for y in range(6)]
    capture.write_png(tmp_path / "r.png", 8, 6, 3, rows)
    assert capture.crop_png(tmp_path / "r.png", 4, 2) == (4, 2)
    w, h, channels, cropped = capture.read_png(tmp_path / "r.png")
    assert (w, h, channels) == (4, 2, 3)
    assert cropped[0] == b"".join(bytes([x, 2, 0]) for x in range(2, 6))  # the middle


def _bmp(path, width, height, bits=24, top_down=False):
    """A BMP whose pixel (x, y) is RGB (x, y, 7), rows padded to 4 bytes."""
    import struct

    channels = bits // 8
    stride = (width * channels + 3) // 4 * 4
    rows = []
    for y in range(height):
        line = b"".join(bytes([7, y, x]) + b"\xff" * (channels - 3) for x in range(width))
        rows.append(line + b"\0" * (stride - len(line)))
    if not top_down:
        rows.reverse()
    header = struct.pack("<2sIHHI", b"BM", 54 + stride * height, 0, 0, 54)
    info = struct.pack("<IiiHHIIiiII", 40, width, -height if top_down else height, 1, bits, 0,
                       stride * height, 0, 0, 0, 0)  # fmt: skip
    path.write_bytes(header + info + b"".join(rows))


@pytest.mark.parametrize(("bits", "top_down"), [(24, False), (32, True)])
def test_a_crop_reads_the_bmp_nx_rendered_and_writes_the_middle_as_png(tmp_path, bits, top_down):
    _bmp(tmp_path / "r.bmp", 7, 5, bits, top_down)  # 7 x 3 padded to 24 bytes a row
    assert capture.bmp_to_png(tmp_path / "r.bmp", tmp_path / "o.png", 3, 3, (7, 5)) == (3, 3)
    w, h, channels, rows = capture.read_png(tmp_path / "o.png")
    assert (w, h, channels) == (3, 3, 3)
    assert rows[0] == b"".join(bytes([x, 1, 7]) for x in range(2, 5))  # middle, RGB order
    assert rows[2] == b"".join(bytes([x, 3, 7]) for x in range(2, 5))
    with pytest.raises(NXError, match="not 8x5"):
        capture.bmp_to_png(tmp_path / "r.bmp", tmp_path / "o.png", 3, 3, (8, 5))
    (tmp_path / "bad.bmp").write_bytes(b"XX" + b"\0" * 60)
    with pytest.raises(NXError, match="cannot read"):
        capture.bmp_to_png(tmp_path / "bad.bmp", tmp_path / "o.png", 3, 3, (7, 5))


def test_studio_png_renders_a_bmp_to_crop_and_removes_it(tmp_path, monkeypatch):
    nx = display_nx()
    monkeypatch.setattr(capture, "window_aspect", lambda tx, part: 2.0)
    target = tmp_path / "s.png"
    assert capture.studio_png(nx.tx, target, 300, 200, style="shaded") == (300, 200)
    builder = nx.captures[0]
    assert builder.NativeFileBrowser.endswith(".render.bmp") and builder.dims == [200, 400]
    assert capture.read_png(target)[:3] == (300, 200, 3)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["s.png"]
    # transparent keeps the PNG (its alpha) and crops that
    capture.studio_png(nx.tx, target, 300, 200, style="shaded", background="transparent")
    assert nx.captures[1].NativeFileBrowser == str(target)


def test_studio_png_keeps_the_style_when_none_and_uses_lighting(tmp_path):
    nx = display_nx()
    show_sheet(nx)  # no model view: only style=None works on a sheet
    size = capture.studio_png(
        nx.tx, tmp_path / "s.png", 320, 240, style=None, background="transparent", lighting=2
    )
    assert size == (320, 240) and nx.captures[0].BackgroundOption == "clear"
    assert nx.lights[0].committed == ["L2", "user"]


def test_a_camera_set_sets_the_clipping_planes_again_for_the_model():
    """A fit sets NX's front/back clipping distances; a camera set by rotation, origin and
    scale kept them, and cut whole components out after a fit on something small. Every
    set_camera auto-sets them again; a plane the user switched off stays off."""
    from types import SimpleNamespace

    nx = display_nx()
    view = nx.work_view
    view.Tag = 5
    calls, state = [], {"status": [2, 2]}
    nx.uf.View = SimpleNamespace(
        AskZClip=lambda tag: (list(state["status"]), [40.0, -40.0]),
        SetZClip=lambda tag, status, distances: calls.append((tag, list(status))),
    )
    cam = display.camera(nx.tx, view)
    display.set_camera(nx.tx, view, cam["rotation"], cam["origin"], 2.0)
    assert calls == [(5, [3, 3])]
    state["status"] = [1, 2]  # the front plane switched off by the user
    display.set_camera(nx.tx, view, cam["rotation"], cam["origin"], 2.5)
    assert calls[-1] == (5, [0, 3])
    state["status"] = [1, 1]
    display.set_camera(nx.tx, view, cam["rotation"], cam["origin"], 3.0)
    assert len(calls) == 2  # both off: nothing to set
