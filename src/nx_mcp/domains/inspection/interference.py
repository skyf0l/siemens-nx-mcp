"""Interference and clearance between bodies, and the inspection report ZIP
(tool-surface 3.9).

Pairs are distinct body pairs (component occurrences included, nested ones too). A
bounding-box broad phase skips pairs whose boxes are farther apart than the clearance
without native work, so ``max_pairs`` limits only the native checks; the result reports
how many pairs it skipped that way (``skipped_pairs``, ``counts.skipped`` and
``skipped_reason``). ``counts`` classifies the natively checked pairs only: a skipped
pair is never counted as ``clear``. Pairs inside one selected object are out of scope,
not skipped: ``excluded_internal_pairs`` counts them (``include_internal`` checks them).
A pair at zero distance runs NX's
solid interference, whose temporary interference bodies give the overlap volume and
are always rolled back: one ``tx.scratch`` for up to ``SCRATCH_PAIRS`` touching pairs,
opened at the first one (``_Scratch``), never one per pair. A pair of the same two
prototype bodies at the same relative pose as one already checked copies its result
(``_Same``, ``reused_pairs``): about half the pairs of an assembly with mirrored or
repeated sub-assemblies. ``seconds`` says where the time went. NX 2406 findings kept here:

- If that rollback fails the call fails as ``NX_ROLLBACK_FAILED`` (the model may
  hold leftover bodies) and the check's own error stays in ``details.original_error``.
- NX keeps about 180 undo marks and drops the oldest first, and a solid interference
  between component occurrences adds one (NX 2606, measured; between bodies of one part it
  adds none): a scratch kept open over every touching pair of a 454-component assembly lost
  its own mark after 187 pairs and failed its rollback with "Undo mark is missing". A
  scratch therefore rolls back and reopens every ``SCRATCH_PAIRS`` pairs (852 touching
  pairs of that assembly: 22 scratches, 1.7 s in all).
- NX's solid interference sometimes answers a touching pair with none of its three
  classes (seen twice in a large assembly, every other pair fine): the pair is
  ``unclassified``, always listed, with a warning; the other pairs still count.
- ``NX_TOO_MANY_OBJECTS`` is raised before any native
  pair check; ``details`` gives the pair counts.
"""

from __future__ import annotations

import contextlib
import html
import itertools
import json
import math
import time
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
from nx_mcp.kit import files, geom, kinematics, measure, parts, result, select
from nx_mcp.kit import pose as kpose

DEFAULT_PAIRS = 100
MAX_PAIRS = 10000
CONTACT = 1e-7  # part units: at or below this minimum distance a pair touches
# Part units cubed: NX reports coincident faces as an interference whose bodies have no
# volume (or none at all); at or below this overlap volume the pair touches (contact).
CONTACT_VOLUME = 1e-6
MAX_CLOSEUPS = 8
# Touching pairs per scratch: far below NX's ~180 undo marks at one mark per check
# (occurrences), while the scratch's own cost (mark, two snapshots, rollback) stays rare.
SCRATCH_PAIRS = 40
FLAGGED = ("penetration", "contact", "below_clearance", "unclassified")
UNCLASSIFIED = (
    "NX could not classify {n} touching pair(s) (penetration or contact): listed as "
    "unclassified; look at them with a section view or move a component and check again"
)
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
    # pairs per classification, natively checked ones only; skipped: not checked;
    # unclassified only when NX classified a touching pair as none of its classes
    counts: dict[str, int]
    bodies: int
    pair_count: int
    checked_pairs: int
    # of checked_pairs: copied from the same two prototype bodies at the same relative
    # pose (the mirrored side, repeated fasteners), no native check of their own
    reused_pairs: int
    skipped_pairs: int
    clearance: float
    skipped_sheet_bodies: list[result.Row]
    # Where the call's time went, seconds: boxes (broad phase), distance (minimum
    # distances), overlap (solid interference of touching pairs), scratch (the undo
    # marks, snapshots and rollbacks around the overlaps)
    seconds: dict[str, float]


class InterferenceData(_InterferenceData, total=False):
    # Within selected objects, out of scope (not part of pair_count or skipped_pairs).
    excluded_internal_pairs: int
    skipped_reason: str  # why skipped pairs were not checked (with skipped_pairs > 0)
    # Bodies touching none of the other checked bodies (no contact or penetration): a
    # floating part when the whole assembly is checked. First MAX_ISOLATED; count: all.
    isolated: list[result.Row]
    isolated_count: int


def _envelope_gap(a, b, limit=math.inf):
    """Box distance. Stop once any axis proves the gap exceeds the limit."""
    squared = 0.0
    for i in range(3):
        gap = max(a[i] - b[i + 3], b[i] - a[i + 3], 0.0)
        if gap > limit:
            return gap
        squared += gap * gap
    return math.sqrt(squared)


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
    volume (faces lying on each other) is contact, not penetration. The caller holds the
    scratch that removes the interference bodies (``_Scratch``)."""
    part = tx.part
    outcome = tx.nx.GeometricAnalysis.SimpleInterference.Result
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
        return "unclassified", 0.0, None
    finally:
        with contextlib.suppress(Exception):
            check.Reset()
        with contextlib.suppress(Exception):
            check.Destroy()


class _Scratch:
    """The scratch of the touching pairs, opened at the first one and rolled back after
    every ``SCRATCH_PAIRS`` of them (``done``) and at the end: its undo mark, the two
    object-count snapshots of the work part and the rollback cost as much as a whole
    native check in a large assembly (a 780-body one: 780 of them per call), so a call
    pays them rarely, while one scratch never outlives NX's undo-mark cap. ``seconds``
    keeps what opening and closing took. ``exit`` is the ``ExitStack`` callback that
    closes the open one with the call's error."""

    def __init__(self, tx) -> None:
        self.tx = tx
        self.context: contextlib.AbstractContextManager | None = None
        self.pairs = 0
        self.seconds = 0.0

    def enter(self) -> None:
        if self.context is None:
            at = time.perf_counter()
            context = temporary(self.tx)
            context.__enter__()
            self.context = context
            self.seconds += time.perf_counter() - at

    def done(self) -> None:
        """One touching pair checked: roll back after ``SCRATCH_PAIRS`` of them."""
        self.pairs += 1
        if self.pairs >= SCRATCH_PAIRS:
            self.exit(None, None, None)

    def exit(self, kind, error, trace) -> bool:
        context, self.context, self.pairs = self.context, None, 0
        if context is None:
            return False
        at = time.perf_counter()
        try:
            return bool(context.__exit__(kind, error, trace))
        finally:
            self.seconds += time.perf_counter() - at


class _Rows:
    """Body rows with ``path``: the owning component's path as nx_list_components gives it
    (``SUB_L/FRAME/...``), for a body of a component. The anchor names NX's instances
    (``ASSY,SUB 2``), whose numbers do not follow the component names."""

    def __init__(self, tx) -> None:
        self.tx = tx
        self.paths: dict[int, str] | None = None

    def __call__(self, body) -> result.Row:
        row = self.tx.ref(body, kind="body")
        owner = (
            getattr(body, "OwningComponent", None) if getattr(body, "IsOccurrence", False) else None
        )
        if owner is not None:
            if self.paths is None:
                self.paths = {}
                with contextlib.suppress(Exception):
                    self.paths = {
                        int(c.Tag): "/".join(names) for c, names in parts.components(self.tx.part)
                    }
            path = self.paths.get(int(owner.Tag))
            if path:
                row["path"] = path
        return row


def _apply(pose, point):
    t, r = pose
    return [sum(r[i][j] * point[j] for j in range(3)) + t[i] for i in range(3)]


class _Same:
    """Pairs of the same two prototype bodies at the same relative pose: the first is
    checked natively, the others copy its classification, distance and closest points
    (carried by the pose). Occurrences of one prototype body are the same rigid solid
    (assembly cuts and deformations make assembly bodies of their own, never occurrence
    copies); positions are read live, so moved components (another arrangement, a path
    position) are new relations. Penetration and unclassified pairs are always checked
    natively (their overlap volume and box are kept per pair).

    NX 2606 on a ~730-body assembly: 2421 pairs to check, 1182 distinct relations (a mirrored
    side, repeated fasteners)."""

    DIGITS = 9  # relative pose rounding: noise is ~1e-12; a miss only costs a native check

    def __init__(self) -> None:
        self.frames: dict[int, tuple[int, Any]] = {}
        self.seen: dict[tuple, tuple] = {}
        self.reused = 0

    def frame(self, body):
        """``(prototype body tag, pose)`` of a body: its occurrence's pose in the assembly,
        identity for a body of the work part (its own tag)."""
        tag = int(body.Tag)
        if tag not in self.frames:
            frame = (tag, ([0.0, 0.0, 0.0], kpose.identity()))
            if getattr(body, "IsOccurrence", False):
                with contextlib.suppress(Exception):
                    owner = body.OwningComponent
                    frame = (int(body.Prototype.Tag), kinematics.pose(owner))
            self.frames[tag] = frame
        return self.frames[tag]

    def key(self, a, b):
        """``(key, first pose, swapped)``: the relation from the lower prototype's side."""
        (pa, fa), (pb, fb) = self.frame(a), self.frame(b)

        def relation(first, second):
            t, r = kpose.compose(kpose.inverse(first), second)
            return tuple(round(v + 0.0, self.DIGITS) for v in [*t, *(x for row in r for x in row)])

        ab, ba = (pa, pb, relation(fa, fb)), (pb, pa, relation(fb, fa))
        return (ab, fa, False) if ab <= ba else (ba, fb, True)

    def get(self, a, b):
        """``(kind, distance, p1, p2)`` copied from an identical pair, or None."""
        key, first, swapped = self.key(a, b)
        hit = self.seen.get(key)
        if hit is None:
            return None
        kind, distance, local1, local2 = hit
        q1, q2 = _apply(first, local1), _apply(first, local2)
        self.reused += 1
        return (kind, distance, q2, q1) if swapped else (kind, distance, q1, q2)

    def put(self, a, b, kind, distance, p1, p2) -> None:
        if kind in ("penetration", "unclassified"):
            return
        key, first, swapped = self.key(a, b)
        back = kpose.inverse(first)
        local1, local2 = _apply(back, p1), _apply(back, p2)
        self.seen.setdefault(key, (kind, distance, *((local2, local1) if swapped
                                                      else (local1, local2))))  # fmt: skip


REUSE = True  # development switch: False checks every pair natively (comparison runs)


def analyze(
    tx, found, pairs, *, clearance, max_pairs, include_clear, include_contact, sheets=(),
    check_all=CHECK_ALL, isolated_among=None, excluded_internal_pairs=None,
):  # fmt: skip
    """Classify body pairs: penetration, contact, below_clearance or clear.
    ``isolated_among``: body tags isolated is reported for (default: every paired body)."""
    at = time.perf_counter()
    with native():
        boxes = {
            int(b.Tag): [float(v) for v in tx.uf.ModlGeneral.AskBoundingBox(b.Tag)] for b in found
        }
    # Stream the broad phase. A 3,000-body assembly has 4.5 million potential
    # pairs even if only a few hundred need a native check.
    checked = []
    pair_count = native_count = 0
    limit = clearance + CONTACT
    for a, b in pairs:
        pair_count += 1
        if pair_count % 65536 == 0:
            tx.checkpoint()
        if include_clear or _envelope_gap(boxes[int(a.Tag)], boxes[int(b.Tag)], limit) <= limit:
            native_count += 1
            if native_count <= max_pairs:
                checked.append((a, b))
    if excluded_internal_pairs is not None:
        selected = len(found) if isolated_among is None else len(isolated_among)
        expected = math.comb(selected, 2) + selected * (len(found) - selected)
        if pair_count + excluded_internal_pairs != expected:
            fail(
                "NX_INCOMPLETE_RESULT",
                "The body pairs do not cover the requested interference scope",
                details={
                    "pairs": pair_count,
                    "excluded_internal_pairs": excluded_internal_pairs,
                    "expected_with_internal": expected,
                },
            )
    skipped = pair_count - native_count
    box_seconds = time.perf_counter() - at
    if native_count > max_pairs:
        fail(
            "NX_TOO_MANY_OBJECTS",
            f"{native_count} of {pair_count} body pairs need a native check, more than "
            f"max_pairs={max_pairs}; no pair was checked",
            field="/max_pairs",
            hint=f"Select smaller groups or raise max_pairs (at most {MAX_PAIRS})",
            details={"pairs": pair_count, "native_pairs": native_count, "max_pairs": max_pairs},
        )
    # Skipped pairs are not counted as clear: only a native check classifies a pair.
    # unclassified joins counts only when a pair is (rare: see the module notes)
    counts = {"penetration": 0, "contact": 0, "below_clearance": 0, "clear": 0, "skipped": skipped}
    reports = []
    touching: set[int] = set()
    spent = {"distance": 0.0, "overlap": 0.0}
    row = _Rows(tx)
    scratch = _Scratch(tx)
    same = _Same()
    with contextlib.ExitStack() as stack:
        stack.push(scratch.exit)
        for index, (a, b) in enumerate(checked):
            tx.checkpoint(index, len(checked))
            copied = same.get(a, b) if REUSE else None
            volume, box = 0.0, None
            if copied is not None:
                kind, distance, p1, p2 = copied
            else:
                at = time.perf_counter()
                with native():
                    distance, p1, p2, _accuracy = tx.session.Measurement.GetMinimumDistance(a, b)
                spent["distance"] += time.perf_counter() - at
                distance = result.measured(distance)
                p1, p2 = geom.xyz(p1), geom.xyz(p2)
                kind = "clear"
                if distance <= CONTACT:
                    scratch.enter()
                    at = time.perf_counter()
                    kind, volume, box = _overlap(tx, a, b)
                    spent["overlap"] += time.perf_counter() - at
                    scratch.done()
                if REUSE:
                    same.put(a, b, kind, distance, p1, p2)
            if kind == "clear" and distance < clearance:
                kind = "below_clearance"
            counts[kind] = counts.get(kind, 0) + 1
            if kind in ("penetration", "contact"):
                touching.update((int(a.Tag), int(b.Tag)))
            if kind == "clear" and not include_clear or kind == "contact" and not include_contact:
                continue
            pair = {
                "classification": kind,
                "objects": [row(x) for x in (a, b)],
                "distance": distance,
                "points": [list(p1), list(p2)],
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
        "pair_count": pair_count,
        "checked_pairs": len(checked),
        "reused_pairs": same.reused,
        "skipped_pairs": skipped,
        "clearance": clearance,
        "skipped_sheet_bodies": list(sheets),
        "seconds": {
            "boxes": round(box_seconds, 3),
            "distance": round(spent["distance"], 3),
            "overlap": round(spent["overlap"], 3),
            "scratch": round(scratch.seconds, 3),
        },
    }
    if excluded_internal_pairs is not None:
        out["excluded_internal_pairs"] = excluded_internal_pairs
    if skipped:
        out["skipped_reason"] = SKIPPED_REASON.format(clearance=clearance, how=check_all)
    if counts.get("unclassified"):
        tx.warn("NX_UNVERIFIED", UNCLASSIFIED.format(n=counts["unclassified"]))
    # _groups only returns nonempty comparisons. Every selected body
    # participates, while unchanged bodies never count as isolated.
    alone = [
        b
        for b in found
        if (isolated_among is None or int(b.Tag) in isolated_among) and int(b.Tag) not in touching
    ]
    if alone:
        out["isolated"] = [row(b) for b in alone[:MAX_ISOLATED]]
        out["isolated_count"] = len(alone)
    return out


def _is_sheet(body) -> bool:
    return not getattr(body, "IsSolidBody", False)


def _selected_pairs(found, groups):
    """``(pairs, excluded)``: the distinct pairs across groups (lazy: a large assembly has
    millions) and how many pairs inside a group are left out. No groups: every pair."""
    if not groups:
        return itertools.combinations(found, 2), 0
    cross = itertools.chain.from_iterable(
        itertools.product(a, b) for a, b in itertools.combinations(groups, 2)
    )
    if sum(map(len, groups)) == len(found):
        return cross, sum(math.comb(len(g), 2) for g in groups)
    # Overlapping selections (e.g. a subassembly and its child) can name
    # the same pair more than once. Keep its first orientation and order.
    unique = {}
    for a, b in cross:
        i, j = int(a.Tag), int(b.Tag)
        if i != j:
            unique.setdefault((min(i, j), max(i, j)), (a, b))
    return unique.values(), math.comb(len(found), 2) - len(unique)


def _groups(tx, objects, rest=False, include_internal=False):
    """``(bodies, pairs, sheets, chosen, excluded)``: a body group per reference, or every
    solid body of the work part and its loaded components (sheet bodies skipped and returned as
    rows). Pairs inside a group are left out and counted in ``excluded`` unless
    ``include_internal`` or the group is the only one without ``rest``.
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
        everything = kbodies.require(kbodies.scope(tx, "assembly", complete=True))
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
        groups = []
    else:
        groups = []
        for i, ref in enumerate(objects):
            obj = select.resolve(tx, ref, *common.TARGET_KINDS, field=f"/objects/{i}", tree=True)
            group = kbodies.require(
                kbodies.of(tx, obj, field=f"/objects/{i}", complete=True), field=f"/objects/{i}"
            )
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
        if include_internal or (len(groups) == 1 and not rest):
            groups = []
    pairs, excluded = _selected_pairs(found, groups)
    if rest:
        chosen = {int(b.Tag) for b in found}
        everything = kbodies.scope(tx, "assembly", complete=True)
        others = [b for b in everything if not _is_sheet(b) and int(b.Tag) not in chosen]
        sheets = [tx.ref(b, kind="body") for b in everything if _is_sheet(b)]
        pairs = itertools.chain(pairs, itertools.product(found, others))
        found = found + others
    if len(found) < 2:
        fail(
            "NX_INVALID_ARGUMENT",
            "The objects resolve to one solid body only; interference needs two",
            field="/objects",
        )
    if excluded and excluded == math.comb(len(found), 2):
        fail(
            "NX_INVALID_ARGUMENT",
            "All solids are inside the selected object, leaving no other solids to check",
            field="/against_rest",
            hint="Set include_internal=true to check the solids inside the selected object",
            details={"excluded_internal_pairs": excluded},
        )
    return found, pairs, sheets, chosen, excluded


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
    against_rest: Annotated[
        bool, Doc("Also compare selected objects to every other solid")
    ] = False,
    include_internal: Annotated[bool, Doc("Also check pairs within each selected object")] = False,
) -> InterferenceData:
    """Check interference and clearance between solid bodies. No objects: all solids (fully
    loaded, sheets skipped). One object alone: inside it. Several or against_rest: between
    objects, excluded_internal_pairs counts omitted internal pairs. isolated: touches none
    checked. contact: touching, penetration: positive overlap volume. Pair points are closest
    points."""
    common.note_exploded(tx)
    clearance = float(clearance)  # the kernel converted the quantity to part units
    if clearance < 0:
        fail("NX_INVALID_ARGUMENT", "clearance must not be negative", field="/clearance")
    found, pairs, sheets, chosen, excluded = _groups(tx, objects, against_rest, include_internal)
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
        excluded_internal_pairs=excluded,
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
    excluded_internal_pairs: int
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
        else "<p>No checked pair is in contact, penetrating or below the clearance.</p>"
    )
    note = f"<p>{esc(checks['skipped_reason'])}</p>" if checks.get("skipped_reason") else ""
    if checks.get("excluded_internal_pairs"):
        note += (
            f"<p>Pairs inside selected objects left out: {checks['excluded_internal_pairs']}.</p>"
        )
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
    include_internal: Annotated[bool, Doc("Also check pairs within each selected object")] = False,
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
        found, pairs, sheets, _chosen, excluded = _groups(
            tx, objects, include_internal=include_internal
        )
        checks = analyze(
            tx,
            found,
            pairs,
            clearance=clearance,
            max_pairs=max_pairs,
            include_clear=include_clear,
            include_contact=True,
            sheets=sheets,
            excluded_internal_pairs=excluded,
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
        "excluded_internal_pairs": checks["excluded_internal_pairs"],
    }
    if checks.get("skipped_reason"):
        out["skipped_reason"] = checks["skipped_reason"]
    return out
