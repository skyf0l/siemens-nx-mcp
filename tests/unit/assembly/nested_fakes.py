"""A two-level assembly on ``assembly_nx`` for the component state, structure and override
tools: ``asm`` holds A (blk) and two occurrences SUB1, SUB2 of ``sub.prt``, whose part
holds one ROD (pin) at [10, 0, 0].

The seams follow what NX 2406 showed live: ``out`` arguments come back in the return
tuple, ``SetName`` names one occurrence and UF ``RenameInstance`` all of them, a
non-geometric component leaves its parent's children. Everything they change is restored by
undo marks. ``nx.fault`` names what NX does wrong: ``short`` (one component fewer),
``drift`` (the new occurrence 1 off), ``keeps`` (the moved source stays), ``ignores`` (a
setter does nothing), ``strays`` (a neighbour moves too), ``errors`` (an error list).
"""

from __future__ import annotations

import copy
from types import SimpleNamespace as NS

from nx_mcp.kit import geom
from nx_mcp.kit import pose as kpose
from tests.kit.objects import Collection, NXException, Object, point
from tests.unit.assembly.fakes import ErrorList, assembly_nx, place
from tests.unit.assembly.test_arrangements import Positioner

INHERIT, SUPPRESSED, UNSUPPRESSED, SUP_EXP, UNSUP_EXP = 0, 1, 2, 3, 4
USER, SEQUENTIAL = 0, 1
STATUS = NS(NotUsed=0, Static=1, Free=2, Instantaneous=3, StaticNormal=4, FreeNormal=5,
            InstantaneousNormal=6)  # fmt: skip


class Order(Object):
    def __init__(self, nx, name, kind):
        super().__init__(name)
        self.nx, self.OrderType, self.saved = nx, kind, 0

    def SaveAs(self, name):
        made = Order(self.nx, name, USER)
        self.nx.orders.append(made)
        return made

    def Save(self):
        self.saved += 1

    def Activate(self):
        self.nx.more["active_order"] = self

    def IsActive(self):
        return self.nx.more["active_order"] is self

    def AskChildrenOrder(self, parent):
        kids = parent.GetChildren()
        rank = self.nx.more["ranks"].get((id(self), id(parent)), [])
        return sorted(kids, key=lambda c: rank.index(id(c)) if id(c) in rank else len(rank))


def equip(nx, c):
    """Give occurrence ``c`` the readers and setters of ``NXOpen.Assemblies.Component``."""
    row = nx.more["rows"].setdefault(
        id(c),
        {"quantity": (0, None, ""), "hidden": False, "override": None, "used": None, "driver": {}},
    )
    row.setdefault("instance", [c.Name])
    del row

    def data():
        return nx.more["rows"][id(c)]

    c.GetComponentQuantityType = lambda: data()["quantity"][0]
    c.GetIntegerQuantity = lambda: data()["quantity"][1]
    c.GetRealQuantity = lambda: data()["quantity"][1:]
    c.GetNonGeometricState = lambda: data()["hidden"]
    c.GetPositionOverrideType = lambda: 2 if data()["override"] else 0
    c.GetPositionOverrideParent = lambda: data()["override"]
    c.GetArrangements = lambda: list(getattr(c.Prototype, "arrangements", []))
    c.GetLayerOption = lambda: -1
    c.GetComponentRepresentationMode = lambda: 2
    c.GetConstraints = lambda: []
    c.IsFixed = False
    c.GetDegreesOfFreedom = lambda: NS(
        Result=1, NumTranslational=2, NumRotational=1,
        NumInstantaneousTranslational=0, NumInstantaneousRotational=0,
        TranslationDirection1Status=STATUS.StaticNormal, TranslationDirection1=point(0, 0, 1),
        TranslationDirection2Status=STATUS.NotUsed, TranslationDirection2=point(),
        RotationDirection1Status=STATUS.Free, RotationDirection1=point(0, 0, 1),
        RotationDirection2Status=STATUS.NotUsed, RotationDirection2=point(),
    )  # fmt: skip

    def establish(parent):
        if "ignores" not in nx.fault:
            data()["override"] = parent
        if "strays" in nx.fault:
            nx.a.t = geom.add(nx.a.t, [0, 0, 1])

    def remove(_parent):
        data()["override"] = None
        own = c.Parent.Prototype.ComponentAssembly.MapComponentFromParent(c)
        inch = c.Parent.Prototype.PartUnits == nx.nx.BasePart.Units.Inches
        t = [v * (25.4 if inch else 1.0) for v in own.t]  # NX gives own in that part's units
        if getattr(c.Parent.UsedArrangement, "Name", "") == "OUT":
            t = [35.0, 0.0, 0.0]
        c.t, c.r = kpose.compose((c.Parent.t, c.Parent.r), (t, own.r))
        if "drift" in nx.fault:
            c.t = geom.add(c.t, [0, 0, 1])

    def use(arrangement):
        if "ignores" in nx.fault:
            return
        data()["used"] = arrangement
        for child in c.children:  # OUT holds the rod 25 further along x
            local = [35.0 if arrangement.Name == "OUT" else 10.0, 0.0, 0.0]
            child.t, child.r = kpose.compose((c.t, c.r), (local, geom.IDENTITY))

    c.EstablishPositionOverride, c.RemovePositionOverride = establish, remove
    c.SetUsedArrangement = use
    # UsedArrangement is a property: read through the class made once per fake
    c.__class__ = nx.component_class
    return c


def _wire(nx):
    assembly = nx.asm.ComponentAssembly
    fake = nx.assembly

    def spread(c, parent, drift=0.0):
        pose = (geom.add(c.t, [drift, 0, 0]), c.r)
        made = equip(nx, fake.add(c.Prototype, c.Name, pose, parent))
        for child in c.children:
            spread(child, made)
        return made

    def shown_elsewhere(made, parent):
        """The other occurrences of the receiving part show the new component too, under
        its instance's name: the source's own, whatever ``SetName`` called the occurrence."""
        rows = nx.more["rows"]
        for other in fake.components():
            if other is parent or other.Prototype is not parent.Prototype:
                continue
            for c, source in made:
                local = kpose.compose(kpose.inverse((parent.t, parent.r)), (c.t, c.r))
                pose = kpose.compose((other.t, other.r), local)
                rows[id(c)]["instance"] = instance = [rows[id(source)]["instance"][0]]
                twin = equip(nx, fake.add(c.Prototype, instance[0], pose, other))
                rows[id(twin)]["instance"] = instance

    def rename_instance(tag, name):
        instance = nx.instances[tag]
        for c in fake.components():
            if nx.more["rows"][id(c)]["instance"] is instance and c.Name == instance[0]:
                c.Name = name
        instance[0] = name

    def instance_of(tag):
        c = next(c for c in fake.components() if c.Tag == tag)
        instance = nx.more["rows"][id(c)]["instance"]
        known = next((k for k, v in nx.instances.items() if v is instance), None)
        if known is None:
            known = len(nx.instances) + 1
            nx.instances[known] = instance
        return known

    nx.instances = {}
    nx.uf.Assem.AskInstOfPartOcc, nx.uf.Assem.RenameInstance = instance_of, rename_instance

    def restructure(values, parent, delete):
        values = list(values)[1:] if "short" in nx.fault else list(values)
        made = [spread(c, parent, 1.0 if "drift" in nx.fault else 0.0) for c in values]
        shown_elsewhere(list(zip(made, values, strict=True)), parent)
        if delete and "keeps" not in nx.fault:
            for c in values:
                fake.remove_component(c)
        return made, ErrorList(["Cannot restructure"] if "errors" in nx.fault else [])

    def plainly(comps, arrs, on):
        for c in comps:
            for a in arrs or nx.arrangements:
                nx.more["rows"][id(c)]["driver"].pop(a.Name, None)
            c.IsSuppressed = on
        return ErrorList()

    def suppress(comps, arrs=None, name=None):
        if name is None:
            return plainly(comps, arrs, True)
        for c in comps:
            for a in arrs or nx.arrangements:
                nx.more["rows"][id(c)]["driver"][a.Name] = name
        return ErrorList()

    def unsuppress(comps, arrs=None):
        return plainly(comps, arrs, False)

    def release(comps, arrs=None):
        raise NXException(1, "Internal error")

    def driver(c, a=None):
        name = nx.more["rows"][id(c)]["driver"].get((a or nx.arrangements[0]).Name)
        return next((e for e in nx.asm.Expressions if e.Name == name), None)

    def suppressed(c, a=None):
        found = driver(c, a)
        if found is None:
            return SUPPRESSED if c.IsSuppressed else UNSUPPRESSED, True
        off = found.Value == 0 or "ignores" in nx.fault
        return SUP_EXP if off else UNSUP_EXP, True

    def set_row(key):
        def setter(c, *value):
            if "ignores" not in nx.fault:
                nx.more["rows"][id(c)][key] = value[0] if len(value) == 1 else value

        return setter

    def reorder(order, parent, children):
        assert {id(c) for c in children} == {id(c) for c in parent.GetChildren()}
        if order.OrderType != USER:
            raise NXException(1, "A system defined order cannot be changed")
        if "ignores" not in nx.fault:
            nx.more["ranks"][(id(order), id(parent))] = [id(c) for c in children]

    def set_hidden(c, value):
        """A non-geometric component keeps its object and leaves its parent's children."""
        set_row("hidden")(c, value)
        siblings = c.Parent.children
        if nx.more["rows"][id(c)]["hidden"] and c in siblings:
            siblings.remove(c)
        elif not nx.more["rows"][id(c)]["hidden"] and c not in siblings:
            siblings.append(c)

    def occurrences_of(_assembly, part):
        tags = [c.Tag for c in everyone if int(c.Prototype.Tag) == int(part)]
        return tags, len(tags)

    everyone = fake.components()
    nx.uf.Assem.AskOccsOfPart = occurrences_of
    nx.nx.TaggedObjectManager = NS(
        GetTaggedObject=lambda tag: next(c for c in everyone if c.Tag == tag)
    )

    quantity = set_row("quantity")
    assembly.SetIntegerQuantity = lambda c, n: quantity(c, 1, n, "")
    assembly.SetRealQuantity = lambda c, n, units: quantity(c, 2, n, units)
    assembly.SetAsRequiredQuantity = lambda c: quantity(c, 3, None, "")
    assembly.SetNonGeometricState = set_hidden
    assembly.RestructureComponents = restructure
    assembly.CopyComponents = lambda values: [spread(c, c.Parent) for c in values]
    assembly.SuppressComponents, assembly.UnsuppressComponents = suppress, unsuppress
    assembly.ReleaseSuppression = release
    assembly.GetSuppressionExpression, assembly.GetSuppressedState = driver, suppressed
    assembly.GetComponentOrders = lambda: list(nx.orders)
    assembly.GetActiveOrder = lambda: nx.more["active_order"]
    assembly.ReorderChildrenOfParent = reorder
    assembly.Arrangements = nx.arrangements
    assembly.ActiveArrangement = nx.arrangements[0]
    constraints = fake.positioner.Constraints
    assembly.Positioner = Positioner(nx, NS(active=nx.arrangements[0]))
    assembly.Positioner.Constraints = constraints


def _undo(nx):
    session = nx.session
    set_mark, undo = session.SetUndoMark, session.UndoToMark
    saved = {}

    def set_undo_mark(*args):
        mark = set_mark(*args)
        rows = {k: {**v, "driver": dict(v["driver"])} for k, v in nx.more["rows"].items()}
        saved[mark] = (
            {**nx.more, "rows": rows, "ranks": copy.copy(nx.more["ranks"])},
            list(nx.orders),
        )
        return mark

    def undo_to_mark(mark, *args):
        undo(mark, *args)
        nx.more, nx.orders[:] = saved[mark][0], saved[mark][1]

    session.SetUndoMark, session.UndoToMark = set_undo_mark, undo_to_mark


def nested_nx():
    nx = assembly_nx()
    base = type(place(nx, nx.blk, "A"))
    nx.fault = set()
    nx.component_class = type(
        "Comp",
        (base,),
        {"UsedArrangement": property(lambda self: nx.more["rows"][id(self)]["used"])},
    )
    system = Order(nx, "Chronological", SEQUENTIAL)
    nx.orders = [system]
    nx.more = {"rows": {}, "ranks": {}, "active_order": system}
    nx.arrangements = Collection([Object("Arrangement 1"), Object("SHIP")])
    nx.sub = nx.new_part("parts/sub.prt")
    nx.sub.Save()
    nx.session.Parts.Work = nx.session.Parts.Display = nx.asm
    nx.sub.arrangements = [Object("IN"), Object("OUT")]
    nx.asm.arrangements = []
    own = NS(t=[10.0, 0.0, 0.0], r=[list(map(float, r)) for r in geom.IDENTITY])
    own.GetPosition = lambda: base.GetPosition(own)
    nx.sub.ComponentAssembly.MapComponentFromParent = lambda c: own
    nx.sub.ComponentAssembly.ActiveArrangement = nx.sub.arrangements[0]
    nx.a = nx.assembly.components()[0]
    nx.sub1 = place(nx, nx.sub, "SUB1", (100, 0, 0))
    nx.sub2 = place(nx, nx.sub, "SUB2", (0, 200, 0), [[0, -1, 0], [1, 0, 0], [0, 0, 1]])
    nx.rod1 = nx.assembly.add(nx.pin, "ROD", ([110, 0, 0], geom.IDENTITY), nx.sub1)
    nx.rod2 = nx.assembly.add(nx.pin, "ROD", ([0, 210, 0], nx.sub2.r), nx.sub2)
    equip(nx, nx.assembly.root)
    for c in nx.assembly.components():
        c.ref = nx.ref_of(c, "component")
        equip(nx, c)
        if c.children:
            nx.more["rows"][id(c)]["used"] = nx.sub.arrangements[0]
    nx.nx.Assemblies = NS(
        **vars(nx.nx.Assemblies),
        ComponentQuantity=NS(Integer=1, Real=2, AsRequired=3),
        PositionOverrideType=NS(Unloaded=1, Explicit=2, MatingImplicit=3, ConstraintImplicit=4),
        Component=NS(RepresentationMode=NS(Lightweight=0, Partial=1, Exact=2, NotSet=3)),
        DegreesOfFreedomResult=NS(Unknown=0, Success=1),
        DegreesOfFreedomStatus=STATUS,
        Order=NS(Type=NS(UserDefinedComponent=USER, SequentialComponent=SEQUENTIAL)),
        ComponentAssembly=NS(
            SuppressedState=NS(
                Inherit=INHERIT,
                Suppressed=SUPPRESSED,
                Unsuppressed=UNSUPPRESSED,
                SuppressedByExp=SUP_EXP,
                UnsuppressedByExp=UNSUP_EXP,
            )  # fmt: skip
        ),
    )
    nx.nx.Positioning = NS(
        **vars(nx.nx.Positioning), ComponentNetwork=NS(ArrangementsMode=NS(Existing=0))
    )
    nx.asm.Expressions = Collection()
    _wire(nx)
    _undo(nx)
    return nx
