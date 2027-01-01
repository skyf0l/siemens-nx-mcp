"""Reference images: a picture on a plane of the model to trace or compare with (NX's Raster
Image).

``part.Images.CreateRasterImageBuilder`` puts an image file on a plane. The size option
stays ``UserDefined`` and the four corners are given (``SetCornerPoints``, counter-clockwise
from the picture's bottom left as seen against the plane normal), which is how NXOpen says a
user-defined size is set. The height follows the file's pixel aspect, so the picture is
never distorted. Read back from a builder opened on the image: corners and transparency (they come
back as set on NX 2406; how the picture looks, upright and not mirrored, was not seen yet:
the NX it ran on captures every view black).

The image is found by its NX name, which the tool sets: the server has no reference kind
for it. NXOpen documents no licence for these calls. Images are part data (``model``).
"""

from __future__ import annotations

from typing import Annotated, TypedDict

from nx_mcp.core.catalogue import restorer, tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Length, Name, PathTo, Plane, Point3, Range
from nx_mcp.domains.display.decals import frame
from nx_mcp.kit import (
    display,
    display_images,
    display_shown,
    files,
    geom,
    model,
    readback,
    result,
    select,
)

ReferencePath = Annotated[str, PathTo("read", ".png", ".jpg", ".jpeg")]
TURN_TOL = 1e-6  # unit directions further apart: the image was turned
Corners = list[list[float]]  # bottom left, bottom right, top right, top left


class ImageRow(TypedDict):
    name: str
    image: str
    center: list[float]
    normal: list[float]
    up: list[float]
    width: float
    height: float
    transparency: int


class ReferenceImageData(TypedDict):
    image: ImageRow | None
    created: bool
    deleted: bool
    images: list[str]


def _names(part) -> list[str]:
    return [str(i.Name) for i in part.Images if str(i.Name or "")]


def _find(part, name):
    return next((i for i in part.Images if str(i.Name or "").casefold() == name.casefold()), None)


def _corners(center, x, y, width, height) -> Corners:
    half_x, half_y = geom.scale(x, width / 2), geom.scale(y, height / 2)
    low, high = geom.sub(center, half_y), geom.add(center, half_y)
    return [geom.sub(low, half_x), geom.add(low, half_x),
            geom.add(high, half_x), geom.sub(high, half_x)]  # fmt: skip


def _read(tx, part, image) -> ImageRow:
    with display_images.building(tx, part.Images.CreateRasterImageBuilder, image) as b:
        corners = [geom.xyz(p) for p in b.GetCornerPoints()]
        file, clear = str(b.ImageFile or ""), int(b.OverallTranslucency)
    a, b2, c, _d = corners
    across, along = geom.sub(b2, a), geom.sub(c, b2)
    x, y = geom.unit(across, "width"), geom.unit(along, "height")
    row: ImageRow = {
        "name": str(image.Name),
        "image": files.relative(file, tx.workspace.root) if file else "",
        "center": geom.scale(geom.add(a, c), 0.5),
        "normal": geom.cross(x, y),
        "up": y,
        "width": geom.norm(across),
        "height": geom.norm(along),
        "transparency": clear,
    }
    return result.denoise(row, max(1.0, row["width"], *map(abs, row["center"])))


def _summary(a, say):
    if a.get("delete"):
        return f"Delete reference image {a.get('name', '')}"
    return f"Place reference image {a.get('name', '')}"


@tool(
    effect="model",
    label="Set reference image",
    summary=_summary,
    keywords=(
        "raster image",
        "reference image",
        "trace a photo",
        "image plane",
        "blueprint",
        "background picture",
        "underlay",
    ),  # fmt: skip
    requires=("work_part",),
    cost="light",
    invalidates="deleted",  # every reference stays valid
    example={"name": "side_view", "image": "images/side.png", "plane": "xz", "width": 4200},
)
def nx_set_reference_image(
    tx: Tx,
    *,
    name: Name,
    image: ReferencePath | None = None,
    plane: Plane | None = None,
    width: Annotated[Length, Doc("Real width of the whole picture; height keeps its aspect")]
    | None = None,
    center: Annotated[Point3, Doc("Picture centre, moved onto the plane")] | None = None,
    up: Annotated[tuple[float, float, float], Doc("Picture top (default +Z, or +Y)")] | None = None,
    transparency: Annotated[int, Range(ge=0, le=100)] | None = None,
    delete: bool = False,
) -> ReferenceImageData:
    """Lay a workspace picture on a plane of the model to trace or compare with (a drawing
    scan, a photo). A new name needs image, plane and width; for an existing one only what
    is given changes. The picture faces the plane normal and does not follow the plane
    later. A logo on a face is nx_create_decal."""
    given = {"image": image, "plane": plane, "width": width, "center": center, "up": up,
             "transparency": transparency}  # fmt: skip
    changes = [k for k, v in given.items() if v is not None]
    if delete and changes:
        fail("NX_INVALID_ARGUMENT", "delete takes the name alone", field=f"/{changes[0]}")
    if not delete and not changes:
        fail("NX_INVALID_ARGUMENT", "Give image, plane and width, or what to change",
             field="/image")  # fmt: skip
    if width is not None and float(width) <= 0:
        fail("NX_INVALID_ARGUMENT", "width must be positive", field="/width")
    pixels = display_images.pixel_size(image) if image is not None else None
    if image is not None and pixels is None:
        fail("NX_UNSUPPORTED_FILE_TYPE", "The image is not a readable PNG or JPEG file",
             field="/image", retry="after_fix", hint="Convert it to PNG")  # fmt: skip
    with tx.checks():
        part = display.shown_part(tx, work=True)
        held = _find(part, name)
        if held is None:
            _need_new(part, name, given, delete)
        before = _read(tx, part, held) if held is not None else None
        surface = select.plane(tx, plane, "/plane", occurrences=True)[1:] if plane else None
    if delete:
        _delete(tx, part, held)
        return {"image": None, "created": False, "deleted": True, "images": _names(part)}
    wanted = _place(before, surface, pixels, width, center, up)
    if transparency is not None:
        wanted["transparency"] = transparency
    made = _write(tx, part, held, name, image, wanted)
    row = _check(tx, part, made, wanted)
    tx.note_restore({"name": row["name"], "before": before, "after": row,
                     "new_image": held is not None and image is not None})  # fmt: skip
    return {"image": row, "created": held is None, "deleted": False, "images": _names(part)}


def _need_new(part, name, given, delete) -> None:
    missing = [k for k in ("image", "plane", "width") if given[k] is None]
    if delete or (missing and len(missing) < 3):
        known = _names(part)
        why = "" if delete else f"; a new one also needs {', '.join(missing)}"
        fail("NX_NOT_FOUND" if delete or given["image"] is None else "NX_INVALID_ARGUMENT",
             f"The part has no reference image {name!r}{why}",
             field="/name" if delete else f"/{missing[0]}",
             hint="Use a name of details.images" if delete else "Give image, plane and width to "
             "place a new one, or a name of details.images to change that one",
             details={"images": known[:20]})  # fmt: skip
    if missing:
        fail("NX_NOT_FOUND", f"The part has no reference image {name!r}", field="/name",
             details={"images": _names(part)[:20]},
             hint="Give image, plane and width to place it")  # fmt: skip


def _place(before, surface, pixels, width, center, up) -> dict:
    """The placement asked for: what is not given stays as in ``before`` (None: a new image,
    centred on the plane's origin)."""
    if surface is not None:
        origin, normal = surface
    else:
        origin, normal = before["center"], before["normal"]
    if center is None:
        center = before["center"] if before is not None else origin
    middle = geom.sub(center, geom.scale(normal, geom.dot(geom.sub(center, origin), normal)))
    if up is None and before is not None:
        kept = before["up"]
        up = kept if abs(geom.dot(kept, normal)) < 0.9 else None
    x, y, z = frame(normal, up)
    wide = float(width) if width is not None else before["width"]
    tall = wide * (pixels[1] / pixels[0] if pixels else before["height"] / before["width"])
    return {"center": middle, "normal": z, "up": y, "x": x, "width": wide, "height": tall,
            "transparency": before["transparency"] if before else 0}  # fmt: skip


def _write(tx, part, held, name, image, wanted):
    """Commit the placement on ``held`` (None: a new image named ``name``)."""
    nx = tx.nx
    known = {int(i.Tag) for i in part.Images}
    target = held if held is not None else nx.Display.RasterImage.Null
    corners = _corners(wanted["center"], wanted["x"], wanted["up"], wanted["width"],
                       wanted["height"])  # fmt: skip
    with display_images.building(tx, part.Images.CreateRasterImageBuilder, target) as b:
        if image is not None:
            b.ImageFile = str(image)
        b.Target = part.Planes.CreatePlane(
            nx.Point3d(*wanted["center"]),
            nx.Vector3d(*wanted["normal"]),
            nx.SmartObject.UpdateOption.WithinModeling,
        )
        b.SizeOption = nx.Display.ImageBaseBuilder.SizeOptions.UserDefined
        b.SetCornerPoints(*(nx.Point3d(*p) for p in corners))
        b.OverallTranslucency = int(wanted["transparency"])
        made = b.commit()
    if held is not None:
        return held
    if made is None:
        made = next((i for i in part.Images if int(i.Tag) not in known), None)
    readback.expect(made is not None, "reference_image", "NX made no image")
    got = result.rename(tx, made, name)
    readback.expect(got.casefold() == name.casefold(), "image_name", name=got)
    return made


def _check(tx, part, image, wanted) -> ImageRow:
    row = _read(tx, part, image)
    readback.expect_close([row["width"], row["height"]], [wanted["width"], wanted["height"]],
                          "image_size")  # fmt: skip
    readback.expect_close(row["center"], wanted["center"], "image_center",
                          geom.tol(wanted["center"], [wanted["width"]] * 3))  # fmt: skip
    readback.expect_same_direction(row["normal"], wanted["normal"], "image_normal")
    readback.expect_same_direction(row["up"], wanted["up"], "image_up")
    readback.expect(row["transparency"] == int(wanted["transparency"]), "image_transparency",
                    transparency=row["transparency"])  # fmt: skip
    return row


def _delete(tx, part, image) -> None:
    tag = int(image.Tag)
    with native(default="NX_ERROR"):
        tx.session.UpdateManager.AddToDeleteList([image])
    model.update(tx)
    readback.expect(tag not in {int(i.Tag) for i in part.Images}, "image_deleted")


@restorer("nx_set_reference_image")
def _restore_image(tx, data: dict, *, apply: bool) -> str:
    """Delete the image a call placed, or put a changed one back where it was; refused when
    it changed since or its picture was replaced."""
    name, before, after = str(data["name"]), data["before"], data["after"]
    with display_shown.shown(tx) as part:
        image = _find(part, name)
        if image is None:
            fail("NX_NOT_FOUND", f"Reference image {name} no longer exists", details={"name": name})
        if data.get("new_image"):
            fail("NX_UNSUPPORTED_OPTION", f"The picture of {name} was replaced: the earlier file is "
                 "not kept", hint="Set the earlier image with nx_set_reference_image")  # fmt: skip
        now = _read(tx, part, image)
        moved = (
            geom.dist(now["center"], after["center"])
            + abs(now["width"] - after["width"])
            + abs(now["height"] - after["height"])
        )
        turned = geom.dist(now["normal"], after["normal"]) + geom.dist(now["up"], after["up"])
        if (
            moved > geom.tol(after["center"], [after["width"]] * 3)
            or turned > TURN_TOL
            or now["transparency"] != after["transparency"]
        ):
            fail("NX_DEPENDENCY_ORDER", f"Reference image {name} changed since",
                 details={"image": dict(now)})  # fmt: skip
        if before is None:
            if apply:
                _delete(tx, part, image)
            return f"reference image {name} deleted (the operation placed it)"
        if apply:
            wanted = {**before, "x": geom.cross(before["up"], before["normal"])}
            _write(tx, part, image, name, None, wanted)
            _check(tx, part, image, wanted)
    return f"reference image {name} back in its place"
