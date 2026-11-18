"""Which bodies a call covers: an owner's bodies, the work part, assembly occurrences.

    bodies.of(tx, obj)                 # body -> [body]; feature -> its bodies (a pattern:
                                       # its copies); component -> occurrence bodies of it
                                       # and its children
    bodies.scope(tx, "auto")           # work-part bodies (+ occurrences when an assembly)
    bodies.occurrences(component)      # [] when it or a parent is suppressed or unloaded
    bodies.solids(found, field)        # NX_WRONG_GEOMETRY for a sheet body
    bodies.measurable(found, scoped=True)  # (kept, skipped): no empty or topology results
    bodies.faulty(tx, found)           # tags UF body consistency faults (self-intersecting)
    bodies.expect_sound(tx, made, known=...)  # after a build: consistency faults fail
    bodies.scale_note(tx, made)        # warning text when the bodies span over 10 m
    bodies.expect_no_clash(tx, made)   # after a build: faces cutting each other fail;
                                       # a note when a body was too big to examine
    bodies.examinable(body)            # False above CLASH_FACES faces (no self-overlap check)

Occurrence bodies come from ``component.FindOccurrence(prototype_body)``, so
suppressed components, unloaded prototypes and reference sets are honoured the way
NX shows the assembly. Nested occurrences are reached depth first. ``tx.checkpoint()``
runs between components (long assembly walks stay cancellable).
"""

from __future__ import annotations

import contextlib
from typing import Any

from nx_mcp.core.errors import fail
from nx_mcp.kit import measure, parts, units

SCOPES = ("auto", "part", "assembly")


def is_component(obj) -> bool:
    return hasattr(obj, "FindOccurrence") and hasattr(obj, "GetChildren")


def is_body(obj) -> bool:
    return hasattr(obj, "IsSolidBody") and hasattr(obj, "GetFaces")


def facet_bodies(part) -> list:
    """``part``'s standalone facet bodies (``NXOpen.Facet.FacetedBody``, e.g. an imported
    STL); a solid's display facets have an ``AssociatedBody`` and are left out."""
    found = []
    for f in getattr(part, "FacetedBodies", ()) or ():
        try:
            owner = f.AssociatedBody
        except Exception:
            owner = None
        if owner is None or not int(getattr(owner, "Tag", 0) or 0):
            found.append(f)
    return found


suppressed = parts.suppressed  # the component or one of its parents is suppressed


def occurrences(component) -> list:
    """Occurrence bodies of one component (not its children)."""
    if suppressed(component):
        return []
    prototype = getattr(component, "Prototype", None)
    out = []
    for body in getattr(prototype, "Bodies", None) or []:
        occurrence = component.FindOccurrence(body)
        if occurrence is not None:
            out.append(occurrence)
    return out


def _descendants(component) -> list:
    out, stack = [], [component]
    while stack:
        node = stack.pop()
        out.append(node)
        stack.extend(reversed(list(node.GetChildren())))
    return out


def _unique(found) -> list:
    seen, out = set(), []
    for obj in found:
        tag = int(obj.Tag)
        if tag not in seen:
            seen.add(tag)
            out.append(obj)
    return out


def feature_bodies(feature) -> list:
    """The bodies a feature made or changed (``GetBodies``); for a pattern (Pattern Feature,
    Pattern Geometry), whose ``GetBodies`` is empty (NX 2406), the copies it made
    (``GetAssociatedBodies``; the seed body belongs to the seed feature)."""
    found = list(feature.GetBodies() or [])
    if not found:
        associated = getattr(feature, "GetAssociatedBodies", None)
        if associated is not None:
            with contextlib.suppress(Exception):
                found = list(associated() or [])
    return _unique(found)


def of(tx, obj, field=None) -> list:
    """Bodies of a body, a feature (:func:`feature_bodies`) or a component occurrence (with
    its children). A feature that has no body (a datum, sketch or curve feature) is
    ``NX_NOT_FOUND`` naming it."""
    if is_component(obj):
        found = []
        for node in _descendants(obj):
            tx.checkpoint()
            found.extend(occurrences(node))
        return _unique(found)
    if is_body(obj):
        return [obj]
    if getattr(obj, "GetBodies", None) is not None:
        found = feature_bodies(obj)
        if not found:
            name = str(getattr(obj, "JournalIdentifier", "") or getattr(obj, "Name", "") or "")
            fail(
                "NX_NOT_FOUND",
                f"The feature {name or 'given'} has no bodies (a datum, sketch or curve "
                "feature, or one that is suppressed)",
                field=field,
                hint="Pass the bodies themselves (b:..., nx_list_objects kind body) or the "
                "feature that made them",
            )
        return found
    fail("NX_WRONG_KIND", "Select a body, a feature or a component", field=field)


def scope(tx, value="auto") -> list:
    """Bodies of the work part; ``assembly`` (or ``auto`` in an assembly) adds every
    loaded, unsuppressed occurrence body."""
    if value not in SCOPES:
        fail("NX_INVALID_ARGUMENT", "scope must be auto, part or assembly", field="/scope")
    part = tx.part
    found = list(part.Bodies)
    components = parts.components(part)
    if value == "assembly" or (value == "auto" and components):
        for component, _path in components:
            tx.checkpoint()
            found.extend(occurrences(component))
    return _unique(found)


def solids(found, field=None, what="solid bodies"):
    """``found`` when every body is solid, else ``NX_WRONG_GEOMETRY``."""
    sheets = [b for b in found if not getattr(b, "IsSolidBody", False)]
    if sheets:
        fail("NX_WRONG_GEOMETRY", f"This check needs {what}; a sheet body was given", field=field)
    return found


TOPOLOGY_FEATURE = "TopologyOptimizationFeature"


def faceless(body) -> bool:
    """True for a body without faces (False when NX cannot tell)."""
    try:
        return len(list(body.GetFaces() or [])) == 0
    except Exception:
        return False


def topology_result(body) -> bool:
    """True for a body a Topology Optimization feature owns: its result, a faceless copy of
    the design space until solved, then the optimized shape (NX 2406). It sits beside the
    design space body, so counting both counts the part twice."""
    try:
        features = list(body.GetFeatures() or [])
    except Exception:
        return False
    return any(type(f).__name__ == TOPOLOGY_FEATURE for f in features)


def measurable(found, scoped: bool) -> tuple[list, list]:
    """``(kept, skipped)``: faceless bodies (NX refuses to measure them: 875004 "Unknown
    feature type") and, for a ``scoped`` set (the part or assembly rather than chosen
    bodies), topology optimization results are skipped."""
    kept: list = []
    skipped: list = []
    for body in found:
        (skipped if faceless(body) or (scoped and topology_result(body)) else kept).append(body)
    return kept, skipped


def require(found, field=None):
    """``found`` when not empty, else ``NX_NOT_FOUND`` (nothing is loaded or visible)."""
    if not found:
        fail(
            "NX_NOT_FOUND",
            "No bodies: check suppression, loaded components and reference sets",
            field=field,
        )
    return found


# A built body spanning more than this (10 m) gets a scale warning: a value in the wrong
# units or a typo (a tube diameter 1e5) builds a valid but absurd body.
SCALE_LIMIT_MM = 10_000.0
SOUND_HINT = (
    "NX built a self-intersecting or invalid body. Check the inputs: section and guide "
    "swapped, a section larger than the path's bend radius, or an extreme size"
)


def _consistency(tx, body) -> tuple[int, list]:
    """``(fault count, [{code, message}])`` from UF ``AskBodyConsistency``; ``(0, [])``
    when UF cannot tell (no UF, or it raises)."""
    check = getattr(getattr(tx.uf, "Modeling", None), "AskBodyConsistency", None)
    if check is None:
        return 0, []
    try:
        count, codes, _tags = check(body.Tag)
    except Exception:
        return 0, []
    faults: list[dict[str, Any]] = []
    for code in list(codes or [])[:5]:
        fault: dict[str, Any] = {"code": int(code)}
        with contextlib.suppress(Exception):
            fault["message"] = str(tx.nx.NXException(int(code)).GetMessage())
        faults.append(fault)
    return int(count or 0), faults


def faulty(tx, found) -> set[int]:
    """Tags of the bodies in ``found`` UF finds inconsistent (before a change: a body that
    was already faulty does not fail the call)."""
    return {int(b.Tag) for b in found if _consistency(tx, b)[0]}


def expect_sound(tx, made, *, known=(), check="body_health") -> None:
    """After a build: ``NX_BUILD_FAILED`` (the kernel rolls back) when a body in ``made``
    has UF consistency faults (self-intersection, bad topology) it did not have before
    (``known``: tags from :func:`faulty`)."""
    skip = {int(t) for t in known}
    for body in made:
        if int(body.Tag) in skip:
            continue
        count, faults = _consistency(tx, body)
        if count:  # no body ref in details: the rollback retires it
            fail(
                "NX_BUILD_FAILED",
                f"NX built an invalid body ({count} consistency fault(s), e.g. "
                "self-intersecting faces); it was rolled back",
                hint=SOUND_HINT,
                details={"check": check, "faults": faults},
            )


def scale_note(tx, made) -> str | None:
    """A warning text when ``made`` spans more than 10 m (a value in the wrong units or a
    typo), else None."""
    if not made:
        return None
    try:
        low, high = measure.bounds(tx, list(made))
        span = max(h - lo for lo, h in zip(low, high, strict=True))
        unit = units.part_units(tx)
    except Exception:
        return None
    limit = SCALE_LIMIT_MM / units.MM_PER[unit]
    if span <= limit:
        return None
    return f"The result spans {span:.6g} {unit} (over 10 m): check the values and units"


# Examine Geometry's self-overlap check is skipped on bodies with more faces than this: it
# runs on NX's main thread, cannot be interrupted and can run for an hour on such a body.
CLASH_FACES = 2_000
CLASH_SKIPPED = (
    "Self-overlap check skipped: the body has {faces:,} faces (over {limit:,}); "
    "nx_check_model with clash: true checks it (slow)"
)
CLASH_HINT = (
    "The body overlaps itself: parts of the path come closer than the section's size (a "
    "tube wider than its helix pitch, loops of the path crossing). Use a smaller section "
    "or move the path apart"
)


def face_count(body) -> int:
    """Faces of ``body`` (0 when NX cannot tell)."""
    try:
        return len(list(body.GetFaces() or []))
    except Exception:
        return 0


def examinable(body, limit: int | None = None) -> bool:
    """True when ``body`` has at most ``limit`` (``CLASH_FACES``) faces: Examine Geometry's body face
    intersection check runs on NX's main thread and cannot be interrupted, and its time
    grows faster than the face count (a 17,627-face solid took about an hour, NX 2406)."""
    return face_count(body) <= (CLASH_FACES if limit is None else limit)


def face_clashes(tx, body) -> int:
    """Faces of ``body`` that cut its other faces (NX Examine Geometry, body face
    intersections): a self-overlapping solid, e.g. a tube wider than its helix pitch,
    which UF consistency passes (NX 2406, measured). 0 when NX cannot tell. It examines
    any size: callers check :func:`examinable` first."""
    return len(clashing_faces(tx, body))


def clashing_faces(tx, body, part=None) -> list:
    """The faces :func:`face_clashes` counts (NX's failed objects of the body face
    intersection check), examined in ``part`` (default the work part); ``[]`` when NX
    cannot tell."""
    manager = getattr(part if part is not None else tx.part, "AnalysisManager", None)
    create = getattr(manager, "CreateExamineGeometryObject", None)
    if create is None:
        return []
    examine = None
    try:
        check = tx.nx.GeometricAnalysis.ExamineGeometry.Check.BodyFaceIntersections
        examine = create()
        examine.ClearAllChecks()
        examine.SetCheck(check)
        examine.ObjectsToExamine.Add([body])
        examine.Examine()
        return list(examine.GetFailedObjects(check) or [])
    except Exception:  # NX cannot examine this body: no verdict
        return []
    finally:
        if examine is not None:
            with contextlib.suppress(Exception):
                examine.Destroy()


VALIDATE_BODIES = 100  # solid bodies of a part checked after an undo (more: not checked)


def invalid_bodies(tx, part) -> list:
    """Solid bodies of ``part`` NX's body validation (UF_MODL_validate_body) calls
    invalid; ``[]`` above ``VALIDATE_BODIES`` solids or when NX cannot tell."""
    solids = [b for b in getattr(part, "Bodies", []) or [] if getattr(b, "IsSolidBody", False)]
    if len(solids) > VALIDATE_BODIES:
        return []
    out = []
    for body in solids:
        tx.checkpoint()
        try:
            state = tx.uf.Modeling.ValidateBody(1, [body.Tag])
        except Exception:  # NX cannot validate it: no verdict
            continue
        state = state[0] if isinstance(state, (list, tuple)) else state
        if int(state) == 2:  # 1 valid, 2 invalid
            out.append(body)
    return out


def recompute_invalid(tx, part) -> tuple[list, list]:
    """``(repaired, still invalid)`` bodies of ``part``: an invalid solid's last feature is
    recomputed (logged for update, one model update under its own invisible mark).

    NX 2606, measured: undoing a second Scale Body of the same body leaves it invalid
    in memory (validation 2, BodyFaceIntersections on the faces the scale moved) although
    its faces, edges, volume and box are right; recomputing the feature, or a save and
    reopen, makes it valid. Other features undone the same way stayed valid."""
    bad = invalid_bodies(tx, part)
    if not bad:
        return [], []
    manager = tx.session.UpdateManager
    for body in bad:
        with contextlib.suppress(Exception):
            features = list(body.GetFeatures() or [])
            if features:
                manager.LogForUpdate(features[-1])
    mark = tx.services.set_mark("NX MCP: recompute invalid bodies", visible=False)
    try:
        with contextlib.suppress(Exception):
            manager.DoUpdate(mark)
    finally:
        with contextlib.suppress(Exception):
            tx.services.delete_mark(mark)
    still = {int(b.Tag) for b in invalid_bodies(tx, part)}
    return [b for b in bad if int(b.Tag) not in still], [b for b in bad if int(b.Tag) in still]


def clashing(tx, found) -> set[int]:
    """Tags of the bodies in ``found`` whose faces already cut each other (before a
    change: such a body does not fail :func:`expect_no_clash`); bodies over
    ``CLASH_FACES`` faces are not examined."""
    return {int(b.Tag) for b in found if examinable(b) and face_clashes(tx, b)}


def expect_no_clash(tx, made, *, known=(), check="body_health", hint=CLASH_HINT) -> str | None:
    """After a build: ``NX_BUILD_FAILED`` (the kernel rolls back) when a body in ``made``
    overlaps itself (:func:`face_clashes`) and did not before (``known``: tags from
    :func:`clashing`). A body over ``CLASH_FACES`` faces is not examined: the returned
    note says so (the caller warns with it, like :func:`scale_note`), else None."""
    skip = {int(t) for t in known}
    note = None
    for body in made:
        if int(body.Tag) in skip:
            continue
        faces = face_count(body)
        if faces > CLASH_FACES:
            note = CLASH_SKIPPED.format(faces=faces, limit=CLASH_FACES)
            continue
        count = face_clashes(tx, body)
        if count:
            fail(
                "NX_BUILD_FAILED",
                f"NX built a self-overlapping body ({count} faces cut other faces of it); "
                "it was rolled back",
                hint=hint,
                details={"check": check, "face_intersections": count},
            )
    return note


def open_loops(body) -> int | None:
    """How many open boundary loops a sheet body has (its edges used by one face, chained
    through shared vertices): a plane sheet or a cup has 1, an open tube 2. None when NX
    does not list the edges' faces or vertices (the caller skips its check)."""
    try:
        free = [e for e in body.GetEdges() if len(list(e.GetFaces())) == 1]
        ends = [[tuple(round(float(v), 6) for v in (p.X, p.Y, p.Z)) for p in e.GetVertices()]
                for e in free]  # fmt: skip
    except Exception:  # an object without edge faces or vertices
        return None
    parent: dict = {}

    def root(key):
        while parent.setdefault(key, key) != key:
            key = parent[key]
        return key

    loops = 0
    for points in ends:
        if not points:
            loops += 1  # a closed edge (a circle) is a loop of its own
            continue
        for p in points[1:]:
            parent[root(p)] = root(points[0])
    return loops + len({root(p) for points in ends for p in points})


def _of_flat_pattern(feature) -> bool:
    """A Flat Pattern feature or one of its own sub-features: NX 2406 builds the flat
    bodies with EXTRACT_BODY and SB_FLAT_SOLID features named ``FLAT_PATTERN(n:...)``."""
    if str(getattr(feature, "FeatureType", "")) == "FLAT_PATTERN":
        return True
    return str(getattr(feature, "JournalIdentifier", "")).startswith("FLAT_PATTERN(")


def is_flat_pattern(body) -> bool:
    """A body only Flat Pattern features made (NX lists it as sheet metal too)."""
    try:
        features = list(body.GetFeatures())
    except Exception:  # no feature query for this body: treat it as a part body
        return False
    return bool(features) and all(_of_flat_pattern(f) for f in features)
