"""Reference images on the shared fake kernel, with fake raster image builders."""

from types import SimpleNamespace as NS

import pytest

from tests.kit import NXException, run
from tests.kit.kernel import services
from tests.kit.objects import Expression, Object, point
from tests.unit.display.fakes import display_nx, png


class RasterImage(Object):
    pass


class Builder:
    """Keeps the corners and leaves two expressions behind, as NX's image builders do."""

    def __init__(self, nx, image):
        self.nx, self.image = nx, image
        self.ImageFile = getattr(image, "file", "")
        self.OverallTranslucency = getattr(image, "clear", 0)
        self.corners = getattr(image, "corners", None)
        self.destroyed = False
        nx.part.Expressions.extend([Expression("p90"), Expression("p91")])

    def SetCornerPoints(self, *corners):
        self.corners = [point(p.X * self.nx.image_factor, p.Y, p.Z) for p in corners]

    def GetCornerPoints(self):
        return tuple(self.corners)

    def Commit(self):
        if self.nx.image_error:
            raise self.nx.image_error
        assert self.SizeOption == "user" and self.Target is not None
        if self.image is None:
            self.image = RasterImage("")
            self.nx.part.Images.append(self.image)
        self.image.file, self.image.clear = self.ImageFile, self.OverallTranslucency
        self.image.corners = self.corners
        return self.image

    def Destroy(self):
        self.destroyed = True


class Images(list):
    pass


@pytest.fixture
def nx():
    nx = display_nx()
    part = nx.part
    nx.image_error, nx.image_factor = None, 1.0
    nx.nx.Display.RasterImage = NS(Null=None)
    nx.nx.Display.ImageBaseBuilder = NS(SizeOptions=NS(UserDefined="user"))
    part.Images = Images()
    part.Images.CreateRasterImageBuilder = lambda image: Builder(nx, image)
    part.Planes = NS(CreatePlane=lambda o, n, option: NS(Origin=o, Normal=n))
    pending = []

    def do_update(_mark):
        for obj in pending:
            part.Images.remove(obj)
        pending.clear()
        return 0

    nx.session.UpdateManager = NS(AddToDeleteList=pending.extend, DoUpdate=do_update)
    nx.file = services(nx).root / "images" / "side.png"
    nx.file.parent.mkdir(parents=True, exist_ok=True)
    png(nx.file, (120, 60))
    return nx


def place(nx, **more):
    return run(nx, "nx_set_reference_image", **{"name": "side", "image": str(nx.file),
               "plane": "xz", "width": 200, **more})  # fmt: skip


def test_place_keeps_the_pixel_aspect_and_leaves_no_expression(nx):
    out = place(nx, center=[10, 7, 50], transparency=40)
    assert out.ok, out.error
    row = out.data["image"]
    assert out.data["created"] is True and out.data["images"] == ["side"]
    assert (row["width"], row["height"], row["transparency"]) == (200.0, 100.0, 40)
    assert row["center"] == [10.0, 0.0, 50.0]  # moved onto the XZ plane
    assert row["up"] == [0.0, 0.0, 1.0] and abs(row["normal"][1]) == 1.0
    assert row["image"].endswith("side.png")
    assert list(nx.part.Expressions) == []


def test_edit_changes_only_what_is_given(nx):
    place(nx, center=[10, 0, 50])
    wider = run(nx, "nx_set_reference_image", name="SIDE", width=300)
    assert wider.ok, wider.error
    row = wider.data["image"]
    assert (row["width"], row["height"]) == (300.0, 150.0) and row["center"] == [10.0, 0.0, 50.0]
    assert wider.data["created"] is False and len(nx.part.Images) == 1
    moved = run(nx, "nx_set_reference_image", name="side", plane="xy", up=[1, 0, 0])
    assert moved.data["image"]["center"] == [10.0, 0.0, 0.0]
    assert moved.data["image"]["up"] == [1.0, 0.0, 0.0]
    clear = run(nx, "nx_set_reference_image", name="side", transparency=80)
    assert clear.data["image"]["transparency"] == 80 and clear.data["image"]["width"] == 300.0


def test_delete(nx):
    place(nx)
    out = run(nx, "nx_set_reference_image", name="side", delete=True)
    assert out.ok and out.data == {"image": None, "created": False, "deleted": True, "images": []}


@pytest.mark.parametrize(
    ("args", "code", "field"),
    [
        ({"name": "x"}, "NX_INVALID_ARGUMENT", "/image"),
        ({"name": "x", "delete": True}, "NX_NOT_FOUND", "/name"),
        ({"name": "x", "delete": True, "width": 5}, "NX_INVALID_ARGUMENT", "/width"),
        ({"name": "x", "transparency": 5}, "NX_NOT_FOUND", "/name"),
        ({"name": "x", "width": 0}, "NX_INVALID_ARGUMENT", "/width"),
    ],
)
def test_refusals(nx, args, code, field):
    out = run(nx, "nx_set_reference_image", **args)
    assert (out.error["code"], out.error["field"]) == (code, field)
    assert out.mutation_outcome == "not_started"


def test_a_new_image_needs_a_width_and_a_real_picture(nx):
    out = run(nx, "nx_set_reference_image", name="x", image=str(nx.file), plane="xy")
    assert out.error["code"] == "NX_INVALID_ARGUMENT" and out.error["field"] == "/width"
    nx.file.write_bytes(b"no picture")
    bad = place(nx)
    assert bad.error["code"] == "NX_UNSUPPORTED_FILE_TYPE" and bad.mutation_outcome == "not_started"


def test_rolls_back_a_native_failure_and_another_size(nx):
    nx.image_error = NXException(9, "no")
    failed = place(nx)
    assert failed.error["code"] == "NX_BUILD_FAILED" and failed.mutation_outcome == "rolled_back"
    assert list(nx.part.Expressions) == []
    nx.image_error, nx.image_factor = None, 2.0
    wrong = place(nx)
    assert not wrong.ok and wrong.mutation_outcome == "rolled_back"


def test_compensating_undo(nx):
    place(nx, center=[10, 0, 50])
    run(nx, "nx_set_reference_image", name="side", width=300, transparency=10)
    undone = run(nx, "nx_undo_operation", mode="compensate")
    assert undone.ok, undone.error
    corners = nx.part.Images[0].corners
    assert nx.part.Images[0].clear == 0
    assert sorted({p.X for p in corners}) == [-90.0, 110.0]
    assert sorted({p.Z for p in corners}) == [0.0, 100.0]


@pytest.mark.parametrize("change", ["plane", "height"])
def test_an_undo_refuses_an_image_turned_or_stretched_in_nx(nx, change):
    place(nx, center=[0, 0, 0])
    run(nx, "nx_set_reference_image", name="side", width=300)
    image = nx.part.Images[0]
    image.corners = [
        point(0, p.X, p.Z) if change == "plane" else point(p.X, p.Y, 2 * p.Z) for p in image.corners
    ]  # same centre and width
    kept = list(image.corners)
    out = run(nx, "nx_undo_operation", mode="compensate")
    assert out.error["code"] == "NX_DEPENDENCY_ORDER" and image.corners == kept
