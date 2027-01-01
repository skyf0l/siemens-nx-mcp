"""nx_analyze_nesting on the shared fake, through the real kernel."""

from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from nx_mcp.domains.sheet_metal import nesting
from tests.kit import run
from tests.kit.kernel import services
from tests.unit.sheet_metal.fakes import Enums, sm_nx

TOOL = "nx_analyze_nesting"
SHEETS = [{"length": 500, "width": 300}]


@pytest.fixture(autouse=True)
def dotnet(tmp_path, monkeypatch):
    monkeypatch.delenv("DOTNET_ROOT_X64", raising=False)
    monkeypatch.setenv("DOTNET_ROOT", str(tmp_path / "dotnet"))
    folder = tmp_path / "dotnet" / "shared" / "Microsoft.NETCore.App" / "6.0.36"
    folder.mkdir(parents=True)
    return folder


def nest_nx(nested=4, unplaced=0, valid=True, best=True, solved=True):
    nx = sm_nx()
    root = services(nx).workspace.root
    (root / "blank.dxf").write_text("0\nEOF\n")
    nx.nx.NestingPart = Enums()
    nx.nx.NestingSettings = Enums()
    nx.nested = []
    solution = NS(Identifier=1, NumberOfSheetsUsed=1, NumberOfPartsNested=nested,
                  NumberOfUnplacedParts=unplaced, Utilization=13.3)  # fmt: skip

    def factory():
        b = nx.builder("NestingBuilder")

        def part(path, sub):
            item = NS(path=path, sub=sub, Quantity=1, IsValid=valid, Thickness=0.0, Material="")
            nx.nested.append(item)
            return item

        object.__setattr__(b, "CreateNestingPart", part)
        object.__setattr__(b, "GetNestedSolutions", lambda: [solution] if solved else [])
        if not solved:  # NX 2406 answers from uninitialized memory then
            solution.NumberOfSheetsUsed, solution.NumberOfPartsNested = 819984784, 1
        object.__setattr__(b, "BestSolution", solution if best else None)
        return b

    nx.part.Features.SheetmetalManager.CreateNestingBuilder = factory
    return nx


def test_parts_are_nested_and_no_builder_is_committed():
    nx = nest_nx()
    ok = run(nx, TOOL, parts=[{"path": "blank.dxf", "quantity": 4, "rotation": "90"}],
             sheets=[{"length": 500, "width": 300, "quantity": 2}], thickness=2, spacing=5,
             margin=10)  # fmt: skip
    assert ok.ok, ok
    assert ok.data["requested"] == 4 and ok.data["best"]["nested"] == 4
    assert ok.data["parts"] == [
        {"path": "blank.dxf", "quantity": 4, "thickness": None, "material": ""}
    ]
    (item,) = nx.nested
    assert item.sub is False and item.Rotation == "Rotations.Degrees90"
    b = nx.last("NestingBuilder")
    assert b.CreateNestingStock.calls[0][0] == (500.0, 300.0, 2.0)
    assert b.NestingSettings.PartToPartDistance == 5
    assert b.NestingSettings.EdgeToPartDistanceOption == "EdgeToPartDistanceOptions.Single"
    staged = Path(b.NestingSettings.OutputFilePath)  # NX nests nothing without it
    assert staged.is_relative_to(services(nx).workspace.root) and not staged.parent.exists()
    assert b.NestingSettings.NestDirection == "NestDirections.BottomLeft"
    assert b.NestingSettings.NestTime == 5  # NX's own default, 0, nests nothing
    layers = [c[0][0] for c in b.NestingSettings.AddLayerToCutLayers.calls]
    assert layers == list(range(257))
    assert b.StartNesting.calls and b.commits == 0 and nx.live_builders == 0
    assert ok.mutation_outcome == "not_applicable"


def test_parts_left_over_are_a_note():
    nx = nest_nx(nested=3, unplaced=1)
    ok = run(nx, TOOL, parts=[{"path": "blank.dxf", "quantity": 4, "rotation": "none"}],
             sheets=SHEETS, thickness=2)  # fmt: skip
    assert ok.ok and ok.data["best"]["unplaced"] == 1 and ok.warnings
    assert nx.nested[0].Rotation == "Rotations.NotSet"  # Python cannot name a member None


@pytest.mark.parametrize(
    "made", [{"valid": False}, {"best": False}, {"nested": 0}, {"solved": False}]
)
def test_unusable_files_and_empty_results_are_errors(made):
    nx = nest_nx(**made)
    bad = run(nx, TOOL, parts=[{"path": "blank.dxf"}], sheets=SHEETS, thickness=2)
    assert not bad.ok and nx.live_builders == 0
    if "valid" in made:
        assert bad.error["field"] == "/parts/0/path"
    elif "nested" in made:
        assert bad.error["code"] == "NX_BUILD_FAILED"
    else:
        assert bad.error["code"] == "NX_UNSUPPORTED_OPTION"


def test_margins_that_leave_no_sheet_are_refused():
    nx = nest_nx()
    bad = run(nx, TOOL, parts=[{"path": "blank.dxf"}], sheets=SHEETS, thickness=2, margin=150)
    assert bad.error["code"] == "NX_INVALID_ARGUMENT" and bad.error["field"] == "/margin", bad


def test_files_are_checked_inside_the_list_before_nx():
    nx = nest_nx()
    for path in ("missing.dxf", "../out.dxf", "blank.step"):
        bad = run(nx, TOOL, parts=[{"path": "blank.dxf"}, {"path": path}], sheets=SHEETS,
                  thickness=2)  # fmt: skip
        assert not bad.ok and bad.error["field"].startswith("/parts/1"), bad
    assert nx.builders == []


def test_parts_nx_leaves_open_are_reported():
    nx = nest_nx()
    make = nx.part.Features.SheetmetalManager.CreateNestingBuilder

    def factory():
        b = make()
        object.__setattr__(
            b, "StartNesting", lambda: nx.session.Parts.append(NS(Tag=987654, FullPath="flat.prt"))
        )
        return b

    nx.part.Features.SheetmetalManager.CreateNestingBuilder = factory
    ok = run(nx, TOOL, parts=[{"path": "blank.dxf"}], sheets=SHEETS, thickness=2)
    assert ok.ok, ok
    assert any("kept them open" in w["message"] for w in ok.warnings)


@pytest.mark.parametrize("installed", [None, "8.0.11"])
def test_without_dotnet_6_nx_is_never_asked(dotnet, installed):
    """NX's nesting program cannot start then, and NX would wait for it forever."""
    dotnet.rmdir()
    if installed:
        (dotnet.parent / installed).mkdir()
    nx = nest_nx()
    bad = run(nx, TOOL, parts=[{"path": "blank.dxf"}], sheets=SHEETS, thickness=2)
    assert bad.error["code"] == "NX_CATALOG_UNAVAILABLE" and ".NET 6" in bad.error["message"]
    assert nx.builders == []


def test_dotnet_is_looked_for_in_program_files(tmp_path, monkeypatch):
    monkeypatch.delenv("DOTNET_ROOT")
    monkeypatch.setenv("PROGRAMFILES", str(tmp_path))
    assert nesting._runtime().name == "6.0.36"
    monkeypatch.setenv("PROGRAMFILES", str(tmp_path / "none"))
    assert nesting._runtime() is None
