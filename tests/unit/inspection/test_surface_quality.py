"""nx_check_face_continuity and nx_create_surface_analysis on the fake kit: shared edges,
sampled verdicts, NX's own verdict, display analyses and refusals."""

from types import SimpleNamespace as NS

import pytest

from nx_mcp.kit import analysis_objects, surface
from tests.kit import run
from tests.unit.inspection.fakes import inspection_nx


class Selection(list):
    def Add(self, objs):  # noqa: N802 - NXOpen name
        self.extend(objs)
        return True


class Builder:
    """A GeometricAnalysis builder: records settings, commits one analysis object."""

    def __init__(self, nx, kind, made, results=(True, True, False, False)):
        self.nx, self.kind, self.made, self.results = nx, kind, made, list(results)
        self.MultiFace = self.Faces = Selection()
        self.SelectedCurves = NS(ReplaceRules=lambda rules, _f: setattr(self, "rules", rules))
        self.CombOptions = NS(Density=50)
        self.committed = []
        self.destroyed = False
        self.started = False

    def StartRadiusAnalysis(self):  # noqa: N802
        self.started = True

    StartSlopeAnalysis = StartDistanceAnalysis = StartRadiusAnalysis  # noqa: N815

    def Commit(self):  # noqa: N802
        obj = NS(kind=self.kind, Name="", SetName=lambda n: setattr(obj, "Name", n))
        obj.Tag = 90000 + len(self.made)
        self.committed.append(obj)
        self.made.append(self)
        if self.kind == "continuity":  # NX 2406: its distance and angle thresholds
            n = len(self.nx.part.Expressions)
            for k, formula in enumerate(("0.001", str(self.G1Tolerance))):
                self.nx.expression(f"p{n + k + 500}", formula)
        return None if self.kind == "comb" else obj

    def GetCommittedObjects(self):  # noqa: N802
        return list(self.committed)

    def GetGxResult(self, i):  # noqa: N802
        return self.results[i] if self.committed else False

    def Destroy(self):  # noqa: N802
        self.destroyed = True


def enums(*names):
    return NS(**{n: n for n in names})


def with_analysis(nx, results=(True, True, False, False), displayed=True):
    """Analysis builders on ``nx``; ``UpdateManager`` deletes analysis objects (UF
    ``AskStatus`` then reads them as gone)."""
    made: list = []
    nx.session.Parts.Display = nx.part if displayed else None
    dead: set = set()
    nx.uf.Obj = NS(AskStatus=lambda tag: 2 if int(tag) in dead else analysis_objects.UF_OBJ_ALIVE)
    delete = nx.session.UpdateManager.AddToDeleteList

    def add_to_delete_list(objects):
        dead.update(int(o.Tag) for o in objects if hasattr(o, "kind"))
        delete([o for o in objects if not hasattr(o, "kind")])

    nx.session.UpdateManager.AddToDeleteList = add_to_delete_list
    nx.session.UpdateManager.ClearErrorList = lambda: None

    def factory(kind):
        return lambda _obj: Builder(nx, kind, made, results)

    objects = NS(
        CreateSurfaceContinuityAnalysisBuilder=factory("continuity"),
        CreateCurveCurvatureAnalysisBuilder=factory("comb"),
        AnalysisObjectsEx=NS(
            CreateReflectionAnalysisBuilder1=factory("reflection"),
            CreateRadiusAnalysisBuilder1=factory("radius"),
            CreateSlopeAnalysisBuilder1=factory("slope"),
            CreateDistanceAnalysisBuilder1=factory("distance"),
        ),
        __iter__=None,
    )
    nx.part.AnalysisManager.AnalysisObjects = objects
    nx.nx.GeometricAnalysis = NS(
        SurfaceContinuityAnalysisBuilder=NS(Types=enums("MultiFace")),
        ReflectionAnalysisBuilder1=NS(
            Types=enums("LineImages"),
            LineImageTypes=enums("BlackLines", "BlackandWhiteLines", "ColoredLines"),
            NumberOfLinesOptions=enums("Four", "Eight", "Sixteen", "ThirtyTwo", "SixtyFour"),
            LineOrientationType=enums("Horizontal", "Vertical", "Both"),
        ),
        RadiusAnalysisBuilder1=NS(
            Types=enums("Gaussian", "Minimum", "Maximum", "Mean"), DisplayModes=enums("Fringe")
        ),
        SlopeAnalysisBuilder1=NS(DisplayModes=enums("Fringe")),
        DistanceAnalysisBuilder1=NS(DisplayModes=enums("Fringe")),
    )
    nx.part.Planes = NS(
        CreatePlane=lambda origin, normal, option: NS(kind="plane", Origin=origin, Normal=normal)
    )
    return made


def shared_pair(body):
    """Two faces of a fake block that share an edge, and a face opposite the first."""
    first = body.faces[0]
    edge = first.GetEdges()[0]
    second = next(f for f in edge.GetFaces() if f is not first)
    far = next(
        f
        for f in body.faces
        if f is not first and not set(map(id, f.GetEdges())) & set(map(id, first.GetEdges()))
    )
    return first, second, edge, far


def test_shared_edges_are_sampled_and_judged(monkeypatch):
    nx = inspection_nx()
    body = nx.block(10, 10, 10)
    first, second, edge, _far = shared_pair(body)
    calls = []

    def report(tx, e, f1, e2, f2, samples):
        calls.append((e, e2, {f1.Tag, f2.Tag}, samples))
        return {"gap": 0.0, "angle": 0.05, "curvature": 0.2, "samples": samples, "unresolved": 0}

    monkeypatch.setattr(surface, "edge_continuity", report)
    ok = run(nx, "nx_check_face_continuity", faces=[first.ref, second.ref], samples=5)
    assert ok.ok and ok.mutation_outcome == "not_applicable", ok
    assert calls == [(edge, edge, {first.Tag, second.Tag}, 5)]
    d = ok.data
    assert d["edges"][0]["edge"]["id"] == edge.ref and len(d["edges"][0]["faces"]) == 2
    assert (d["g1"], d["g2"]) == (True, False) and d["angle"] == 0.05 and d["curvature"] == 0.2
    assert d["samples"] == 5 and d["tolerances"] == {"angle": 0.1, "curvature": 0.01}
    assert "nx" not in d  # no analysis builders on this host
    loose = run(nx, "nx_check_face_continuity", faces=[first.ref, second.ref],
                tolerances={"curvature": 0.5})  # fmt: skip
    assert loose.data["g2"] is True


def test_nx_verdict_comes_from_a_temporary_analysis(monkeypatch):
    nx = inspection_nx()
    body = nx.block(10, 10, 10)
    first, second, _edge, _far = shared_pair(body)
    made = with_analysis(nx, results=(True, False, False, False))
    monkeypatch.setattr(
        surface,
        "edge_continuity",
        lambda *a: {"gap": 0.0, "angle": 90.0, "curvature": 0.0, "samples": 9, "unresolved": 0},
    )
    ok = run(nx, "nx_check_face_continuity", faces=[first.ref, second.ref],
             tolerances={"angle": "0.5 deg"})  # fmt: skip
    assert ok.data["nx"] == {"g0": True, "g1": False} and ok.data["g1"] is False
    (b,) = made
    assert b.Type == "MultiFace" and b.G1Tolerance == 0.5 and b.destroyed
    assert list(b.MultiFace) == [first, second]


def test_unresolved_samples_leave_the_verdict_open(monkeypatch):
    nx = inspection_nx()
    first, second, _e, _f = shared_pair(nx.block(10, 10, 10))
    monkeypatch.setattr(
        surface,
        "edge_continuity",
        lambda *a: {"gap": 0.0, "angle": None, "curvature": None, "samples": 9, "unresolved": 9},
    )
    d = run(nx, "nx_check_face_continuity", faces=[first.ref, second.ref]).data
    assert d["g1"] is None and d["angle"] is None and d["edges"][0]["unresolved"] == 9


def test_faces_without_a_shared_edge_are_refused():
    nx = inspection_nx()
    first, _second, _edge, far = shared_pair(nx.block(10, 10, 10))
    bad = run(nx, "nx_check_face_continuity", faces=[first.ref, far.ref])
    assert bad.error["code"] == "NX_WRONG_GEOMETRY" and "nx_check_continuity" in bad.error["hint"]
    angle = run(nx, "nx_check_face_continuity", faces=[first.ref, far.ref],
                tolerances={"angle": 95})  # fmt: skip
    assert angle.error["field"] == "/tolerances/angle"


def test_reflection_analysis_is_kept_and_named():
    nx = inspection_nx()
    first, second, _e, _f = shared_pair(nx.block(10, 10, 10))
    made = with_analysis(nx)
    ok = run(nx, "nx_create_surface_analysis", type="reflection", faces=[first.ref, second.ref],
             lines=32, line_type="black", orientation="both")  # fmt: skip
    assert ok.ok and ok.mutation_outcome == "committed", ok
    (b,) = made
    assert (b.Type, b.LineImageType, b.LineNumber, b.LineOrientation) == (
        "LineImages", "BlackLines", "ThirtyTwo", "Both"
    )  # fmt: skip
    assert b.committed[0].Name == "NX_MCP_REFLECTION_1" and b.destroyed
    assert ok.data["type"] == "reflection" and ok.data["faces"] == 2
    assert ok.data["name"] == "NX_MCP_REFLECTION_1" and ok.data["analyses"] == 1
    again = run(nx, "nx_create_surface_analysis", type="reflection", faces=[first.ref])
    assert again.data["name"] == "NX_MCP_REFLECTION_2" and again.data["analyses"] == 2


def test_comb_continuity_and_radius_analyses():
    nx = inspection_nx()
    body = nx.block(10, 10, 10)
    first, second, edge, _f = shared_pair(body)
    made = with_analysis(nx)
    comb = run(nx, "nx_create_surface_analysis", type="curvature_comb", curves=[edge.ref],
               density=80)  # fmt: skip
    assert comb.ok and made[-1].rules == [("EdgeDumb", [edge])]
    assert made[-1].CombOptions.Density == 80 and made[-1].ShowCombs is True
    cont = run(nx, "nx_create_surface_analysis", type="continuity", faces=[first.ref, second.ref],
               angle=0.5)  # fmt: skip
    assert cont.ok and made[-1].G1Tolerance == 0.5 and made[-1].G2 is True
    radius = run(nx, "nx_create_surface_analysis", type="radius", faces=[first.ref],
                 radius_type="mean")  # fmt: skip
    assert radius.ok and made[-1].Type == "Mean" and made[-1].started
    assert made[-1].DisplayMode == "Fringe"


def test_slope_reports_sampled_angles_from_the_direction():
    nx = inspection_nx()
    body = nx.block(10, 10, 10)
    top, side = body.face((0, 0, 1)), body.face((1, 0, 0))
    made = with_analysis(nx)
    ok = run(nx, "nx_create_surface_analysis", type="slope", faces=[top.ref, side.ref],
             samples_per_axis=2)  # fmt: skip
    assert ok.ok and ok.mutation_outcome == "committed", ok
    (b,) = made
    assert b.kind == "slope" and b.started and b.destroyed and list(b.Faces) == [top, side]
    assert b.Vector.kind == "direction" and b.DisplayMode == "Fringe"
    assert b.committed[0].Name == "NX_MCP_SLOPE_1"
    v = ok.data["values"]
    assert (v["min"], v["max"], v["mean"], v["samples"]) == (0.0, 90.0, 45.0, 8)
    tilted = run(nx, "nx_create_surface_analysis", type="slope", faces=[top.ref],
                 direction=[0, 0, -1], samples_per_axis=1)  # fmt: skip
    assert tilted.data["values"]["min"] == pytest.approx(180.0)
    v3 = made[-1].Vector.Vector
    assert (v3.X, v3.Y, v3.Z) == (0.0, 0.0, -1.0)


def test_distance_reports_signed_offsets_from_the_plane():
    nx = inspection_nx()
    body = nx.block(10, 10, 10, origin=(0, 0, 5))
    top, bottom = body.face((0, 0, 1)), body.face((0, 0, -1))
    made = with_analysis(nx)
    ok = run(nx, "nx_create_surface_analysis", type="distance", faces=[top.ref, bottom.ref],
             plane={"origin": [0, 0, 10], "normal": [0, 0, 1]})  # fmt: skip
    assert ok.ok, ok
    (b,) = made
    assert b.kind == "distance" and b.started and b.Plane.kind == "plane"
    assert (b.Plane.Origin.Z, b.Plane.Normal.Z) == (10.0, 1.0)
    v = ok.data["values"]
    assert (v["min"], v["max"], v["mean"], v["samples"]) == (-5.0, 5.0, 0.0, 50)
    xy = run(nx, "nx_create_surface_analysis", type="distance", faces=[top.ref], plane="xy")
    assert (
        xy.data["values"]["max"] == 15.0
        and "values"
        not in run(nx, "nx_create_surface_analysis", type="radius", faces=[top.ref]).data
    )


def test_background_parts_get_no_analysis_object(monkeypatch):
    nx = inspection_nx()
    first, second, _e, _f = shared_pair(nx.block(10, 10, 10))
    made = with_analysis(nx, displayed=False)
    bad = run(nx, "nx_create_surface_analysis", type="slope", faces=[first.ref])
    assert bad.error["code"] == "NX_WRONG_PART_CONTEXT", bad
    assert bad.mutation_outcome == "not_started" and made == []
    assert "nx_activate_part" in bad.error["hint"]
    monkeypatch.setattr(
        surface,
        "edge_continuity",
        lambda *a: {"gap": 0.0, "angle": 0.0, "curvature": 0.0, "samples": 9, "unresolved": 0},
    )
    ok = run(nx, "nx_check_face_continuity", faces=[first.ref, second.ref])
    assert ok.ok and "nx" not in ok.data and made == []  # no temporary analysis either


def test_made_analyses_are_remembered_for_deletion_before_close():
    nx = inspection_nx()
    top = nx.block(10, 10, 10).face((0, 0, 1))
    made = with_analysis(nx)
    run(nx, "nx_create_surface_analysis", type="radius", faces=[top.ref])
    assert analysis_objects._MADE[int(nx.part.Tag)] == made[0].committed


@pytest.mark.parametrize(
    ("args", "field"),
    [
        ({"type": "reflection"}, "/faces"),
        ({"type": "curvature_comb"}, "/curves"),
        ({"type": "curvature_comb", "faces": ["FACE"], "curves": ["EDGE"]}, "/faces"),
        ({"type": "reflection", "faces": ["FACE"], "curves": ["EDGE"]}, "/curves"),
        ({"type": "continuity", "faces": ["FACE"]}, "/faces"),
        ({"type": "continuity", "faces": ["FACE", "FACE2"], "angle": 120}, "/angle"),
        ({"type": "slope"}, "/faces"),
        ({"type": "distance", "faces": ["FACE"]}, "/plane"),
        ({"type": "slope", "faces": ["FACE"], "plane": "xy"}, "/plane"),
        ({"type": "distance", "faces": ["FACE"], "plane": "xy", "direction": "z"}, "/direction"),
        ({"type": "slope", "faces": ["FACE"], "direction": [0, 0, 0]}, "/direction"),
        ({"type": "distance", "faces": ["FACE"], "plane": "EDGE"}, "/plane"),
    ],
)
def test_display_arguments_are_refused_before_nx(args, field):
    nx = inspection_nx()
    first, second, edge, _f = shared_pair(nx.block(10, 10, 10))
    swap = {"FACE": first.ref, "FACE2": second.ref, "EDGE": edge.ref}
    args = {k: [swap.get(v, v) for v in val] if isinstance(val, list) else val
            for k, val in args.items()}  # fmt: skip
    made = with_analysis(nx)
    bad = run(nx, "nx_create_surface_analysis", **args)
    assert bad.error["field"] == field, bad
    assert made == [] and bad.mutation_outcome in ("not_applicable", "not_started")


def test_values_only_slope_makes_nothing_and_says_so():
    nx = inspection_nx()
    top = nx.block(10, 10, 10).face((0, 0, 1))
    made = with_analysis(nx, displayed=False)
    ok = run(nx, "nx_create_surface_analysis", type="slope", faces=[top.ref], display=False)
    assert ok.ok and ok.mutation_outcome == "not_applicable" and made == [], ok
    assert ok.data["name"] == "" and ok.data["values"]["max"] == pytest.approx(0)
    assert any(w["code"] == "NX_NO_EFFECT" for w in ok.warnings)


def test_delete_removes_analyses_by_name_with_their_threshold_expressions():
    nx = inspection_nx()
    first, second, _e, _f = shared_pair(nx.block(10, 10, 10))
    made = with_analysis(nx)
    before = [e.Name for e in nx.part.Expressions]
    cont = run(nx, "nx_create_surface_analysis", type="continuity", faces=[first.ref, second.ref])
    refl = run(nx, "nx_create_surface_analysis", type="reflection", faces=[first.ref])
    assert (
        cont.data["name"] == "NX_MCP_CONTINUITY_1" and len(nx.part.Expressions) == len(before) + 2
    )
    missing = run(nx, "nx_delete_surface_analysis", names=["NX_MCP_RADIUS_1"])
    assert missing.error["code"] == "NX_NOT_FOUND" and missing.error["field"] == "/names/0"
    assert missing.error["details"]["names"] == ["NX_MCP_CONTINUITY_1", "NX_MCP_REFLECTION_1"]
    gone = run(
        nx, "nx_delete_surface_analysis", names=["nx_mcp_continuity_1", "NX_MCP_CONTINUITY_1"]
    )
    assert gone.ok and gone.mutation_outcome == "committed", gone
    assert gone.data["deleted"] == ["NX_MCP_CONTINUITY_1"] and gone.data["objects"] == 1
    assert len(gone.data["expressions"]) == 2
    assert [e.Name for e in nx.part.Expressions] == before
    assert analysis_objects.names(nx_tx(nx), nx.part) == [refl.data["name"]]
    everything = run(nx, "nx_delete_surface_analysis")
    assert everything.data["deleted"] == ["NX_MCP_REFLECTION_1"], everything
    assert analysis_objects.names(nx_tx(nx), nx.part) == []
    nothing = run(nx, "nx_delete_surface_analysis")
    assert nothing.ok and nothing.mutation_outcome == "not_applicable" and len(made) == 2


def test_compensation_deletes_the_analysis_and_its_expressions():
    nx = inspection_nx()
    first, second, _e, _f = shared_pair(nx.block(10, 10, 10))
    with_analysis(nx)
    before = [e.Name for e in nx.part.Expressions]
    made = run(nx, "nx_create_surface_analysis", type="continuity", faces=[first.ref, second.ref])
    assert made.ok, made
    undo = run(nx, "nx_undo_operation", mode="compensate")
    assert undo.ok and undo.data["compensated"], undo
    assert undo.data["restored"] == [
        "surface analysis NX_MCP_CONTINUITY_1 deleted (the operation made it)"
    ]
    assert analysis_objects.names(nx_tx(nx), nx.part) == []
    assert [e.Name for e in nx.part.Expressions] == before


def test_compensation_is_refused_once_the_analysis_is_gone():
    nx = inspection_nx()
    top = nx.block(10, 10, 10).face((0, 0, 1))
    with_analysis(nx)
    made = run(nx, "nx_create_surface_analysis", type="radius", faces=[top.ref])
    run(nx, "nx_delete_surface_analysis", names=[made.data["name"]])
    undo = run(nx, "nx_undo_operation", operation=made.operation_id, mode="compensate")
    assert not undo.ok and "no longer exists" in undo.error["message"], undo


def nx_tx(nx):
    """The ``tx`` view kit.analysis_objects reads (session, part, uf)."""
    return NS(session=nx.session, part=nx.part, uf=nx.uf, nx=nx.nx)


def test_deleting_analyses_displays_their_part_as_creating_does():
    """Analysis objects belong to the displayed part: a delete in a part not displayed
    updated the displayed one (live 2606: the engineer's assembly, rolled back)."""
    from nx_mcp.core import catalogue

    spec = catalogue.load()["nx_delete_surface_analysis"]
    assert spec.switch_for({}, set()) == "display"
    assert spec.switch_for({"names": ["NX_MCP_RADIUS_1"]}, set()) == "display"


def test_creating_an_analysis_displays_its_part_unless_values_only():
    """Analysis display objects are made in the displayed part only: a background target
    is shown for them; display=false (values only) works in any loaded part."""
    from nx_mcp.core import catalogue

    spec = catalogue.load()["nx_create_surface_analysis"]
    assert spec.switch_for({}, set()) != "display"  # no services: predicates are not asked
    shown = spec.switch_for({"type": "slope"}, set(), services=object(), part=None)
    assert shown == "display"
    values = spec.switch_for({"type": "slope", "display": False}, set(), services=object())
    assert values != "display"
