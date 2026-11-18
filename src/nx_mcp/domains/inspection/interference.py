"""Interference and clearance between bodies, and the inspection report ZIP
(tool-surface 3.9).

Pairs are distinct body pairs (component occurrences included, nested ones too). A
bounding-box broad phase skips pairs whose boxes are farther apart than the clearance
without native work, so ``max_pairs`` limits only the native checks; the result reports
how many pairs it skipped that way (``skipped_pairs``, ``counts.skipped`` and
``skipped_reason``). ``counts`` classifies the natively checked pairs only: a skipped
pair is never counted as ``clear``. A pair at zero distance runs NX's
solid interference, whose temporary interference bodies give the overlap volume and
are always rolled back (``tx.scratch``). NX 2406 findings kept here:

- If that rollback fails the call fails as ``NX_ROLLBACK_FAILED`` (the model may
  hold leftover bodies) and the check's own error stays in ``details.original_error``.
- ``NX_TOO_MANY_OBJECTS`` is raised before any native
  pair check; ``details`` gives the pair counts.
"""

from __future__ import annotations

import contextlib
import html
import itertools
import json
import math
import zipfile
from pathlib import Path
from typing import Annotated, Any, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, classify, counted, fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items, Length, PathTo, PlaneByNormal, Range, RefTo
from nx_mcp.domains.inspection import common, health
from nx_mcp.kit import bodies as kbodies
from nx_mcp.kit import capture as kcapture
from nx_mcp.kit import display as kdisplay
from nx_mcp.kit import files, geom, measure, result, select

DEFAULT_PAIRS = 100
MAX_PAIRS = 10000
CONTACT = 1e-7  # part units: at or below this minimum distance a pair touches
# Part units cubed: NX reports coincident faces as an interference whose bodies have no
# volume (or none at all); at or below this overlap volume the pair touches (contact).
CONTACT_VOLUME = 1e-6
MAX_CLOSEUPS = 8
FLAGGED = ("penetration", "contact", "below_clearance")
SKIPPED_REASON = (
    "not checked: their bounding boxes are farther apart than the clearance ({clearance:g}), "
    "so they cannot touch; {how}"
)
CHECK_ALL = "include_clear=true checks and lists every pair"
Objects = Annotated[list[Annotated[str, RefTo("body", "feature", "component")]], Items(1, 500)]
MAX_ISOLATED = 50  # isolated bodies listed
MaxPairs = Annotated[int, Range(ge=1, le=MAX_PAIRS), Doc("Native pair checks allowed")]
Clearance = Annotated[Length, Doc("Minimum clearance, part units; 0 = interference only")]


class Pair(TypedDict, total=False):
    classification: str
    objects: list[result.Row]
    distance: float
    points: list[list[float]]
    overlap_volume: float
    overlap_box: dict[str, list[float]]


class _InterferenceData(TypedDict):
    pairs: list[Pair]
    # pairs per classification, natively checked ones only; skipped: not checked
    counts: dict[str, int]
    bodies: int
    pair_count: int
    checked_pairs: int
    skipped_pairs: int
    clearance: float
    skipped_sheet_bodies: list[result.Row]


class InterferenceData(_InterferenceData, total=False):
    skipped_reason: str  # why skipped pairs were not checked (with skipped_pairs > 0)
    # Bodies touching none of the other checked bodies (no contact or penetration): a
    # floating part when the whole assembly is checked. First MAX_ISOLATED; count: all.
    isolated: list[result.Row]
    isolated_count: int


def _envelope_gap(a, b):
    return math.sqrt(sum(max(a[i] - b[i + 3], b[i] - a[i + 3], 0.0) ** 2 for i in range(3)))


@contextlib.contextmanager
def temporary(tx):
    """``tx.scratch()`` that keeps the body's own error when the rollback also fails."""
    original = None
    try:
        with tx.scratch():
            try:
                yield
            except BaseException as error:
                original = error
                raise
    except NXError as error:
        if original is None or error is original or error.code != "NX_ROLLBACK_FAILED":
            raise
        own = classify(original)
        error.details = {
            **(error.details or {}),
            "original_error": {"code": own.code, "message": own.message, "nx_code": own.nx_code},
        }
        raise error from original


def _overlap(tx, a, b):
    """``(classification, overlap volume, overlap box)`` of a touching pair (solid
    interference); the box bounds the interference bodies. An interference without
    volume (faces lying on each other) is contact, not penetration."""
    part = tx.part
    outcome = tx.nx.GeometricAnalysis.SimpleInterference.Result
    with temporary(tx):
        with native():
            check = part.AnalysisManager.CreateSimpleInterferenceObject()
        try:
            with native():
                check.InterferenceType = (
                    tx.nx.GeometricAnalysis.SimpleInterference.InterferenceMethod.InterferenceSolid
                )
                check.FirstBody.Value = a
                check.SecondBody.Value = b
                found = check.PerformCheck()
            if found == outcome.InterferenceExists:
                # NX 2406: GetInterferenceResults raises "Cannot finish operation" (820022)
                # unless an interference exists.
                with native():
                    solids = [r for r in check.GetInterferenceResults() if r.IsSolidBody]
                if not solids:
                    return "contact", 0.0, None
                low, high = measure.bounds(tx, solids)
                volume = measure.volume(tx, solids)
                kind = "penetration" if volume > CONTACT_VOLUME else "contact"
                return kind, volume, {"min": low, "max": high}
            if found == outcome.OnlyEdgesOrFacesInterfere:
                return "contact", 0.0, None
            if found == outcome.NoInterference:
                return "clear", 0.0, None
            fail("NX_INCOMPLETE_RESULT", "NX could not classify this pair")
        finally:
            with contextlib.suppress(Exception):
                check.Reset()
            with contextlib.suppress(Exception):
                check.Destroy()


def analyze(
    tx, found, pairs, *, clearance, max_pairs, include_clear, include_contact, sheets=(),
    check_all=CHECK_ALL, isolated_among=None,
):  # fmt: skip
    """Classify body pairs: penetration, contact, below_clearance or clear.
    ``isolated_among``: body tags isolated is reported for (default: every paired body)."""
    with native():
        boxes = {
            int(b.Tag): [float(v) for v in tx.uf.ModlGeneral.AskBoundingBox(b.Tag)] for b in found
        }
    checked = [
        (a, b)
        for a, b in pairs
        if include_clear
        or _envelope_gap(boxes[int(a.Tag)], boxes[int(b.Tag)]) <= clearance + CONTACT
    ]
    skipped = len(pairs) - len(checked)
    if len(checked) > max_pairs:
        fail(
            "NX_TOO_MANY_OBJECTS",
            f"{len(checked)} of {len(pairs)} body pairs need a native check, more than "
            f"max_pairs={max_pairs}; no pair was checked",
            field="/max_pairs",
            hint=f"Select smaller groups or raise max_pairs (at most {MAX_PAIRS})",
            details={"pairs": len(pairs), "native_pairs": len(checked), "max_pairs": max_pairs},
        )
    # Skipped pairs are not counted as clear: only a native check classifies a pair.
    counts = {"penetration": 0, "contact": 0, "below_clearance": 0, "clear": 0, "skipped": skipped}
    reports = []
    touching: set[int] = set()
    for index, (a, b) in enumerate(checked):
        tx.checkpoint(index, len(checked))
        with native():
            distance, p1, p2, _accuracy = tx.session.Measurement.GetMinimumDistance(a, b)
        distance = result.measured(distance)
        kind, volume, box = _overlap(tx, a, b) if distance <= CONTACT else ("clear", 0.0, None)
        if kind == "clear" and distance < clearance:
            kind = "below_clearance"
        counts[kind] += 1
        if kind in ("penetration", "contact"):
            touching.update((int(a.Tag), int(b.Tag)))
        if kind == "clear" and not include_clear or kind == "contact" and not include_contact:
            continue
        pair = {
            "classification": kind,
            "objects": [tx.ref(x, kind="body") for x in (a, b)],
            "distance": distance,
            "points": [geom.xyz(p1), geom.xyz(p2)],
        }
        if kind == "penetration":
            pair["overlap_volume"] = volume
            if box is not None:
                pair["overlap_box"] = box
        reports.append(pair)
    out: InterferenceData = {
        "pairs": reports,
        "counts": counts,
        "bodies": len(found),
        "pair_count": len(pairs),
        "checked_pairs": len(checked),
        "skipped_pairs": skipped,
        "clearance": clearance,
        "skipped_sheet_bodies": list(sheets),
    }
    if skipped:
        out["skipped_reason"] = SKIPPED_REASON.format(clearance=clearance, how=check_all)
    paired = {int(x.Tag) for pair in pairs for x in pair}  # bodies that were in some pair
    if isolated_among is not None:
        paired &= set(isolated_among)
    alone = [b for b in found if int(b.Tag) in paired and int(b.Tag) not in touching]
    if alone:
        out["isolated"] = [tx.ref(b, kind="body") for b in alone[:MAX_ISOLATED]]
        out["isolated_count"] = len(alone)
    return out


def _is_sheet(body) -> bool:
    return not getattr(body, "IsSolidBody", False)


def _groups(tx, objects, rest=False):
    """``(bodies, pairs, sheets)``: body groups per reference, or every solid body of the
    work part and its loaded components (sheet bodies skipped and returned as rows).
    ``rest``: the objects against each other and against every other solid of the
    assembly, never the rest against itself (after changing a few parts). ``chosen``:
    with ``rest``, the tags of the objects' bodies (isolated is reported among them only),
    else None."""
    sheets = []  # rows of the sheet bodies a whole-model check skips
    chosen = None
    if rest and objects is None:
        fail(
            "NX_INVALID_ARGUMENT",
            "against_rest needs objects: the parts to check against the rest",
            field="/against_rest",
        )
    if objects is None:
        everything = kbodies.require(kbodies.scope(tx, "assembly"))
        sheets = [tx.ref(b, kind="body") for b in everything if _is_sheet(b)]
        found = [b for b in everything if not _is_sheet(b)]
        if not found:
            fail(
                "NX_WRONG_GEOMETRY",
                "Interference needs solid bodies; the model has only "
                f"{counted(len(sheets), 'sheet body')}",
                field="/objects",
                details={"sheet_bodies": sheets[:20]},
            )
        groups = [[b] for b in found]
    else:
        groups = []
        for i, ref in enumerate(objects):
            obj = select.resolve(tx, ref, *common.TARGET_KINDS, field=f"/objects/{i}", tree=True)
            group = kbodies.require(kbodies.of(tx, obj), field=f"/objects/{i}")
            bad = [tx.ref(b, kind="body") for b in group if _is_sheet(b)]
            if bad:
                fail(
                    "NX_WRONG_GEOMETRY",
                    f"{ref} gives sheet body {bad[0]['id']}; interference needs solid bodies",
                    field=f"/objects/{i}",
                    hint="Pass solid bodies only, or omit objects: the whole-model check "
                    "skips sheet bodies",
                    details={"sheet_bodies": bad[:20]},
                )
            groups.append(group)
        found = list({int(b.Tag): b for g in groups for b in g}.values())
        if len(groups) == 1 and not rest:  # one object (a subassembly, a part): inside it
            groups = [[b] for b in found]
    pairs, seen = [], set()

    def add(first, second):
        for a in first:
            for b in second:
                key = tuple(sorted((int(a.Tag), int(b.Tag))))
                if key[0] != key[1] and key not in seen:
                    seen.add(key)
                    pairs.append((a, b))

    for first, second in itertools.combinations(groups, 2):
        add(first, second)
    if rest:
        chosen = {int(b.Tag) for b in found}
        everything = kbodies.scope(tx, "assembly")
        others = [b for b in everything if not _is_sheet(b) and int(b.Tag) not in chosen]
        sheets = [tx.ref(b, kind="body") for b in everything if _is_sheet(b)]
        add(found, others)
        found = found + others
    if not pairs:
        fail(
            "NX_INVALID_ARGUMENT",
            "The objects resolve to one solid body only; interference needs two",
            field="/objects",
        )
    return found, pairs, sheets, chosen


@tool(
    target="assembly",
    effect="read",
    label="Check interference",
    summary=lambda a, say: (
        "Interference of " + common.count_text(a, "objects", "object")
        if a.get("objects")
        else "Interference in the assembly"
    ),
    keywords=(
        "clash",
        "collision",
        "components collide",
        "interference",
        "overlap",
        "clearance between components",
        "gap check",
        "component clearance",
    ),
    requires=("work_part",),
    cost="long",
    example={"objects": ["o:4", "o:5"], "clearance": 1},
)
def nx_check_interference(
    tx: Tx,
    *,
    objects: Objects | None = None,
    clearance: Clearance = 0,
    max_pairs: MaxPairs = DEFAULT_PAIRS,
    include_clear: bool = False,
    include_contact: bool = True,
    against_rest: Annotated[bool, Doc("Objects vs all other solids only")] = False,
) -> InterferenceData:
    """Check interference and clearance between solid bodies. No objects: every solid of the
    work part and loaded components (sheets skipped); one object: the bodies inside it;
    several: each against the others. isolated: bodies touching none of the others.
    contact: touching, no overlap volume; penetration: overlap volume over 0. Pair points
    are closest points."""
    common.note_exploded(tx)
    clearance = float(clearance)  # the kernel converted the quantity to part units
    if clearance < 0:
        fail("NX_INVALID_ARGUMENT", "clearance must not be negative", field="/clearance")
    found, pairs, sheets, chosen = _groups(tx, objects, against_rest)
    return analyze(
        tx,
        found,
        pairs,
        clearance=clearance,
        max_pairs=max_pairs,
        include_clear=include_clear,
        include_contact=include_contact,
        sheets=sheets,
        isolated_among=chosen,
    )


# ---------------------------------------------------------------------------
# Inspection report


class _ReportRequired(TypedDict):
    path: str
    size: int
    sha256: str
    files: list[str]
    captures: int
    counts: dict[str, int]
    pairs: list[Pair]  # the report's pair table (report.json interference.pairs)


class ReportData(_ReportRequired, total=False):
    skipped_reason: str


WIDTH, HEIGHT = 1280, 800


def _view(tx):
    part = tx.session.Parts.Display
    if part is None:
        fail("NX_NO_WORK_PART", "No display part to capture")
    return part, part.ModelingViews.WorkView


def _capture(tx, folder, name, fit=True):
    _part, view = _view(tx)
    if fit:
        with native():
            view.Fit()
    target = folder / name
    kcapture.studio_png(tx, target, WIDTH, HEIGHT, style="shaded_with_edges")
    return target


def _closeup(tx, folder, name, pair_bodies, everything):
    """Isolate and highlight one pair, capture it; blanking is undone by the scratch."""
    keep = {int(b.Tag) for b in pair_bodies}
    with temporary(tx):
        with native():
            for body in everything:
                if int(body.Tag) not in keep:
                    body.Blank()
        try:
            with native():
                for body in pair_bodies:
                    body.Highlight()
            return _capture(tx, folder, name)
        finally:
            for body in pair_bodies:
                with contextlib.suppress(Exception):
                    body.Unhighlight()


def misses(box, origin, normal) -> bool:
    """True when the plane through ``origin`` with ``normal`` passes beside the box
    ``(low, high)``: every corner lies on one side."""
    low, high = box
    sides = [
        geom.dot(geom.sub([(high if (m >> i) & 1 else low)[i] for i in range(3)], origin), normal)
        for m in range(8)
    ]
    return min(sides) > 0 or max(sides) < 0


def _tilted(normal) -> list[float]:
    """A look-from direction 30 degrees off the plane normal, toward world +Z (or +Y when
    the normal is vertical): the cut face is seen in front, with depth."""
    up = [0.0, 1.0, 0.0] if abs(normal[2]) > 0.9 else [0.0, 0.0, 1.0]
    side = geom.unit(geom.sub(up, geom.scale(normal, geom.dot(up, normal))))
    angle = math.radians(30)
    return geom.unit(
        geom.add(geom.scale(normal, math.cos(angle)), geom.scale(side, math.sin(angle)))
    )


def _section(tx, folder, name, plane):
    part, view = _view(tx)
    types = tx.nx.Display.DynamicSectionTypes
    origin = [float(v) for v in plane["origin"]]
    normal = geom.unit(plane["normal"], "/section_planes")
    # The clip keeps the side behind the normal: look at the cut face from the front.
    try:
        kdisplay.pivot(tx, view, kdisplay.rotation_from(_tilted(normal)))
    except Exception as error:  # the capture keeps the current camera
        tx.warn("NX_NOTE", f"{name}: the camera could not turn to the cut face ({error})")
    with temporary(tx):
        with native():
            # A new section (DynamicSection.Null): CreateSectionBuilder(view) alone edits the
            # view's active section, which may be the engineer's (NX 2406).
            builder = part.DynamicSections.CreateSectionBuilder(
                tx.nx.Display.DynamicSection.Null, view
            )
        try:
            with native():
                builder.Type = types.Type.OnePlane
                builder.CsysType = types.CoordinateSystem.Absolute
                builder.SetNormal(tx.nx.Vector3d(*normal))
                builder.SetOrigin(tx.nx.Point3d(*origin))
                builder.ClipType = types.Clip.Section
                builder.ShowClip = True
                builder.ShowCap = True
                builder.ShowViewer = False
                builder.ShowGrid = False
                section = builder.Commit()
                view.ActiveDynamicSection = section
                view.DisplaySectioningToggle = True
        finally:
            with contextlib.suppress(Exception):
                builder.Destroy()
        try:
            return _capture(tx, folder, name)
        finally:
            with contextlib.suppress(Exception):
                view.DisplaySectioningToggle = False


def _captures(tx, folder, checks, planes, everything, by_id):
    images = [_capture(tx, folder, "overview.png")]
    flagged = [p for p in checks["pairs"] if p["classification"] in FLAGGED][:MAX_CLOSEUPS]
    for i, pair in enumerate(flagged, 1):
        tx.checkpoint()
        pair_bodies = [by_id[row["id"]] for row in pair["objects"]]
        images.append(_closeup(tx, folder, f"pair-{i}.png", pair_bodies, everything))
    box = measure.bounds(tx, everything) if planes and everything else None
    for i, plane in enumerate(planes, 1):
        tx.checkpoint()
        normal = geom.unit(plane["normal"], f"/section_planes/{i - 1}/normal")
        if box is not None and misses(box, plane["origin"], normal):
            low, high = ([round(v, 6) for v in corner] for corner in box)
            tx.warn("NX_NOTE", f"section_planes/{i - 1} misses the model (bounds {low} to "
                    f"{high}): no section-{i}.png")  # fmt: skip
            continue
        images.append(_section(tx, folder, f"section-{i}.png", plane))
    return images


def _summary_html(checks) -> str:
    """The counts and one table row per reported pair (closeups link the flagged ones)."""
    esc = html.escape
    counts = "".join(
        f"<tr><th>{esc(str(k))}</th><td>{int(v)}</td></tr>" for k, v in checks["counts"].items()
    )
    rows, flagged = [], 0
    for pair in checks["pairs"]:
        names = " / ".join(esc(str(o.get("name") or o.get("id"))) for o in pair["objects"])
        kind = esc(pair["classification"])
        if pair["classification"] in FLAGGED and flagged < MAX_CLOSEUPS:
            flagged += 1
            kind = f'<a href="pair-{flagged}.png">{kind}</a>'
        volume = pair.get("overlap_volume")
        rows.append(
            f"<tr><td>{names}</td><td>{kind}</td><td>{pair['distance']:.6g}</td>"
            f"<td>{'' if volume is None else f'{volume:.6g}'}</td></tr>"
        )
    table = (
        "<table><tr><th>Pair</th><th>Classification</th><th>Distance</th>"
        f"<th>Overlap volume</th></tr>{''.join(rows)}</table>"
        if rows
        else "<p>No pair is in contact, penetrating or below the clearance.</p>"
    )
    note = f"<p>{esc(checks['skipped_reason'])}</p>" if checks.get("skipped_reason") else ""
    return f"<h2>Counts</h2><table>{counts}</table><h2>Pairs</h2>{table}{note}"


def _write_zip(tx, path, folder, report, images):
    (folder / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    figures = "".join(
        f'<figure><img style="max-width:100%" src="{html.escape(p.name, quote=True)}">'
        f"<figcaption>{html.escape(p.name)}</figcaption></figure>"
        for p in images
    )
    page = (
        '<!doctype html><meta charset="utf-8"><title>NX inspection</title>'
        "<style>table{border-collapse:collapse}td,th{border:1px solid #999;padding:2px 6px}"
        "</style><h1>NX inspection report</h1>"
        f"<p>Units: {html.escape(report['units'])}</p>{_summary_html(report['interference'])}"
        f"{figures}"
    )
    (folder / "index.html").write_text(page, encoding="utf-8")
    members = [folder / "report.json", folder / "index.html", *images]
    manifest = {p.name: files.sha256(p) for p in members}
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    members.append(folder / "manifest.json")
    staged = tx.files.stage(path)
    with zipfile.ZipFile(staged, "w", zipfile.ZIP_DEFLATED) as archive:
        for member in members:
            archive.write(member, member.name)
    return [p.name for p in members]


@tool(
    target="assembly",
    switch="display",
    effect="file",
    label="Export inspection report (ZIP)",
    summary="Inspection report {path}",
    keywords=("inspection report", "clearance report", "clash report", "zip report", "review"),
    requires=("work_part",),
    cost="long",
    example={"path": "reports/check.zip", "clearance": 1},
)
def nx_export_inspection_report(
    tx: Tx,
    *,
    path: Annotated[str, PathTo("new", ".zip")],
    objects: Objects | None = None,
    clearance: Clearance = 0,
    max_pairs: MaxPairs = DEFAULT_PAIRS,
    section_planes: Annotated[list[PlaneByNormal], Items(1, 6)] | None = None,
    capture: bool = True,
    include_clear: Annotated[bool, Doc("Check and list clear pairs too")] = False,
) -> ReportData:
    """Write a .zip of interference and clearance results (index.html, report.json, PNG
    captures, SHA-256 manifest). The result repeats its pair table. No objects: every solid,
    sheets skipped. Section captures look at the cut face; a plane beside the model is
    skipped with a note."""
    planes = list(section_planes or [])
    clearance = float(clearance)  # the kernel converted the quantity to part units
    # Argument rules, lookups, refusals and measurements: no file yet (not_started).
    with tx.checks():
        if planes and not capture:
            fail("NX_INVALID_ARGUMENT", "section_planes need capture=true",
                 field="/section_planes")  # fmt: skip
        for i, plane in enumerate(planes):
            geom.unit(plane["normal"], f"/section_planes/{i}/normal")
        if clearance < 0:
            fail("NX_INVALID_ARGUMENT", "clearance must not be negative", field="/clearance")
        found, pairs, sheets, _chosen = _groups(tx, objects)
        checks = analyze(
            tx,
            found,
            pairs,
            clearance=clearance,
            max_pairs=max_pairs,
            include_clear=include_clear,
            include_contact=True,
            sheets=sheets,
        )
    units = tx.units.get("length") or "mm"
    report: dict[str, Any] = {
        "format": "nx-mcp-inspection",
        "version": 2,
        "units": units,
        "summary": health.overview(tx),
        "interference": checks,
    }
    folder = files.temp_path(tx.workspace.root, "report", tx.operation_id).with_suffix("")
    folder.mkdir(parents=True, exist_ok=True)
    images: list[Path] = []
    if capture:
        by_id = {tx.ref(b, kind="body")["id"]: b for b in found}
        everything = kbodies.scope(tx, "assembly")
        tx.display.keep_camera()
        tx.display.keep_highlights()
        tx.display.keep(everything)
        try:
            images = _captures(tx, folder, checks, planes, everything, by_id)
        finally:
            tx.display.restore()
    report["captures"] = [p.name for p in images]
    names = _write_zip(tx, path, folder, report, images)
    published = tx.files.publish()[0]
    meta = files.metadata(published, tx.workspace.root)
    out: ReportData = {
        **meta,  # path, size, sha256
        "files": names,
        "captures": len(images),
        "counts": checks["counts"],
        "pairs": checks["pairs"],
    }
    if checks.get("skipped_reason"):
        out["skipped_reason"] = checks["skipped_reason"]
    return out
