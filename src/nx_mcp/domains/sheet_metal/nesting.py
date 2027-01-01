"""``nx_analyze_nesting``: how many stock sheets a set of flat parts needs (NX 2D Nesting).

Found on NX 2406:

- NX nests in a program of its own, ``NXBIN/NXNestingServer.exe``, which needs the .NET 6
  runtime; the NX installation does not bring it. Without it the program ends at once ("You
  must install .NET" in the Windows event log) and ``StartNesting`` waits for it forever, so
  the runtime is looked for first.
- NX's own defaults nest nothing: the program refuses the request within 50 ms and NX only
  logs "Nest server failure". It needs a direction (``NestDirection`` reads 0 but is sent
  empty until it is set), a time limit (``NestTime``, seconds, default 0) and the layers whose
  curves are outlines (default: "Remnants" only). ``AddLayerToCutLayers`` takes numbers, so an
  outline on a named layer cannot be nested. NX writes a Flat Pattern on layer 1; all of 0 to
  256 are given, and bend lines among them change no area.
- ``CutLength`` is always 0: not reported. ``Utilization`` is a percentage of the sheets used.
- ``CreateNestingPart`` reads a DXF outline (``IsValid`` True). Without
  ``NestingSettings.OutputFilePath`` ``StartNesting`` returns at once with no solution and no
  error (NX's log: "Output directory validation failed"): the file goes to a staging folder
  that is removed.
- ``BestSolution`` is uninitialized memory without a solution (819984784 sheets): only a
  nesting listed by ``GetNestedSolutions`` is reported.

A .prt needs a Flat Pattern; parts NX leaves open are reported, never closed. The builder is destroyed without a commit.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Annotated, Any, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items, Length, PathTo, Range, forbid_extra
from nx_mcp.domains.sheet_metal import common
from nx_mcp.kit import builders, files, licenses, readback, result

LICENSE = ("nx_2d_nesting",)
ROTATIONS = {"free": "Free", "none": "None", "90": "Degrees90", "180": "Degrees180"}
LAYERS = range(257)
DOTNET = "6"  # NXNestingServer.runtimeconfig.json: Microsoft.NETCore.App 6.0.0
Size = Annotated[Length, Range(gt=0)]
Gap = Annotated[Length, Range(ge=0)]
Count = Annotated[int, Range(ge=1, le=10000)]


class _Part(TypedDict):
    path: Annotated[str, PathTo("read", ".prt", ".dxf")]


class NestPart(_Part, total=False):
    quantity: Count
    rotation: Annotated[Literal["free", "none", "90", "180"], Doc("Turns allowed (grain)")]


class _Sheet(TypedDict):
    length: Size
    width: Size


class NestSheet(_Sheet, total=False):
    quantity: Count


forbid_extra(NestPart)
forbid_extra(NestSheet)


class PartRow(TypedDict):
    path: str
    quantity: int
    thickness: float | None
    material: str


class SolutionRow(TypedDict):
    id: int
    sheets: int
    nested: int
    unplaced: int
    utilization: float


class NestingData(TypedDict):
    requested: int
    best: SolutionRow
    solutions: list[SolutionRow]
    parts: list[PartRow]


def _runtime() -> Path | None:
    """The .NET runtime NX's nesting program starts on, or None (a .NET program looks in
    DOTNET_ROOT when it is set, else in Program Files)."""
    root = os.environ.get("DOTNET_ROOT_X64") or os.environ.get("DOTNET_ROOT")
    base = Path(root or Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "dotnet")
    found = sorted((base / "shared" / "Microsoft.NETCore.App").glob(f"{DOTNET}.*"))
    return found[-1] if found else None


def _row(solution) -> SolutionRow:
    return {
        "id": int(solution.Identifier),
        "sheets": int(solution.NumberOfSheetsUsed),
        "nested": int(solution.NumberOfPartsNested),
        "unplaced": int(solution.NumberOfUnplacedParts),
        "utilization": result.measured(solution.Utilization, "utilization"),
    }


@tool(
    effect="read",
    label="Analyze sheet nesting",
    summary=lambda a, say: f"Nest {len(a['parts'])} part file(s) on sheets",
    keywords=(
        "nesting",
        "sheet utilization",
        "material yield",
        "how many sheets",
        "stock sheets",
        "nest dxf",
        "scrap",
    ),
    requires=("work_part",),
    cost="long",
    example={
        "parts": [{"path": "out/bracket.dxf", "quantity": 40}],
        "sheets": [{"length": 2000, "width": 1000}],
        "thickness": 2,
    },
)
def nx_analyze_nesting(
    tx: Tx,
    *,
    parts: Annotated[list[NestPart], Items(1, 100), Doc("Quantities default to 1")],
    sheets: Annotated[list[NestSheet], Items(1, 20), Doc("Stock")],
    thickness: Size,
    spacing: Annotated[Gap, Doc("Between parts")] | None = None,
    margin: Annotated[Gap, Doc("At the sheet edges")] | None = None,
    time_limit: Annotated[float, Range(ge=1, le=300), Doc("Seconds; NX waits")] = 5,
) -> NestingData:
    """Nest flat parts on stock sheets and report sheets used and utilization (percent).
    Writes no layout file. A .prt needs a saved Flat Pattern; a DXF (nx_export_flat_pattern) its
    outline on a numbered layer, 0 to 256. Needs the 2D nesting license and the .NET 6 runtime
    on the NX computer."""
    if _runtime() is None:
        fail(
            "NX_CATALOG_UNAVAILABLE",
            f"NX's nesting program needs the .NET {DOTNET} runtime, which this computer lacks",
            hint=f"Ask the engineer to install the .NET {DOTNET} runtime (x64)",
        )
    for i, s in enumerate(sheets):
        room = min(float(s["length"]), float(s["width"]))
        if 2.0 * float(margin or 0.0) >= room:
            fail("NX_INVALID_ARGUMENT", f"margin {float(margin or 0.0):g} on both edges leaves "
                 f"nothing of sheet {i}, {room:g} wide", field="/margin")  # fmt: skip
    requested = sum(int(p.get("quantity", 1)) for p in parts)
    manager = common.manager(tx)
    root = tx.workspace.root
    rows: list[PartRow] = []
    loaded = {int(p.Tag) for p in tx.session.Parts}
    output = files.temp_path(root, "nesting.prt", tx.operation_id)
    try:
        solutions, best = _nest(
            tx, manager, parts, sheets, thickness, spacing, margin, time_limit, output, rows
        )
    finally:
        shutil.rmtree(output.parent, ignore_errors=True)
    if best is None:
        fail(
            "NX_UNSUPPORTED_OPTION",
            "NX's nesting program returned no nesting",
            hint="Check that each DXF outline is closed and on a numbered layer (0 to 256) and that "
            "the sheets are larger than the parts, or give a longer time_limit",
        )
    if best["nested"] + best["unplaced"] == 0:
        fail("NX_BUILD_FAILED", "NX found no nesting", hint="Check that the sheets are larger "
             "than the parts and have their thickness")  # fmt: skip
    readback.expect([r["quantity"] for r in rows] == [int(p.get("quantity", 1)) for p in parts],
                    "quantity", "NX changed the quantities")  # fmt: skip
    extra = sum(int(p.Tag) not in loaded for p in tx.session.Parts)
    if extra:
        tx.warn("NX_NOTE", f"NX loaded {extra} part file(s) to nest them and kept them open")
    if best["unplaced"]:
        tx.warn("NX_NOTE", f"{best['unplaced']} part(s) do not fit on the given sheets")
    return {"requested": requested, "best": best, "solutions": solutions[:20], "parts": rows}


def _nest(tx, manager, parts, sheets, thickness, spacing, margin, time_limit, output, rows):
    """``(solutions, best)`` of NX's nesting; ``rows`` receives the parts as NX read them."""
    with (
        licenses.attempt(tx, LICENSE),
        builders.build(tx, manager.CreateNestingBuilder) as b,
    ):
        for i, p in enumerate(parts):
            tx.checkpoint()
            item = b.CreateNestingPart(str(p["path"]), False)
            item.Quantity = int(p.get("quantity", 1))
            if "rotation" in p:
                kinds = tx.nx.NestingPart.Rotations
                name = ROTATIONS[p["rotation"]]
                item.Rotation = getattr(kinds, "NotSet" if name == "None" else name)
            shown = files.relative(p["path"], tx.workspace.root)
            if not item.IsValid:
                fail("NX_WRONG_GEOMETRY", f"NX cannot nest {shown}", field=f"/parts/{i}/path",
                     hint="A .prt needs a Flat Pattern feature and must be saved; a DXF needs "
                     "a closed outline")  # fmt: skip
            rows.append(
                {
                    "path": shown,
                    "quantity": int(item.Quantity),
                    "thickness": result.denoise(float(item.Thickness)) or None,  # 0: a DXF has none
                    "material": str(item.Material or ""),
                }
            )
        for s in sheets:
            stock = b.CreateNestingStock(float(s["length"]), float(s["width"]), float(thickness))
            stock.Quantity = int(s.get("quantity", 1))
        options: Any = b.NestingSettings
        options.OutputFilePath = str(output)
        options.NestDirection = tx.nx.NestingSettings.NestDirections.BottomLeft
        options.NestTime = float(time_limit)
        for layer in LAYERS:
            options.AddLayerToCutLayers(layer)
        if spacing is not None:
            options.PartToPartDistance = float(spacing)
        if margin is not None:
            options.EdgeToPartDistanceOption = (
                tx.nx.NestingSettings.EdgeToPartDistanceOptions.Single
            )
            options.EdgeToPartDistance = float(margin)
        b.StartNesting()
        solutions = [_row(s) for s in b.GetNestedSolutions() or ()]
        # Without a solution, BestSolution is uninitialized memory.
        found = b.BestSolution if solutions else None
        best = _row(found) if found is not None else None
    return solutions, best
