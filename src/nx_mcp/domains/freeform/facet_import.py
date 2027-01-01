"""Import an STL file as convergent bodies of the work part.

``nx_import_model`` reads an STL as NX's older facet body; here the mesh arrives as an
ordinary body that Boolean, trim and the mesh tools take: ``CreateSTLImportBuilder`` with
``FacetBodyType`` Psm (a convergent body), proven on live NX 2406. ``MinimumFacetNumber``
starts at 100 and drops smaller pieces, so it is set to 1. NX makes one body per connected
piece and turns a facet wound the wrong way round, so neither is left to repair.

The file is read in Python first: a broken one never reaches NX, and its facet count and
extent are what the result is checked against. NX gets a copy in the staging folder, which
the kernel removes, so nothing is written beside the caller's file.
"""

from __future__ import annotations

import math
import shutil
import struct
from pathlib import Path
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, PathTo
from nx_mcp.domains.freeform import facet_common as fc
from nx_mcp.domains.freeform.common import Bounds
from nx_mcp.kit import builders, files, geom, readback, result, units

MAX_FILE = 1 << 30
MILLIMETRES = {"mm": 1.0, "m": 1000.0, "in": 25.4}
STL_UNITS = {"mm": "Millimeters", "m": "Meters", "in": "Inches"}


class ImportedMesh(fc.MeshRow):
    body: result.Row


class ImportMeshData(TypedDict):
    path: str
    units: str
    file_facets: int
    bodies: list[ImportedMesh]
    bounds: Bounds  # of the file, in part units


def _bad(message, path):
    fail("NX_IMPORT_FAILED", f"{path.name}: {message}", field="/path", retry="after_fix")


class _Extent:
    """The number of facets and the box of a mesh file."""

    def __init__(self):
        self.facets = 0
        self.low, self.high = [math.inf] * 3, [-math.inf] * 3

    def take(self, p):
        if not all(map(math.isfinite, p)):
            raise ValueError("a coordinate is not a finite number")
        for i in range(3):
            self.low[i], self.high[i] = min(self.low[i], p[i]), max(self.high[i], p[i])


def _binary_stl(data, count) -> _Extent:
    out = _Extent()
    out.facets = count
    for values in struct.iter_unpack("<12fH", memoryview(data)[84 : 84 + 50 * count]):
        for k in (3, 6, 9):
            out.take(values[k : k + 3])
    return out


def _text_stl(path) -> _Extent:
    out, corners = _Extent(), 0
    with path.open(encoding="ascii", errors="replace") as lines:
        for line in lines:
            words = line.split()
            if words and words[0].lower() == "vertex":
                out.take([float(v) for v in words[1:4]])
                corners += 1
    if corners % 3:
        raise ValueError("a facet has not three corners")
    out.facets = corners // 3
    return out


def _stl(path) -> _Extent:
    data = path.read_bytes()
    count = struct.unpack_from("<I", data, 80)[0] if len(data) >= 84 else -1
    if count >= 0 and len(data) == 84 + 50 * count:
        return _binary_stl(data, count)
    if data[:5].lower() == b"solid":
        return _text_stl(path)
    raise ValueError("the size does not match its facet count: the file is cut off or no STL")


def _examine(path) -> _Extent:
    """Facets and box of the file; a file that is not a mesh is refused before NX."""
    if path.stat().st_size > MAX_FILE:
        _bad("the file is over 1 GB", path)
    try:
        found = _stl(path)
    except (ValueError, IndexError, struct.error) as error:
        _bad(f"not a readable STL file ({error})", path)
    if not found.facets:
        _bad("the file has no facets", path)
    return found


def _import_stl(tx, staged, unit, clean):
    F = tx.nx.Facet.STLImportBuilder
    with (
        fc.licensed(tx, "solid_modeling", "nx_masterfem"),
        builders.build(tx, tx.part.FacetedBodies.CreateSTLImportBuilder) as b,
    ):
        b.File = str(staged)
        b.FacetBodyType = F.FacetBodyTypes.Psm
        b.STLFileUnits = getattr(F.STLFileUnitsTypes, STL_UNITS[unit])
        b.CleanUp = clean
        b.MinimumFacetNumber = 1
        b.ShowInformationWindow = False
        b.commit()


@tool(
    effect="model",
    label="Import mesh",
    summary="Import the mesh {path}",
    keywords=(
        "import stl",
        "import scan",
        "stl to body",
        "convergent import",
        "mesh file",
        "3d scan",
    ),
    requires=("work_part", "no_active_sketch"),
    cost="long",
    example={"path": "scans/housing.stl", "units": "mm"},
)
def nx_import_mesh(
    tx: Tx,
    *,
    path: Annotated[str, PathTo("read", ".stl")],
    units: Annotated[
        Literal["mm", "m", "in"],
        Doc("The file's length unit, which it does not name; default the part's"),
    ]
    | None = None,
    clean: Annotated[bool, Doc("Repair folded and faulty facets on the way in")] = False,
) -> ImportMeshData:
    """Import an STL file into the work part as mesh (convergent) bodies. Boolean and
    the mesh tools accept them. Next: nx_measure_facet_body for holes and faults. As NX's
    older facet body, or other formats: nx_import_model."""
    source = Path(path)
    return _run(tx, source, units, bool(clean))


def _run(tx, source, unit, clean) -> ImportMeshData:
    if unit is None:
        unit = units.part_units(tx)
    with tx.checks():
        found = _examine(source)
        known = fc.tags(tx.part.Bodies)
        factor = MILLIMETRES[unit] / MILLIMETRES[units.part_units(tx)]
        low, high = geom.scale(found.low, factor), geom.scale(found.high, factor)
    staged = files.temp_path(tx.workspace.root, "input.stl", tx.operation_id)
    shutil.copyfile(source, staged)
    _import_stl(tx, staged, unit, clean)
    made = fc.new_bodies(tx, known)
    readback.expect(bool(made) and all(map(fc.is_convergent, made)), "bodies",
                    "NX imported no mesh body", new_bodies=len(made))  # fmt: skip
    meshes = [fc.read(tx, b) for b in made]
    total = sum(m.facets for m in meshes)
    if total != found.facets:
        readback.expect(clean or 0.9 * found.facets <= total <= found.facets, "facets",
                        "NX did not import every facet", imported=total,
                        in_file=found.facets)  # fmt: skip
        tx.warn("NX_NOTE", f"{total} of the file's {found.facets} facets were imported")
    if shapes := fc.shapes(tx, *meshes):
        lows = [min(s.low[i] for s in shapes) for i in range(3)]
        highs = [max(s.high[i] for s in shapes) for i in range(3)]
        margin = 1e-4 * geom.dist(low, high) + 10 * fc.small(tx)
        readback.expect_close(lows + highs, [*low, *high], "bounds", margin)
    return {
        "path": files.relative(source, tx.workspace.root),
        "units": unit,
        "file_facets": found.facets,
        "bodies": [
            {"body": tx.ref(b, kind="body"), **m.row()} for b, m in zip(made, meshes, strict=True)
        ],
        "bounds": {"min": low, "max": high},
    }
