"""A motion simulation on the fake assembly (``fakes.motion_nx``) for the unit tests.

``simulation_nx()`` turns the fake work part into a motion simulation: ``MotionManager`` with
its collections, ``Session.MotionSession``/``MotionSimulation``, the ``NXOpen.Motion`` enums
and the UF result queries. Records are strict: a member that is not listed here (only names
of the NX 2406 API reference are) raises ``AttributeError``, so a misspelled call fails.

- Builders edit a copy; ``Commit`` stores it, ``Destroy`` without a commit changes nothing.
  ``nx.open`` counts builders not destroyed, ``nx.commits`` lists the committed kinds.
- ``nx.spoil[kind] = fn(record)`` changes what NX stores at a commit (read-back tests);
  ``nx.refusals[kind] = NXException`` makes the commit raise.
- Undo marks also restore the motion objects, like NX's.
- Expressions have a unit symbol of their own (``UNITS``), as NX picks them: tests change it.
- ``nx.motion(link, time)`` gives the solved pose of a body, ``nx.solved`` the number of steps
  the solver manages (None: all), ``nx.loads(joint, time)`` a joint's force and torque.
"""

from __future__ import annotations

from types import SimpleNamespace as NS

from nx_mcp.kit import geom
from tests.kit.objects import NXException, Object
from tests.unit.motion.fakes import motion_nx

# The unit symbols NX holds the builder expressions in (a mm part).
UNITS = {
    "mass": "kg", "inertia": "kg-mm^2", "angle": "\u00b0", "length": "mm", "pitch": "mm",
    "velocity": "mm/s", "angular_velocity": "\u00b0/s", "acceleration": "mm/s^2",
    "angular_acceleration": "\u00b0/s^2", "frequency": "\u00b0/s", "stiffness": "N/mm",
    "damping": "N-s/mm", "force": "N", "torque": "N-mm", "time": "s", "gravity": "mm/s^2",
    "ratio": "",
}  # fmt: skip


def enum(**members):
    return NS(**members)


class Null:
    """A typed null object (``NXOpen.Motion.Link.Null``)."""

    Tag = 0


class Expr:
    """A builder expression in the unit NX gave it."""

    def __init__(self, symbol, value=0.0):
        self.Units = NS(Symbol=symbol, Abbreviation=symbol) if symbol else None
        self.value = float(value)
        self.Type = "Number"

    @property
    def RightHandSide(self):  # noqa: N802 - NX name
        return repr(self.value)

    @RightHandSide.setter
    def RightHandSide(self, text):  # noqa: N802 - NX name
        self.value = float(text)

    def GetValueUsingUnits(self, _option):
        return self.value

    def clone(self):
        return Expr(self.Units.Symbol if self.Units else "", self.value)


class Rec:
    """A record with exactly the members it was made with."""

    def __init__(self, **members):
        self.__dict__.update(members)

    def __setattr__(self, name, value):
        if name not in self.__dict__:
            raise AttributeError(f"{type(self).__name__} has no member {name}")
        self.__dict__[name] = value

    def clone(self):
        copy = object.__new__(type(self))
        copy.__dict__.update(
            {k: v.clone() if hasattr(v, "clone") else v for k, v in self.__dict__.items()}
        )
        return copy


class Pick(Rec):
    """A single selection (``SelectLink``, ``SelectJoint``, ``SelectNXObject``)."""

    def __init__(self):
        super().__init__(Value=None)


class Picks(Rec):
    """``SelectNXObjectList``."""

    def __init__(self):
        super().__init__(items=[])

    def SetArray(self, objects):
        self.items = list(objects)

    def GetArray(self):
        return list(self.items)


class MassProperty(Rec):
    MOMENTS = ("Ixx", "Iyy", "Izz", "Ixy", "Ixz", "Iyz")

    def CopyGeometryMassToUserDefinedMassProperty(self):
        self.MassExpression.value = self.AutoMassExpression.value
        for i, name in enumerate(self.MOMENTS):
            getattr(self, name + "Expression").value = 100.0 * (i + 1)

    def usable(self):
        """NX refuses a user-defined mass without inertia (what a new body starts with)."""
        return self.MassType == 0 or self.IxxExpression.value > 0


class Item(Object):
    """A motion object: its name and the record its builders edit."""

    def __init__(self, name, record):
        super().__init__(name)
        self.record = record


class Builder:
    """A builder over a copy of a record; every member access goes to the record."""

    def __init__(self, nx, kind, items, item, record):
        self.__dict__.update(
            nx=nx, kind=kind, items=items, item=item, record=record.clone(), destroyed=False
        )
        nx.open += 1

    def __getattr__(self, name):
        try:
            return self.__dict__["record"].__dict__[name]
        except KeyError:
            raise AttributeError(f"{self.kind} builder has no member {name}") from None

    def __setattr__(self, name, value):
        setattr(self.record, name, value)

    def Commit(self):
        nx = self.nx
        if self.kind in nx.refusals:
            raise nx.refusals[self.kind]
        if self.kind == "link" and not self.record.MassProperty.usable():
            raise NXException(1, "Invalid mass properties")
        if self.kind in nx.spoil:
            nx.spoil[self.kind](self.record)
        name = nx.name_in(self.kind, self.record)
        if self.item is None:
            self.__dict__["item"] = nx.item_class(self.kind)(name, self.record)
            self.items.append(self.item)
        else:
            self.item.record, self.item.Name = self.record, name
        self.__dict__["record"] = self.record.clone()
        nx.commits.append(self.kind)
        return self.item

    def Destroy(self):
        assert not self.destroyed, "destroyed twice"
        self.__dict__["destroyed"] = True
        self.nx.open -= 1


class Items(list):
    """A motion collection: iterable, with its builder factories as members."""


class Solution(Item):
    """A solution: solving fills its steps from ``nx.solved``."""

    nx = None

    def __init__(self, name, record):
        super().__init__(name, record)
        self.solved = 0

    def GetName(self):
        return self.Name

    def SolveNormalRunSolution(self):
        nx = Solution.nx
        assert nx.initialized, "solve before InitializeSimulation"
        if nx.solve_error is not None:
            raise nx.solve_error
        self.solved = self.record.Step if nx.solved is None else nx.solved
        nx.solves.append(self.Name)

    def LoadResult(self):
        if not self.solved:
            raise NXException(1, "no result file")

    def NewSolutionResult(self):
        return NS(GetNumberOfSteps=lambda: self.solved)

    def GetAnimationControl(self):
        nx = Solution.nx
        nx.animations += 1

        def finish():
            nx.animations -= 1

        def transform(link, step):
            time = self.record.TimeExpression.value * step / self.record.Step
            t, r = nx.motion(link, time)
            return NS(Rxx=r[0][0], Rxy=r[0][1], Rxz=r[0][2], Xt=t[0], Ryx=r[1][0], Ryy=r[1][1],
                      Ryz=r[1][2], Yt=t[1], Rzx=r[2][0], Rzy=r[2][1], Rzz=r[2][2], Zt=t[2])  # fmt: skip

        return NS(GetLinkTransformation=transform, Finish=finish)


class Solutions(Items):
    active = None

    def GetActiveSolution(self):
        return self.active

    def SetActiveSolution(self, solution):
        assert Solution.nx.initialized, "Motion module has not been initialized."
        self.active = solution


def namespace():
    """The ``NXOpen.Motion`` enums and classes the tools use."""
    null = NS(Null=Null)
    return NS(
        Link=null, Joint=null, JointDriver=null, CouplerGear=null, Spring=null, Damper=null,
        VectorForce=null, VectorTorque=null, BodyContact=null, MotionSolution=null,
        LinkMassProperty=NS(MassPropertyType=enum(Automatic=0, UserDefined=1)),
        JointDefine=NS(
            Type=enum(Revolute=0, Slider=1, Cylindrical=2, Screw=3, Universal=4, Spherical=5,
                      Planar=6, Fixed=7),
            OrientationType=enum(Vector=0, Csys=1),
            ScrewJointMethodType=enum(Ratio=0, Displacementcurve=1),
            ScrewJointRatioType=enum(Expression=0, Spline=1, Profile=2),
        ),
        DriverOperation=NS(Type=enum(Undefined=0, Polynomial=1, Harmonic=2, Function=3)),
        MotionEnvironment=NS(Solver=enum(Recurdyn=0, Adams=1, Simcenter=2, ScDesigner=3)),
        ConnectorBuilder=NS(AttachmentType=enum(Link=0, SliderJoint=1)),
        ConnectorCoefficientTypes=enum(Constant=0, Spline=1),
        VobjectApplicationType=enum(ActionReaction=0, ActionOnly=1),
        VobjectCsysType=enum(Userdefined=0, Absolute=1),
        ForceValueTypes=enum(Constant=0, Function=1),
        BodyContactBuilder=NS(ContactTypeOption=enum(CADToCADContact=0, SphereToCADContact=1)),
        BodyContactLms=NS(CoulombFriction=enum(Off=0, On=1)),
        MotionSolutionBuilder=NS(SolutionTypes=enum(Normal=0, Articulation=1),
                                 AnalysisTypes=enum(Dynamic=0, Static=1)),
    )  # fmt: skip


def records(units):
    """A fresh record per builder kind, with NX's defaults."""

    def e(what, value=0.0):
        return Expr(units[what], value)

    def operation(angular):
        prefix = "angular_" if angular else ""
        size = "angle" if angular else "length"
        return Rec(
            TypeOption=0, DisplacementExpression=e(size),
            VelocityExpression=e(prefix + "velocity"),
            AccelerationExpression=e(prefix + "acceleration"), AmplitudeExpression=e(size),
            FrequencyExpression=e("frequency"), PhaseAngleExpression=e("angle"),
            HarmonicDisplacementExpression=e(size),
        )  # fmt: skip

    def vobject(what):
        return Rec(VObject=Rec(
            Name="", Applicationtype=0, Csys=0, ActionLink=Pick(), ReactionLink=Pick(),
            Origin=None, ReactionOrigin=None, XValueType=1, YValueType=1, ZValueType=1,
            XExpression=e(what), YExpression=e(what), ZExpression=e(what),
        ))  # fmt: skip

    def connector(**more):
        return Rec(
            Name="", Attachment=1, ActionLink=Pick(), ActionPoint=None, ReactionLink=Pick(),
            ReactionPoint=None, **more,
        )  # fmt: skip

    return {
        "link": lambda: Rec(
            Name="", Fixed=False, Geometries=Picks(),
            MassProperty=MassProperty(
                MassType=1, MassExpression=e("mass", 1.0), AutoMassExpression=e("mass", 2.0),
                **{m + "Expression": e("inertia") for m in MassProperty.MOMENTS},
            ),
        ),
        "joint": lambda: Rec(JointDefine=Rec(
            Name="", JointType=0, SnapLinks=True, FirstLinkSelection=Pick(),
            SecondLinkSelection=Pick(), FirstOrientationType=1, FirstOrigin=None,
            FirstVector=None, MethodType=1, RatioType=1, ScrewRatioExpression=e("pitch"),
            LowerLimitDefined=False, UpperLimitDefined=False,
            LowerLimitAngleExpression=e("angle"), UpperLimitAngleExpression=e("angle"),
            LowerLimitExpression=e("length"), UpperLimitExpression=e("length"),
        )),
        "driver": lambda: Rec(Name="", Joint=Pick(), DriverMultiOperations=Rec(
            MotionEulerAngle1=operation(True), MotionTranslationZ=operation(False),
        )),
        "gear": lambda: Rec(
            Name="", FirstJoint=Pick(), SecondJoint=Pick(), FirstRadiusExpression=e("length"),
            SecondRadiusExpression=e("length"),
        ),
        "spring": lambda: connector(
            CreateDamper=True, StiffnessType=1, StiffnessExpression=e("stiffness"), LengthFlag=False,
            PreloadedLengthExpression=e("length"),
        ),
        "damper": lambda: connector(CoefficientType=1, CoefficientExpression=e("damping")),
        "force": lambda: vobject("force"),
        "torque": lambda: vobject("torque"),
        "contact": lambda: Rec(
            Name="", ContactType=1, FirstContactGeometryObject=Pick(),
            SecondContactGeometryObject=Pick(),
            LmsParameters=Rec(CoulombFrictionOption=0, StaticCoefficient=e("ratio", 0.3),
                              DynamicCoefficient=e("ratio", 0.2)),
        ),
        "solution": lambda: Rec(
            Name="", SolutionType=2, AnalysisType=1, TimeExpression=e("time", 5.0), Step=50,
            GravityValueExpression=e("gravity", 9806.65),
            GravityVector=NS(Vector=NS(X=0.0, Y=0.0, Z=-1.0)),
        ),
    }  # fmt: skip


# collection of MotionManager -> (builder factory, record kind)
COLLECTIONS = {
    "Links": ("CreateLinkBuilder", "link"),
    "Joints": ("CreateJointBuilder", "joint"),
    "JointDrivers": ("CreateJointDriverBuilder", "driver"),
    "Couplers": ("CreateCouplerGearBuilder", "gear"),
    "Springs": ("CreateSpringBuilder", "spring"),
    "Dampers": ("CreateDamperBuilder", "damper"),
    "VectorForces": ("CreateVectorForceBuilder", "force"),
    "VectorTorques": ("CreateVectorTorqueBuilder", "torque"),
    "BodyContacts": ("CreateBodyContactBuilder", "contact"),
    "MotionSolutions": ("CreateSolutionBuilder", "solution"),
}
EMPTY = ("ScalarForces", "ScalarTorques", "Bushings", "MotionSensors")


def install(nx):
    """Give the fake session the motion seam; ``nx.simulations`` holds the motion parts."""
    nx.units, nx.records = dict(UNITS), None
    nx.spoil, nx.refusals, nx.commits = {}, {}, []
    nx.open = nx.animations = 0
    nx.initialized, nx.solves, nx.solved, nx.solve_error = False, [], None, None
    nx.simulations = []
    nx.solver, nx.freedom = 2, 0
    nx.licenses = {"mechanisms", "sc_motion_solver"}
    nx.motion = lambda link, time: ([0.0, 0.0, 0.0], geom.IDENTITY)
    nx.loads = lambda joint, time: (0.0, 0.0)
    nx.nx.Motion = namespace()
    Solution.nx = nx

    def name_in(kind, record):
        holder = {"joint": "JointDefine", "force": "VObject", "torque": "VObject"}.get(kind)
        return getattr(record, holder).Name if holder else record.Name

    nx.name_in = name_in
    nx.item_class = lambda kind: Solution if kind == "solution" else Item

    def collection(factory, kind):
        items = Solutions() if kind == "solution" else Items()

        def create(obj):
            fresh = obj is Null
            assert fresh or obj in items, f"{factory} takes one of its objects or Null"
            record = records(nx.units)[kind]() if fresh else obj.record
            return Builder(nx, kind, items, None if fresh else obj, record)

        setattr(items, factory, create)
        return items

    nx.mgr = NS(**{name: collection(*spec) for name, spec in COLLECTIONS.items()},
                **{name: Items() for name in EMPTY})  # fmt: skip

    def initialize(part):
        """NX does nothing, silently, for a simulation it does not display."""
        assert part in nx.simulations
        nx.initialized = nx.session.Parts.Display is part

    def count(part):
        assert nx.initialized, "NX crashes: General Fault Exception"
        return nx.freedom

    session = nx.session
    session.LicenseManager = NS(CheckPresence=lambda feature: feature in nx.licenses)
    session.MotionSession = NS(
        IsMotionPart=lambda part: part in nx.simulations,
        InitializeSimulation=initialize,
        Environments=NS(GetSolver=lambda: nx.solver),
    )
    session.MotionSimulation = NS(CalculateGrueblerCount=count)

    def series(index):
        def query(tag, component, frame):
            assert (component, frame) == (nx.nx.UF.Motion.VectorComponent.MAGNITUDE,
                                          nx.nx.UF.Motion.ReferenceFrame.ABSOLUTE)  # fmt: skip
            joint = next(j for j in nx.mgr.Joints if j.Tag == tag)
            solution = nx.mgr.MotionSolutions.active
            dt = solution.record.TimeExpression.value / solution.record.Step
            values = [nx.loads(joint, i * dt)[index] for i in range(solution.solved + 1)]
            return len(values), values

        return query

    nx.uf.Motion = NS(IsInitialized=lambda: nx.initialized, AskForceResults=series(0),
                      AskTorqueResults=series(1))  # fmt: skip
    nx.nx.UF = NS(Motion=NS(VectorComponent=enum(MAGNITUDE="magnitude"),
                            ReferenceFrame=enum(ABSOLUTE="absolute")))  # fmt: skip

    marks = {}
    set_mark, undo = session.SetUndoMark, session.UndoToMark

    def set_undo_mark(*args):
        mark = set_mark(*args)
        marks[mark] = {name: [(i, i.Name, i.record) for i in getattr(nx.mgr, name)]
                       for name in COLLECTIONS}  # fmt: skip
        return mark

    def undo_to_mark(mark, *args):
        undo(mark, *args)
        for name, items in marks[mark].items():
            getattr(nx.mgr, name)[:] = [i for i, _name, _record in items]
            for item, old, record in items:
                item.Name, item.record = old, record

    session.SetUndoMark, session.UndoToMark = set_undo_mark, undo_to_mark
    return nx


def simulation_nx():
    """The fake assembly as a motion simulation with the components FRAME and LID."""
    nx = install(motion_nx())
    nx.simulations.append(nx.asm)
    nx.asm.MotionManager = nx.mgr
    nx.frame, nx.lid = nx.add("FRAME"), nx.add("LID")
    return nx
