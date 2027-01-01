"""Shared by the implicit and lattice tools: NX's Implicit Modeling task, cell sizes and the
facts every result is checked by (volume, relative density, mean rod diameter, box).

NX makes implicit operations only inside its Implicit Modeling task. Entering it starts an
Implicit Model feature with one empty body, which the first operation fills; every later one
adds a body, and leaving the task writes the one result, a convergent (facet) body. Each tool
call enters the task, makes all its operations and leaves it, so no call leaves NX in the
task; a failure cancels the task before the kernel rolls back. Never iterate
``part.ImplictOperations``: NX 2406 then opens its "invalid or unsuitable OM object" alert.
"""

from __future__ import annotations

import contextlib
import math
from typing import Annotated

from nx_mcp.core.errors import fail, native
from nx_mcp.core.types import Items, Length
from nx_mcp.domains.modeling import common
from nx_mcp.kit import args, builders, expr, geom, licenses, measure, modeling_curves, readback

IMPLICIT = ("nx_implicit",)
LATTICE = ("nx_lattice_designer",)
# A cube's edge or three edges.
CellSize = Length | Annotated[list[Length], Items(3, 3)]
# Voxels of the model's box. One NX call cannot be stopped, so the largest accepted call must
# stay near a minute or two. Seconds per million voxels in NX 2406: a gyroid 35, a repeated
# cell body 180, a shape and its joint 30, an equation 90 (290 when a body cuts it).
MAX_VOXELS = 3e6
USUAL_VOXELS = 1e6  # the default voxel size stays below this where the detail allows it
# Unit cells one call may ask for: NX 2406 took 20 ms each (512 cells of rods: 10.5 s).
MAX_CELLS = 4_000


class Task:
    """The open Implicit Modeling task: which bodies its operations make, and its feature."""

    def __init__(self, tx, environment, *, fresh: bool):
        self._tx, self._environment = tx, environment
        self.active = environment.GetActiveImplicitModel()
        self._features = {int(f.Tag) for f in tx.part.Features}
        self._known = {int(b.Tag) for b in self.bodies()}
        if self.active is not None:
            self._features.discard(int(self.active.Tag))
            if fresh:  # the new model's empty body: the first operation fills it
                self._known -= {int(b.Tag) for b in common.feature_bodies(self.active)}

    def bodies(self) -> list:
        """The part's bodies and those of the active implicit model, each once. The model is
        asked for every time: a new one may start with its first operation."""
        self.active = self._environment.GetActiveImplicitModel() or self.active
        own = common.feature_bodies(self.active) if self.active is not None else []
        return list({int(b.Tag): b for b in [*self._tx.part.Bodies, *own]}.values())

    def made(self, what: str, target=None):
        """The body the last operation left: a new one, else ``target`` when it is alive."""
        found = self.bodies()
        new = [b for b in found if int(b.Tag) not in self._known]
        self._known = {int(b.Tag) for b in found}
        if len(new) == 1:
            return new[0]
        alive = target is not None and int(target.Tag) in self._known
        readback.expect(
            not new and alive,
            "operation_body",
            f"NX left {len(new)} new bodies after the implicit {what}, not 1",
        )
        return target

    def feature(self):
        """The Implicit Model feature, once the task has ended."""
        new = [f for f in self._tx.part.Features if int(f.Tag) not in self._features]
        if self.active is not None and any(int(f.Tag) == int(self.active.Tag) for f in new):
            return self.active
        readback.expect(len(new) == 1, "feature", f"NX made {len(new)} implicit models, not 1")
        return new[0]


@contextlib.contextmanager
def task(tx, model=None):
    """Inside NX's Implicit Modeling task: a new model, or ``model`` to change it."""
    environment = builders.first(tx.session, "ImplicitModelingTaskEnvironment")
    with licenses.attempt(tx, IMPLICIT):
        try:
            with native(default="NX_BUILD_FAILED"):
                if model is not None:
                    environment.SetImplicitModelToEdit(model)
                environment.Enter()
                yield Task(tx, environment, fresh=model is None)
                environment.Exit()
        except BaseException:
            with contextlib.suppress(Exception):
                environment.SetCancelled()
            with contextlib.suppress(Exception):
                environment.Exit()
            raise


def outside_task(tx) -> None:
    """``NX_WRONG_APPLICATION`` while NX is in a task (the engineer's own). NX 2406 says
    ``IsInTaskEnvironment`` False in the Implicit Modeling task: its open model tells."""
    environment = getattr(tx.session, "ImplicitModelingTaskEnvironment", None)
    open_model = environment is not None and environment.GetActiveImplicitModel() is not None
    if open_model or getattr(tx.session, "IsInTaskEnvironment", False) is True:
        fail(
            "NX_WRONG_APPLICATION",
            "NX is already in a task environment",
            hint="Ask the engineer to finish the open task in NX",
        )


def operation(tx, kind: str):
    """A builder context for a new implicit operation, such as ``Block`` or ``Unite``."""
    # NXOpen spells the collection "ImplictOperations".
    factory = builders.first(tx.part.ImplictOperations, f"Create{kind}Builder1")
    return builders.build(tx, factory, getattr(tx.nx.Implicit, kind).Null)


def csys(tx, origin, z=(0.0, 0.0, 1.0)):
    """A coordinate system at ``origin`` with its Z along ``z`` (:func:`frame`)."""
    rows = geom.transpose(frame(z))
    return tx.part.CoordinateSystems.CreateCoordinateSystem(
        tx.nx.Point3d(*(float(v) for v in origin)), builders.matrix(tx, rows), False
    )


def frame(z) -> list[list[float]]:
    """``[x, y, z]`` unit axes: x is absolute X (Y when z is along X) made square to z."""
    z = geom.unit(z, "/direction")
    x = [1.0, 0.0, 0.0] if abs(z[0]) < 0.9 else [0.0, 1.0, 0.0]
    x = geom.unit(geom.sub(x, geom.scale(z, geom.dot(x, z))))
    return [x, geom.cross(z, x), z]


# ---- cell sizes and voxels ---------------------------------------------------------------
def cell(size, field: str = "/cell_size") -> list:
    """The three edges of a ``CellSize``, each positive (one value: a cube)."""
    args.required(size, field)
    if not isinstance(size, (list, tuple)):
        above_zero(size, field)
        return [size] * 3
    for i, value in enumerate(size):
        above_zero(value, f"{field}/{i}")
    return list(size)


def above_zero(value, field: str) -> None:
    if not float(value) > 0:
        fail("NX_INVALID_ARGUMENT", f"{field.split('/')[1]} must be positive", field=field)


def only(given: dict, allowed, what: str) -> None:
    """Refuse a given argument (not None) that ``what`` does not take."""
    for name, value in given.items():
        if value is not None and name not in allowed:
            fail(
                "NX_INVALID_ARGUMENT",
                f"{what} does not take {name}; it takes {', '.join(allowed)}",
                field=f"/{name}",
            )


def drive_cell(owner, sizes, flag: str, edge: str) -> None:
    """Set a cube (``edge``) or three edge lengths on ``owner``; ``flag`` is NX's switch."""
    uniform = sizes[0] is sizes[1] is sizes[2]
    setattr(owner, flag, uniform)
    if uniform:
        expr.drive(getattr(owner, edge), sizes[0])
    else:
        for name, value in zip(("SizeX", "SizeY", "SizeZ"), sizes, strict=True):
            expr.drive(getattr(owner, name), value)


def check_cells(amount: float, one: float) -> None:
    """Refuse a cell so small that the lattice would hold too many (``amount / one``)."""
    if amount / one > MAX_CELLS:
        fail(
            "NX_TOO_MANY_OBJECTS",
            f"The lattice would hold about {amount / one:.3g} cells (limit {MAX_CELLS})",
            field="/cell_size",
            hint="Use larger cells or a smaller region",
        )


def voxel(value, detail: float, box, share: float = 10.0, *, usual=USUAL_VOXELS, most=MAX_VOXELS):
    """The voxel size to use: ``value`` checked against the smallest ``detail`` and the
    ``box``, else ``1 / share`` of the detail, coarser for a large box (``usual`` voxels) but
    never coarser than 0.4 of the detail (NX loses one side of a wall two voxels thick).
    Refuses more than ``most``."""
    low, high = box
    room = math.prod(b - a for a, b in zip(low, high, strict=True))
    if value is None:
        size = min(0.4 * detail, max(detail / share, (room / min(usual, most)) ** (1.0 / 3.0)))
    else:
        above_zero(value, "/voxel_size")
        size = float(value)
        if size > detail:
            fail(
                "NX_INVALID_ARGUMENT",
                f"voxel_size {size:g} is larger than the smallest detail ({detail:g}), "
                "which would vanish",
                field="/voxel_size",
                hint=f"Use about {detail / share:.3g}",
            )
    count = room / size**3
    if count > 1.001 * most:
        least = (room / most) ** (1.0 / 3.0)
        fail(
            "NX_INVALID_ARGUMENT",
            f"voxel_size {size:.3g} gives {count:,.0f} voxels (limit {most:,.0f}): NX would "
            "compute for many minutes and cannot be stopped",
            field="/voxel_size",
            hint=f"Use at least {least:.3g}, or a smaller body, larger cells or thicker walls",
        )
    return value if value is not None else size


# ---- read-back ---------------------------------------------------------------------------
def facts(tx, bodies) -> dict:
    """``{volume, area, rod}`` of ``bodies``; ``rod`` is 4 V / A, the diameter of thin round
    rods (None without an area)."""
    found = measure.mass(tx, bodies)
    volume, area = found["volume"], found["area"]
    readback.expect(volume > 0, "volume", "NX built an empty body", volume=volume)
    return {"volume": volume, "area": area, "rod": 4.0 * volume / area if area else None}


def expect_inside(tx, bodies, box, slack: float) -> list[list[float]]:
    """The box of ``bodies``, which must lie in ``box`` widened by ``slack``."""
    low, high = measure.bounds(tx, bodies)
    slack += modeling_curves.limit(tx, *box)
    readback.expect(
        all(low[i] >= box[0][i] - slack and high[i] <= box[1][i] + slack for i in range(3)),
        "bounds",
        "The result reaches outside the region it was asked to fill",
        bounds=[low, high],
        region=[list(box[0]), list(box[1])],
        slack=slack,
    )
    return [modeling_curves.clean(low), modeling_curves.clean(high)]


def expect_rods(found: dict, diameter: float, density: float | None = None) -> None:
    """The rods have about the asked ``diameter`` (4 V / A). Nodes shorten the free rod
    surface, so only a sparse lattice (``density`` below 0.3) has an upper limit."""
    if found["rod"] is None:
        return
    sparse = density is not None and density < 0.3
    readback.expect(
        found["rod"] >= 0.5 * diameter and (not sparse or found["rod"] <= 2.5 * diameter),
        "rod_diameter",
        f"The rods measure about {found['rod']:.4g} thick, not {diameter:.4g}",
        measured=found["rod"],
        wanted=diameter,
    )


def facets(bodies) -> int | None:
    """Facets of convergent ``bodies``; None when NX counts none (exact or lattice bodies)."""
    total = 0
    for body in bodies:
        try:
            total += int(body.GetNumberOfFacets())
        except Exception:  # GetNumberOfFacets refuses a body that is not convergent
            return None
    return total
