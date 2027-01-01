"""The Implicit Modeling task and the lattice builders on the shared fake.

``implicit_nx`` adds NX's task environment as NX 2406 behaves: entering it makes the feature
with one empty body, the first operation fills that body, every later one adds a body, a
combination replaces both of its bodies with a new one, and leaving the task writes the one
result body a test declared in ``nx.result`` (``box``,
``volume``, ``area``, ``facets``). ``lattice_nx`` adds the lattice factories.
"""

from __future__ import annotations

import math
from types import SimpleNamespace as NS

from tests.kit.objects import Expression, NXException
from tests.unit.modeling.fakes import feature, new_body
from tests.unit.modeling.shape_fakes import shaped_nx

REFUSED = 949895, "The requested license feature is not available"


class Environment:
    """``Session.ImplicitModelingTaskEnvironment``."""

    def __init__(self, nx):
        self.nx, self.log = nx, []
        self.edit = self.active = None
        self.cancelled = False
        self.work = []  # the working bodies of the open task
        self.empty = None  # the new model's body before the first operation

    def SetImplicitModelToEdit(self, model):
        self.edit = model

    def GetActiveImplicitModel(self):
        return self.active

    def Enter(self):
        if not self.nx.licensed:
            raise NXException(*REFUSED)
        self.log.append("Enter")
        self.cancelled = False
        self.active = self.edit
        if self.edit is None and self.nx.early_feature:
            self.empty = new_body(self.nx, [0, 0, 0, 0, 0, 0])
            self.active = implicit_model(self.nx, [self.empty])

    def operate(self):
        """The body one more operation leaves."""
        if self.empty is not None:
            self.work.append(self.empty)
            self.empty = None
            return
        body = new_body(self.nx, [0, 0, 0, 1, 1, 1])
        self.work.append(body)
        if self.active is not None:
            self.active.bodies.append(body)

    def drop(self, body):
        self.nx.part.Bodies.remove(body)
        self.work.remove(body)
        if self.active is not None and body in self.active.bodies:
            self.active.bodies.remove(body)

    def SetCancelled(self):
        self.cancelled = True
        self.log.append("Cancel")

    def Exit(self):
        self.log.append("Exit")
        for body in list(self.work):
            self.drop(body)
        self.empty = None
        if not self.cancelled and self.nx.result is not None:
            made = convergent(self.nx, **self.nx.result)
            if self.active is None:
                self.active = implicit_model(self.nx, [])
            for old in self.active.bodies:
                if old in self.nx.part.Bodies:
                    self.nx.part.Bodies.remove(old)
            self.active.bodies = [made]
        self.edit = self.active = None


def convergent(nx, box, volume, area=None, facets=1000, centroid=None):
    """A facet body with ``box`` [x0, y0, z0, x1, y1, z1]."""
    body = new_body(nx, list(box), volume)
    body.IsConvergentBody = True
    body.area, body.GetNumberOfFacets = area, lambda: facets
    if centroid is not None:
        body.centroid = centroid
    return body


def implicit_model(nx, bodies):
    f = feature(nx, "IMPLICIT_MODEL", bodies)
    f.DeleteImplicitOperations = lambda operations: None
    f.ref = nx.ref_of(f, "feature")
    return f


def _measured(nx):
    """Mass properties with each body's ``area`` (None: NX reports none)."""
    plain = nx.part.MeasureManager.NewMassProperties

    def mass(found, accuracy, bodies):
        bodies = list(bodies)
        props = plain(found, accuracy, bodies)
        areas = [getattr(b, "area", None) for b in bodies]
        props.Area = None if None in areas else sum(areas)
        return props

    nx.part.MeasureManager.NewMassProperties = mass


def implicit_nx(units="mm"):
    nx = shaped_nx(units)
    _measured(nx)
    nx.licensed, nx.early_feature, nx.result = True, True, None
    env = nx.session.ImplicitModelingTaskEnvironment = Environment(nx)

    def operation(kind):
        def commit(_builder):
            if not env.log or env.log[-1] != "Enter":
                raise NXException(1, "Not in the Implicit Modeling task")
            env.operate()
            return NS(Tag=0)

        def combine(b):
            for body in [*picked(b.TargetBody), *picked(b.ToolBody)]:
                env.drop(body)
            env.operate()
            return NS(Tag=0)

        joins = kind in ("Unite", "Subtract", "Intersect")
        nx.on_commit(f"{kind}Builder1", combine if joins else commit)
        return lambda *a: nx.builder(f"{kind}Builder1", *a)

    kinds = (
        "Block", "Sphere", "Cylinder", "Cone", "Torus", "Ellipsoid", "ImportSolidBody", "Unite",
        "Subtract", "Intersect", "EquationOperation", "GeneralEquationOperation",
        "CartesianPattern", "CylindricalPattern",
    )  # fmt: skip
    factories = {f"Create{k}Builder1": operation(k) for k in kinds}
    for name in ("SetResolutionBuilder", "ImplicitModelingPreferencesBuilder"):
        factories[f"Create{name}"] = lambda *a, name=name: nx.builder(name, *a)
    nx.part.ImplictOperations = NS(**factories)
    return nx


class Field:
    """A ``ScalarFieldWrapper`` without an expression until one is set."""

    def __init__(self, expression=None):
        self.expression = expression

    def GetExpression(self):
        return self.expression

    def SetExpression(self, expression):
        self.expression = expression


def lattice_nx(units="mm"):
    nx = shaped_nx(units)
    _measured(nx)
    nx.licensed = True
    make = nx.builder

    def builder(kind, *args):
        if not nx.licensed:
            raise NXException(*REFUSED)
        b = make(kind, *args)
        if kind in ("Lattice3Builder", "RodThickness2Builder"):
            object.__setattr__(b, "RodDiameter", Field(Expression("rod")))
            object.__setattr__(b, "BallDiameterField", Field())
        return b

    nx.builder = builder
    kinds = (
        "Lattice3", "BodyLattice2", "ClipLattice2", "RodThickness2", "FilterLattice3",
        "ConnectLattices3", "ConnectDanglingRods",
    )  # fmt: skip
    nx.part.Features.LatticeFeatureCollection = NS(
        **{f"Create{k}Builder": lambda *a, k=k: nx.builder(f"{k}Builder", *a) for k in kinds}
    )
    nx.part.FacetedBodies = NS(
        FacetModelingCollection=NS(
            CreateTubeLatticeBuilder=lambda *a: nx.builder("TubeLatticeBuilder", *a)
        )
    )
    return nx


def rods(nx, box, length, diameter):
    """A lattice body of ``length`` round rods of ``diameter`` (thin: no nodes)."""
    body = new_body(nx, list(box), length * math.pi * diameter**2 / 4)
    body.area = length * math.pi * diameter
    body.ref = nx.ref_of(body, "body")
    return body


def commits(nx, kind, *bodies):
    """Committing ``kind`` makes a feature with ``bodies()`` (made then, not before)."""
    nx.on_commit(kind, lambda _b: feature(nx, kind, [make() for make in bodies]))


def picked(collector):
    """The objects of the one dumb rule a collector was filled with."""
    ((rules, *_),) = (call[0] for call in collector.ReplaceRules.calls)
    return [o for rule in rules for o in rule[1]]


def value(expression):
    return float(expression.RightHandSide)


def csys_of(system):
    """``(origin, z axis)`` of a fake coordinate system."""
    origin, matrix, _ = system.args
    return [origin.X, origin.Y, origin.Z], matrix
