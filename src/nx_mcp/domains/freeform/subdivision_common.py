"""NX Realize Shape (subdivision) sessions: open, edit the cage, close, read back.

Measured on NX 2406:

- The cage builders work only inside the Realize Shape task
  (``session.SubdivisionTaskEnvironment``): ``Enter`` starts a new body, ``SetFeatureToEdit``
  then ``Enter`` opens an existing one, ``Exit`` keeps the cage, and ``SetCancelled`` before
  ``Exit`` discards everything since ``Enter``. A new body is built on ``Exit``; an edited
  one keeps its old shape until the model update that follows. :func:`task` always leaves
  the task, and refuses to start while the engineer is in one.
- Entering needs ``nx_subdivision``. NX's other modeling task (topology optimization) opens a
  blocking dialog when its license is missing, so the license is asked for first here too.
- ``SubdivisionMeshExchange`` (new in NX 2406) reads a feature's cage as plain data, and
  makes a body from such data, both outside the task. Vertex ids are the positions in its
  list: NX may number a changed cage anew.
- Inside the task the cage is a ``SubdivisionMeshBody``, whose vertices, edges and faces are
  NX objects. The feature does not list it (``GetEntities`` is empty): it is found among the
  objects of the layer, by its vertices. :class:`Live` finds the object of an id by its
  coordinates (vertices at one place: by the faces round them).
- NXOpen for Python imports ``NXOpen.Features.Subdivision`` on demand (:func:`ns`).

Read back: the limit surface stays inside its cage's box (true of every subdivision surface
with creases and weights up to 100), and each tool compares the new cage with its own count.
"""

from __future__ import annotations

import contextlib
import importlib
from typing import Annotated, Any, TypedDict

from nx_mcp.core.errors import fail, native
from nx_mcp.core.types import Doc, Items, Range, RefTo
from nx_mcp.domains.freeform import common
from nx_mcp.domains.freeform.subdivision_cage import Cage, Finder, edge_key
from nx_mcp.kit import bodies as kbodies
from nx_mcp.kit import (
    builders,
    geom,
    licenses,
    measure,
    model,
    readback,
    result,
    select,
    units,
)

LICENSE = "nx_subdivision"
OBJECTS_LICENSE = "studio_free_form"  # the cage's vertex, edge and face objects
HINT = "Ask the engineer for the Realize Shape license (feature nx_subdivision)"
MAX_LISTED = 200  # new vertex and face ids in an answer
MAX_PICKED = 2000

ShapeRef = Annotated[str, RefTo("feature", doc="Subdivision body feature")]
VertexId = Annotated[int, Range(ge=0)]
VertexPair = Annotated[tuple[VertexId, VertexId], Doc("The edge's two vertex ids")]
Vertices = Annotated[list[VertexId], Items(1, MAX_PICKED)]
Faces = Annotated[list[VertexId], Items(1, MAX_PICKED)]
Edges = Annotated[list[VertexPair], Items(1, MAX_PICKED)]


class CageInfo(TypedDict):
    vertices: int
    edges: int
    faces: int
    open_edges: int  # 0: the cage is closed
    bounds: common.Bounds


class ShapeData(TypedDict):
    feature: result.Row
    bodies: list[result.Row]
    bounds: common.Bounds  # of the smooth body
    sheet: bool
    volume: float | None  # of a solid
    cage: CageInfo
    new_vertices: list[int]  # ids in the cage as it is now, at most 200
    new_faces: list[int]


def ns(tx):
    """``NXOpen.Features.Subdivision`` (NX imports the submodule only on demand)."""
    module = getattr(tx.nx.Features, "Subdivision", None)
    if module is None:
        with native():
            module = importlib.import_module(tx.nx.__name__ + ".Features.Subdivision")
    return module


def kind(tx, owner: str, name: str):
    """The enum or struct ``name`` nested in ``NXOpen.Features.Subdivision.<owner>``. NX's
    Python has nested types of such submodules under the class or as ``<owner><name>``, by
    module (the sheet-metal tools met both), so either is taken."""
    module = ns(tx)
    nested = getattr(getattr(module, owner, None), name, None)
    found = getattr(module, owner + name, None) if nested is None else nested
    if found is None:
        fail("NX_VERSION_UNSUPPORTED", f"This NX has no {owner}.{name}")
    return found


def collection(tx):
    return tx.part.SubdivisionBodies


def gap(tx, *points) -> float:
    """How close two readings of one cage point are, in part units."""
    return max(units.part_tolerance(tx), geom.tol(*points) if points else 0.0)


def shapes(tx) -> list:
    """The work part's subdivision body features (NXOpen for Python iterates a collection;
    its ``ToArray`` is .NET only). NX 2406 iterates every feature of the part here."""
    with native():
        return [f for f in collection(tx) if type(f).__name__ == "SubdivisionBody"]


def shape(tx, ref, field="/feature"):
    feature = select.one(tx, ref, "feature", field=field)
    if int(feature.Tag) not in {int(f.Tag) for f in shapes(tx)}:
        fail("NX_WRONG_GEOMETRY", "This feature is not a subdivision (Realize Shape) body",
             field=field, hint="nx_create_subdivision_primitive starts one")  # fmt: skip
    return feature


# ---- the cage as data ----------------------------------------------------------------
def exchange(tx):
    """NX's cage reader and writer (NX 2406 or later)."""
    return builders.first(collection(tx), "SubdivisionMeshExchange")


def release(data):
    with contextlib.suppress(Exception):
        data.Dispose()


def read(tx, feature) -> Cage:
    """The feature's cage; vertex and face ids are the positions in NX's own lists."""
    with licenses.attempt(tx, (LICENSE,)), native():
        options = kind(tx, "SubdivisionMeshExchange", "ExportOptions")()
        options.Unit = kind(tx, "SubdivisionMeshExchange", "Unit").Default  # the work part's unit
        data = exchange(tx).ExportMesh(feature, options)
        try:
            points = [geom.xyz(p) for p in data.GetVertexPositions()]
            faces = [[int(v) for v in f.GetVertices()] for f in data.GetFaces()]
            sharp = {edge_key(int(e.Vertex1Id), int(e.Vertex2Id)) for e in data.GetSharpEdges()}
            weights = {
                edge_key(int(e.Vertex1Id), int(e.Vertex2Id)): int(e.Weight)
                for e in data.GetWeightedEdges()
            }
        finally:
            release(data)
    if not faces:
        fail("NX_INCOMPLETE_RESULT", "NX gives no cage faces for this feature")
    return Cage(points, faces, sharp, {e: w for e, w in weights.items() if w})


# ---- the task ------------------------------------------------------------------------
def _active(environment):
    try:
        return environment.ActiveSubdivisionBodyFeature
    except Exception:  # no task is open
        return None


def _leave(environment) -> None:
    """Close the task without its changes, if it is open: ``SetCancelled`` and ``Exit``
    outside the task took NX 2406 down."""
    if _active(environment) is None:
        return
    with contextlib.suppress(Exception):
        environment.SetCancelled()
    with contextlib.suppress(Exception):
        environment.Exit()


def outside_task(tx) -> None:
    if _active(tx.session.SubdivisionTaskEnvironment) is not None:
        fail("NX_WRONG_APPLICATION", "NX is already in a Realize Shape session",
             hint="Ask the engineer to finish the Realize Shape task in NX")  # fmt: skip


@contextlib.contextmanager
def task(tx, feature=None):
    """Inside NX's Realize Shape task: ``feature`` is edited, or a new body begins. A failure
    inside, or in NX's update on leaving, cancels the task; the kernel then rolls back."""
    environment = tx.session.SubdivisionTaskEnvironment
    outside_task(tx)
    licenses.require(tx, (LICENSE,), "Realize Shape is not licensed on this NX seat", hint=HINT)
    with licenses.attempt(tx, (LICENSE, OBJECTS_LICENSE), every=True):
        entered = False
        try:
            with native(default="NX_BUILD_FAILED"):
                if feature is not None:
                    environment.SetFeatureToEdit(feature)
                environment.Enter()
                entered = True
                tx.built = True  # a refusal from here on is rolled back
            yield
            with native(default="NX_BUILD_FAILED"):
                environment.Exit()
            if feature is not None:
                model.update(tx)
        except BaseException:
            if entered:
                _leave(environment)
            raise


def created(tx, known: set[int]):
    """The one subdivision body feature made since ``known`` (tags) was taken."""
    made = [f for f in shapes(tx) if int(f.Tag) not in known]
    readback.expect(len(made) == 1, "feature", f"NX made {len(made)} subdivision bodies, not one",
                    made=len(made))  # fmt: skip
    return made[0]


def tags(tx) -> set[int]:
    return {int(f.Tag) for f in shapes(tx)}


# ---- cage objects in the open task ---------------------------------------------------
def _mesh_body(tx, feature, cage: Cage, limit):
    """The open task's ``SubdivisionMeshBody`` whose vertices are those of ``cage``."""
    layers = {int(b.Layer) for b in common.feature_bodies(feature)}
    layers.add(int(tx.part.Layers.WorkLayer))
    wanted = [cage.points[i] for i in cage.used]
    found = []
    for layer in sorted(layers):
        for obj in tx.part.Layers.GetAllObjectsOnLayer(layer):
            if not (hasattr(obj, "GetVertices") and hasattr(obj, "GetEdges")):
                continue
            if hasattr(obj, "GetBody"):  # a face of a cage
                continue
            at = [geom.xyz(v.Coordinates) for v in obj.GetVertices()]
            if len(at) == len(wanted) and not Finder(at, limit).missing(wanted):
                found.append(obj)
    if len(found) == 1:
        return found[0]
    fail("NX_BUILD_FAILED", "NX does not give the cage's objects in the Realize Shape session",
         hint="Tell the engineer: edit this shape in Realize Shape",
         details={"cages": len(found)})  # fmt: skip


def _ends(edge):
    found = edge.GetVertices()  # two out arguments: a tuple, after a None on some builds
    return [v for v in found if v is not None]


class Live:
    """The NX objects of ``cage`` in the open task, by id."""

    def __init__(self, tx, feature, cage: Cage):
        self.tx, self.cage = tx, cage
        self.limit = gap(tx, *cage.box())
        with native(default="NX_BUILD_FAILED"):
            self.body = _mesh_body(tx, feature, cage, self.limit)
            objects = list(self.body.GetVertices())
            at = [geom.xyz(v.Coordinates) for v in objects]
        finder = Finder(cage.points, self.limit)
        self.vertices: dict[int, Any] = {}
        for obj, p in zip(objects, at, strict=True):
            ids = finder.at(p)
            if len(ids) > 1:
                ids = [i for i in ids if self._same_faces(i, obj)]
            if len(ids) == 1:
                self.vertices[ids[0]] = obj
        self.ids = {int(o.Tag): i for i, o in self.vertices.items()}

    def _same_faces(self, vertex, obj) -> bool:
        """Whether the faces round ``obj`` are the ones round a cage vertex."""
        cage = self.cage
        mine = [cage.middle(f) for f in cage.faces if vertex in f]
        with native(default="NX_BUILD_FAILED"):
            corners = [[geom.xyz(v.Coordinates) for v in f.GetVertices()] for f in obj.GetFaces()]
        theirs = [geom.scale([sum(c) for c in zip(*pts, strict=True)], 1 / len(pts))
                  for pts in corners]  # fmt: skip
        finder = Finder(theirs, self.limit)
        return len(mine) == len(theirs) and not finder.missing(mine)

    def _missing(self, what):
        fail("NX_AMBIGUOUS_REFERENCE", f"NX's session does not show {what} apart from the rest",
             hint="Read the cage again with nx_get_subdivision_cage")  # fmt: skip

    def vertex(self, i: int):
        return self.vertices.get(i) or self._missing(f"cage vertex {i}")

    def faces(self, wanted) -> list:
        with native(default="NX_BUILD_FAILED"):
            found = {
                frozenset(self.ids.get(int(v.Tag)) for v in f.GetVertices()): f
                for f in self.body.GetFaces()
            }
        return [found.get(frozenset(self.cage.faces[i])) or self._missing(f"cage face {i}")
                for i in wanted]  # fmt: skip

    def edges(self, wanted) -> list:
        with native(default="NX_BUILD_FAILED"):
            found = {
                frozenset(self.ids.get(int(v.Tag)) for v in _ends(e)): e
                for e in self.body.GetEdges()
            }
        return [found.get(frozenset(e)) or self._missing(f"cage edge {list(e)}") for e in wanted]

    def _all(self, faces: bool):
        return self.body.GetFaces() if faces else self.body.GetEdges()

    def state(self, picked, faces: bool) -> tuple[set[int], list[list[float]]]:
        """What :meth:`pulled` compares with, before an extrusion of ``picked``: the tags of
        the cage's other faces (or edges), and where the corners of ``picked`` are."""
        with native(default="NX_BUILD_FAILED"):
            mine = {int(o.Tag) for o in picked}
            others = {int(o.Tag) for o in self._all(faces)} - mine
            return others, [geom.xyz(v.Coordinates) for o in picked for v in _ends(o)]

    def pulled(self, count: int, faces: bool, others, old) -> list:
        """The ``count`` end faces (or edges) of an extrusion: neither there before nor with a
        corner where one of the picked ones was."""
        finder = Finder(old, self.limit)
        with native(default="NX_BUILD_FAILED"):
            found = [
                o for o in self._all(faces)
                if int(o.Tag) not in others
                and not any(finder.at(geom.xyz(v.Coordinates)) for v in _ends(o))
            ]  # fmt: skip
        readback.expect(len(found) == count, "extruded", "NX did not pull the selection out",
                        got=len(found), wanted=count)  # fmt: skip
        return found


def pick(tx, selection, objects, near) -> None:
    """Fill a builder's cage selection."""
    selection.ClearAndAdd(list(objects), tx.nx.View.Null, tx.nx.Point3d(*map(float, near)))


def continuity(tx, edges, near, sharp: bool) -> None:
    """Make cage edges (NX objects of the open task) sharp or smooth."""
    kinds = kind(tx, "SubdivisionSetContinuityBuilder", "ContinuityTypes")
    with builders.build(tx, collection(tx).CreateSubdivisionSetContinuityBuilder) as b:
        pick(tx, b.TargetObject, edges, near)
        b.ContinuityType = kinds.Sharp if sharp else kinds.Smooth
        b.commit()


def weight(tx, edges, near, percent: int) -> None:
    """Give cage edges (NX objects of the open task) a weight."""
    with builders.build(tx, collection(tx).CreateSubdivisionSetWeightBuilder) as b:
        pick(tx, b.TargetObject, edges, near)
        b.WeightPercent = percent
        b.commit()


def touch(tx, live: Live, cage: Cage) -> None:
    """Commit a cage builder that changes nothing (an edge gets the crease or weight it has):
    without one NX does not rebuild the smooth body from written coordinates."""
    plain = next((e for e in cage.around if e not in cage.weights), None)
    edge = plain or next(iter(cage.around))
    near = cage.points[edge[0]]
    if plain is None:
        weight(tx, live.edges([edge]), near, cage.weights[edge])
    else:
        continuity(tx, live.edges([edge]), near, edge in cage.sharp)


# ---- the result ----------------------------------------------------------------------
def expect_count(cage: Cage, *, vertices=None, faces=None, open_edges=None) -> None:
    got = {"vertices": len(cage.used), "faces": len(cage.faces), "open_edges": len(cage.open_edges)}
    want = {"vertices": vertices, "faces": faces, "open_edges": open_edges}
    for name, wanted in want.items():
        readback.expect(wanted is None or got[name] == wanted, f"cage_{name}",
                        f"The cage has {got[name]} {name.replace('_', ' ')}, not {wanted}",
                        got=got[name], wanted=wanted)  # fmt: skip


def expect_points(tx, cage: Cage, wanted, check: str) -> None:
    """Every point of ``wanted`` is a vertex of the cage."""
    wanted = list(wanted)
    missing = Finder(cage.points, 10 * gap(tx, *wanted)).missing(wanted)
    readback.expect(not missing, check, f"{len(missing)} cage vertices are not where they should be",
                    missing=missing[:5])  # fmt: skip


def outcome(tx, feature, cage: Cage, before: Cage | None = None) -> ShapeData:
    """The answer of a tool that made or changed ``feature`` (its cage is ``cage`` now)."""
    bodies = common.feature_bodies(feature)
    readback.expect(bool(bodies), "bodies", "NX built no body from the cage")
    kbodies.expect_sound(tx, bodies)
    bounds = common.bounds(tx, bodies)
    low, high = cage.box()
    slack = 0.005 * geom.dist(low, high) + gap(tx, low, high)
    readback.expect(
        all(bounds["min"][k] >= low[k] - slack and bounds["max"][k] <= high[k] + slack
            for k in range(3)),
        "inside_cage", "The body reaches out of its cage", body=bounds, cage=[low, high],
    )  # fmt: skip
    sheet = all(common.is_sheet(b) for b in bodies)
    new_vertices: list[int] = []
    new_faces: list[int] = []
    if before is not None:
        limit = 10 * gap(tx, low, high)
        old = Finder([before.points[i] for i in before.used], limit)
        new_vertices = [i for i in cage.used if not old.at(cage.points[i])]
        middles = Finder([before.middle(f) for f in before.faces], limit)
        new_faces = [i for i, f in enumerate(cage.faces) if not middles.at(cage.middle(f))]
    return {
        "feature": tx.ref(feature, kind="feature"),
        "bodies": [tx.ref(b, kind="body") for b in bodies],
        "bounds": bounds,
        "sheet": sheet,
        "volume": None if sheet else measure.volume(tx, bodies),
        "cage": info(cage),
        "new_vertices": new_vertices[:MAX_LISTED],
        "new_faces": new_faces[:MAX_LISTED],
    }


def info(cage: Cage) -> CageInfo:
    low, high = cage.box()
    return {
        "vertices": len(cage.used),
        "edges": len(cage.around),
        "faces": len(cage.faces),
        "open_edges": len(cage.open_edges),
        "bounds": {"min": (low[0], low[1], low[2]), "max": (high[0], high[1], high[2])},
    }
