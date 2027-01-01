"""nx_import_mesh on the shared fake: the file is read, imported as convergent, compared."""

import struct
import tempfile
from pathlib import Path

import pytest

from nx_mcp.core import catalogue, kernel
from tests.kit import run
from tests.kit.kernel import Result, services
from tests.unit.freeform.fakes import nx_refuses
from tests.unit.freeform.test_facet_topology import (
    BOX,
    box_faces,
    facet_nx,
    flat_list,
    mesh,
)

TOOL, STL = "nx_import_mesh", "STLImportBuilder"


def ascii_stl(triangles):
    lines = ["solid box"]
    for t in triangles:
        lines += ["facet normal 0 0 0", "outer loop"]
        lines += ["vertex " + " ".join(f"{v:g}" for v in p) for p in t] + ["endloop", "endfacet"]
    return ("\n".join([*lines, "endsolid box"]) + "\n").encode()


def binary_stl(triangles):
    rows = [struct.pack("<12fH", 0, 0, 0, *(v for p in t for v in p), 0) for t in triangles]
    return b"solid but binary".ljust(80) + struct.pack("<I", len(rows)) + b"".join(rows)


@pytest.fixture
def fx():
    nx = facet_nx()
    nx.scale = 1.0
    triangles = flat_list(box_faces(BOX))

    def scaled(faces):
        return [tuple(tuple(v * nx.scale for v in p) for p in t) for t in faces]

    nx.on_commit(STL, lambda b: mesh(nx, [scaled(triangles)]))
    nx.root = Path(tempfile.mkdtemp(prefix="nx-facet-")).resolve()  # no 8.3 names
    return nx


def call(nx, **args):
    """``tests.kit.run`` with the fake's own workspace, so the file exists there."""
    spec = catalogue.load()[TOOL]
    host = services(nx)
    host.root = nx.root
    host.workspace = type(host.workspace)(nx.root)
    return Result(kernel.run(spec, args, kernel.Context(host)))


@pytest.mark.parametrize("write", [ascii_stl, binary_stl])
def test_an_stl_arrives_as_one_convergent_body(fx, write):
    (fx.root / "box.stl").write_bytes(write(flat_list(box_faces(BOX))))
    ok = call(fx, path="box.stl")
    assert ok.ok and not ok.warnings, ok
    (row,) = ok.data["bodies"]
    assert row["facets"] == ok.data["file_facets"] == 12 and row["closed"] is True
    assert row["volume"] == pytest.approx(8000) and row["area"] == pytest.approx(2800)
    b, F = fx.last(STL), fx.nx.Facet.STLImportBuilder
    assert b.FacetBodyType is F.FacetBodyTypes.Psm and b.MinimumFacetNumber == 1
    assert b.STLFileUnits is F.STLFileUnitsTypes.Millimeters and b.CleanUp is False
    assert ok.data["units"] == "mm" and ok.data["bounds"] == {"min": BOX[:3], "max": BOX[3:]}
    assert fx.live_builders == 0 and Path(b.File).name.endswith("input.stl")
    assert ".nx-mcp" in Path(b.File).parts and not Path(b.File).exists()


def test_the_unit_scales_the_check(fx):
    (fx.root / "box.stl").write_bytes(ascii_stl(flat_list(box_faces(BOX))))
    fx.scale = 25.4
    ok = call(fx, path="box.stl", units="in")
    assert ok.ok and ok.data["bounds"]["max"] == pytest.approx([1016, 508, 254]), ok
    fx.scale = 1.0
    count = len(fx.part.Bodies)
    bad = call(fx, path="box.stl", units="in")
    assert bad.error["details"]["check"] == "bounds" and bad.mutation_outcome == "rolled_back", bad
    assert len(fx.part.Bodies) == count and fx.live_builders == 0


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("cut.stl", binary_stl(flat_list(box_faces(BOX)))[:-30]),
        ("empty.stl", b"solid x\nendsolid x\n"),
        ("short.stl", b"solid testpart\nendsolid testpart\n\n"),  # 34 bytes: 84 - 50
        ("odd.stl", b"solid x\nvertex 0 0 0\nvertex 1 0 0\nendsolid x\n"),
        ("nan.stl", b"solid x\nvertex 0 0 0\nvertex 1 0 0\nvertex nan inf 0\nendsolid x\n"),
        ("word.stl", b"solid x\nvertex 0 0 zero\nendsolid x\n"),
    ],
)
def test_a_broken_file_never_reaches_nx(fx, name, data):
    (fx.root / name).write_bytes(data)
    bad = call(fx, path=name)
    assert bad.error["code"] == "NX_IMPORT_FAILED" and bad.error["field"] == "/path", bad
    assert bad.mutation_outcome == "not_started" and not fx.builders


def test_units_licence_and_missing_facets(fx):
    (fx.root / "box.stl").write_bytes(ascii_stl(flat_list(box_faces(BOX))))
    bad = call(fx, path="box.stl", units="cm")
    assert bad.error["field"] == "/units" and not fx.builders, bad
    fx.on_commit(STL, lambda b: mesh(fx, [flat_list(box_faces(BOX))[:6]]))
    bad = call(fx, path="box.stl")
    assert bad.error["details"]["check"] == "facets" and not len(fx.part.Bodies), bad
    fx.on_commit(STL, lambda b: None)
    bad = call(fx, path="box.stl")
    assert bad.error["details"]["check"] == "bodies", bad
    nx_refuses(fx, STL, "solid_modeling", "nx_masterfem")
    bad = call(fx, path="box.stl")
    assert bad.error["code"] == "NX_LICENSE_UNAVAILABLE" and fx.live_builders == 0, bad


def test_a_missing_file_is_refused():
    bad = run(facet_nx(), TOOL, path="none.stl")
    assert not bad.ok and bad.mutation_outcome == "not_started", bad
