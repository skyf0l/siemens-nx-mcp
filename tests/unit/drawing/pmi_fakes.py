"""A fake NX for the PMI tools (``pmi_nx``): the PMI builders the NX 2406 reference names,
which compute a dimension from the picked points and the annotation plane, keep what a
reopened builder must show, and register the PMI ``part.PmiManager.Pmis`` lists."""

from __future__ import annotations

import math
from types import SimpleNamespace as NS

from tests.kit.fake import Factories, Node
from tests.kit.objects import NXException, Object, matrix, point
from tests.unit.display.fakes import STYLES, ModelView, model_views
from tests.unit.drawing.fakes import arc_edge, drawing_nx, install_eval, line_edge

STORED = (
    "Finish", "A2", "ArrowSideWeldData", "OtherSideWeldData", "Type", "Label", "Index", "Width",
    "Height", "OuterDiameter", "InnerDiameter", "AssociatedObjects", "ClipType", "ObjectsToSection",
)  # fmt: skip
CLASSES = {  # builder kind -> (NX class, PmiType member)
    "PmiLinearDimensionBuilder": ("PmiHorizontalDimension", "Dimension"),
    "PmiRadialDimensionBuilder": ("PmiDiameterDimension", "Dimension"),
    "PmiMinorAngularDimensionBuilder": ("PmiMinorAngularDimension", "Dimension"),
    "PmiThicknessDimensionBuilder": ("PmiConcentricCircleDimension", "Dimension"),
    "PmiCurveLengthDimensionBuilder": ("PmiArcLengthDimension", "Dimension"),
    "PmiNoteBuilder": ("PmiNote", "Note"),
    "PmiSurfaceFinishSymbolBuilder": ("PmiSurfaceFinishSymbol", "SurfaceFinish"),
    "PmiLineWeldBuilder": ("PmiLineWeld", "LineWeld"),
    "PmiDatumTargetBuilder": ("PmiDatumTarget", "DatumTarget"),
    "PmiCenterMarkBuilder": ("PmiCenterMark", "Centerline"),
}


class Selection:
    """A ``SelectNXObjectList``."""

    def __init__(self):
        self.objects, self.adds = [], []

    def Clear(self):
        self.objects.clear()

    def Add(self, item, *where):
        self.adds.append((item, *where))
        self.objects.extend(item if isinstance(item, list) else [item])

    def GetArray(self):
        return list(self.objects)


def _xyz(p):
    return [p.X, p.Y, p.Z]


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b, strict=True))


def _measure(b, axes):
    """What NX computes for a PMI dimension builder on the plane ``axes`` (x, y, z)."""
    calls = [b.FirstAssociativity.SetValue.calls[-1][0]]
    if b.SecondAssociativity.SetValue.calls:
        calls.append(b.SecondAssociativity.SetValue.calls[-1][0])
    curves = [c[1].curve for c in calls]
    if b.kind == "PmiLinearDimensionBuilder":
        d = [q - p for p, q in zip(_xyz(calls[0][3]), _xyz(calls[1][3]), strict=True)]
        across, up = _dot(d, axes[0]), _dot(d, axes[1])
        methods = b.Measurement.MeasurementMethod
        if b.Measurement.Method is methods.Horizontal:
            return abs(across)
        return abs(up) if b.Measurement.Method is methods.Vertical else math.hypot(across, up)
    if b.kind == "PmiRadialDimensionBuilder":
        diameter = b.Measurement.Method is b.Measurement.MeasurementMethod.Diametral
        return curves[0][2] * (2 if diameter else 1)
    if b.kind == "PmiCurveLengthDimensionBuilder":
        return curves[0][2] * curves[0][5]
    if b.kind == "PmiMinorAngularDimensionBuilder":
        u, v = ([q - p for p, q in zip(c[1], c[2], strict=True)] for c in curves)
        cos = _dot(u, v) / math.sqrt(_dot(u, u) * _dot(v, v))
        return math.degrees(math.acos(cos))
    if curves[0][0] == "arc":
        return abs(curves[0][2] - curves[1][2])
    a, u = curves[0][1], [q - p for p, q in zip(curves[0][1], curves[0][2], strict=True)]
    w = [q - p for p, q in zip(a, curves[1][1], strict=True)]
    t = _dot(w, u) / _dot(u, u)
    return math.sqrt(sum((x - t * y) ** 2 for x, y in zip(w, u, strict=True)))


def _attach(obj, edges):
    obj.NumberOfAssociativities = len(edges)
    obj.GetAssociativity = lambda i: NS(FirstObject=edges[i - 1], ObjectView=None)


def pmi_nx(units="mm"):
    """An 80 x 50 x 20 block: ``nx.front`` (80 long), ``nx.left`` (50), ``nx.back`` (80),
    ``nx.slant`` (45 degrees to the front), ``nx.upright`` (20 high), ``nx.hole`` (radius 8 at
    25, 25), ``nx.bore`` (radius 5 at 60, 25), ``nx.ring`` (radius 12 around ``hole``),
    ``nx.fillet`` (a quarter of radius 6), ``nx.top`` and ``nx.side`` (faces)."""
    nx = drawing_nx(units)
    part = nx.part
    nx.body = nx.block(80, 50, 20)
    nx.made, nx.stored, nx.pmis, nx.retained = {}, {}, [], False
    nx.moved = (0.0, 0.0, 0.0)  # what NX adds to a requested text position
    nx.front = line_edge(nx, (0, 0, 20), (80, 0, 20))
    nx.back = line_edge(nx, (0, 50, 20), (80, 50, 20))
    nx.left = line_edge(nx, (0, 0, 20), (0, 50, 20))
    nx.slant = line_edge(nx, (0, 0, 20), (30, 30, 20))
    nx.upright = line_edge(nx, (0, 0, 0), (0, 0, 20))
    nx.hole, nx.bore = arc_edge(nx, (25, 25, 20), 8), arc_edge(nx, (60, 25, 20), 5)
    nx.ring = arc_edge(nx, (25, 25, 20), 12)
    nx.fillet = arc_edge(nx, (70, 40, 20), 6, full=False)
    install_eval(nx, [nx.front, nx.back, nx.left, nx.slant, nx.upright, nx.hole, nx.bore, nx.ring,
                      nx.fillet])  # fmt: skip
    nx.top = nx.face((0, 0, 1), (40, 25, 20))
    nx.side = nx.face((0, -1, 0), (40, 0, 10))
    faces = {int(nx.top.Tag): (40.0, 25.0, 20.0), int(nx.side.Tag): (40.0, 0.0, 10.0)}
    # NXOpen for Python names an enum member called None ``NotSet``; its value is 0.
    nx.nx.Annotations.LineWeldDataBuilder.WeldSymbolType = NS(
        NotSet=0, Fillet=1, SquareButt=2, VButt=3
    )
    modeling = nx.uf.Modeling
    modeling.AskFaceUvMinmax = lambda tag: (0.0, 1.0, 0.0, 1.0)
    modeling.AskFaceProps = lambda tag, uv: (list(faces[int(tag)]),)
    modeling.AskPointContainment = lambda p, tag: 1
    nx.uf.ModlGeneral = NS(AskBoundingBox=lambda tag: list(nx.body.box))
    part.Xforms = NS(CreateXform=lambda p, x, y, _update, _scale: _xform(p, x, y))
    types = nx.nx.Annotations.Pmi.PmiType

    def factory(kind):
        def make(existing):
            b = nx.builder(kind, existing)
            b.AssociatedObjects = NS(Nxobjects=Selection())
            b.ObjectsToSection = Selection()
            if existing is None:
                none = nx.nx.Annotations.LineWeldDataBuilder.WeldSymbolType.NotSet
                for side in ("ArrowSideWeldData", "OtherSideWeldData"):
                    setattr(b, side, NS(WeldSymbol=none, WeldSize=""))
                for size in ("Width", "Height", "OuterDiameter", "InnerDiameter"):
                    setattr(b, size, _Expression())
                return b
            src = nx.made[int(existing.Tag)]
            for name in STORED:
                setattr(b, name, nx.stored.get(name, getattr(src, name)))
            leaders = [c[0][0] for c in src.Leader.Leaders.Append.calls]
            values = [d.Leader.SetValue.calls[-1][0] for d in leaders]
            b.Leader = NS(Leaders=NS(Length=len(values), FindItem=lambda i: NS(
                Leader=NS(GetValue=lambda: values[i]))))  # fmt: skip
            return b

        return make

    def commit(b):
        name, member = CLASSES[b.kind]
        obj = type(name, (Object,), {})(name.upper())
        obj.OwningPart, obj.IsOccurrence = part, False
        mark = b.kind == "PmiCenterMarkBuilder"
        obj.AnnotationPlane = (b.Plane if mark else b.Origin.Plane).UserDefinedPlane
        m = obj.AnnotationPlane.Orientation
        axes = [[m.Xx, m.Xy, m.Xz], [m.Yx, m.Yy, m.Yz], [m.Zx, m.Zy, m.Zz]]
        if mark:
            obj.AnnotationOrigin = point(*b.Locations.adds[0][0].curve[1])
            obj.edges = [b.Locations.adds[0][0]]
        else:
            at = _xyz(b.Origin.Origin.SetValue.calls[-1][0][2])
            obj.AnnotationOrigin = point(*(v + d for v, d in zip(at, nx.moved, strict=True)))
            obj.edges = b.AssociatedObjects.Nxobjects.GetArray()
        _attach(obj, obj.edges)
        obj.IsRetained, obj.Suppressed = nx.retained, False
        obj.GetViews = lambda: []
        if member == "Dimension":
            obj.ComputedSize = nx.stored.get("ComputedSize", _measure(b, axes))
            obj.GetDimensionText = lambda: ([f"{obj.ComputedSize:g}"], [])
            obj.ToleranceType = nx.nx.Annotations.ToleranceType.NotSet
            part.Dimensions.append(obj)
        elif member == "Note":
            text = nx.stored.get("text", list(b.Text.TextBlock.SetText.calls[-1][0][0]))
            obj.GetText = lambda: list(text)
        nx.made[int(obj.Tag)] = b
        nx.pmis.append(NS(
            Type=getattr(types, member),
            GetDisplayInstances=lambda: [obj],
            GetAssociatedObject=lambda: NS(GetObjects=lambda: list(obj.edges)),
        ))  # fmt: skip
        return obj

    for kind in CLASSES:
        nx.on_commit(kind, commit)
        if "Dimension" in kind:
            setattr(part.Dimensions, f"Create{kind}", factory(kind))

    def center_mark(existing):
        b = factory("PmiCenterMarkBuilder")(existing)
        b.Locations = Selection()
        return b

    part.Annotations = NS(
        PartsLists=[],
        BendTables=[],
        CreateLeaderData=lambda: Node("LeaderData"),
        CreatePmiNoteBuilder=factory("PmiNoteBuilder"),
        CreatePmiDatumTargetBuilder=factory("PmiDatumTargetBuilder"),
        PmiSurfaceFinishSymbol=NS(
            CreatePmiSurfaceFinishSymbolBuilder=factory("PmiSurfaceFinishSymbolBuilder")
        ),
        Welds=NS(CreatePmiLineWeldBuilder=factory("PmiLineWeldBuilder")),
        Centerlines=NS(CreatePmiCenterMarkBuilder=center_mark),
    )
    _sections(nx, factory("LightweightSectionBuilder"))
    return nx


class _Expression:
    """A builder expression: ``Value`` follows ``RightHandSide``."""

    RightHandSide = "0"

    @property
    def Value(self):
        return float(self.RightHandSide)


def _xform(p, x, y):
    x, y = [x.X, x.Y, x.Z], [y.X, y.Y, y.Z]
    z = [x[1] * y[2] - x[2] * y[1], x[2] * y[0] - x[0] * y[2], x[0] * y[1] - x[1] * y[0]]
    return NS(Origin=p, Orientation=matrix(x, y, z))


class Sections(Factories):
    """``PmiManager.PmiLightweightSections``."""


class LightweightSectionView(ModelView):
    """The model view NX makes for a PMI section."""


def _sections(nx, factory):
    """PMI sections: a new one shows its own view, and NX sections no such view again."""
    nx.curves = 6
    views = model_views(nx)
    nx.nx.View = NS(RenderingStyleType=STYLES)

    def make(existing):
        b = factory(existing)
        if existing is None:
            b.ViewName = f"Section #{len(sections) + 1}"
            b.SetName = lambda name: False  # NX 2406: changes nothing
            return b
        src = nx.made[int(existing.Tag)]
        b.GetOrigin = lambda: nx.stored.get("origin", src.SetOrigin.calls[-1][0][0])
        b.GetNormal = lambda: src.SetNormal.calls[-1][0][0]
        b.GetSectionCurves = lambda: [
            Object("CURVE") for _ in range(nx.curves if src.ObjectsToSection.GetArray() else 0)
        ]
        return b

    sections = Sections(nx)
    sections.CreateLightweightSectionBuilder = make

    def commit(b):
        if isinstance(views.WorkView, LightweightSectionView):
            raise NXException(3, "View is already a lightweight section view.")
        obj = type("LightweightSection", (Object,), {})("SECTION")
        obj.Name = b.ViewName
        obj.OwningPart, obj.IsOccurrence = nx.part, False
        nx.made[int(obj.Tag)] = b
        sections.append(obj)
        views.append(LightweightSectionView(b.ViewName, nx.part))
        views.replace(views.WorkView, views[-1], False)
        return obj

    nx.on_commit("LightweightSectionBuilder", commit)
    nx.part.PmiManager = NS(Pmis=nx.pmis, PmiLightweightSections=sections)


__all__ = ["Selection", "pmi_nx"]
