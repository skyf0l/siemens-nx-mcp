import json

import pytest

from nx_mcp.core.catalogue import hooks
from nx_mcp.domains.assembly import exploded
from tests.kit import run
from tests.kit.objects import Body
from tests.unit.assembly.fakes import STATUS, assembly_nx, place

RZ90 = [[0.0, -1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]]
I3 = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]


def flat(m):
    return [v for row in m for v in row]


@pytest.fixture
def nx():
    nx = assembly_nx()
    nx.a = place(nx, nx.blk, "A")
    nx.b = place(nx, nx.blk, "B", (30, 0, 0))
    nx.sub = place(nx, nx.pin, "SUB")
    nx.n = nx.assembly.add(nx.blk, "N", ([0, 10, 0], I3), parent=nx.sub)
    nx.n.ref = nx.ref_of(nx.n, "component")
    return nx


def explosion(nx, name="E1", **options):
    ok = run(nx, "nx_create_explosion", part="asm", name=name, **options)
    assert ok.ok, ok
    return ok.data["explosion"]["id"]


def test_create_explosion_starts_at_assembled_poses(nx):
    ok = run(nx, "nx_create_explosion", part="asm", name="E1")
    view = nx.asm.ModelingViews.WorkView
    assert ok.ok and ok.data["component_count"] == 4
    assert [v["id"] for v in ok.data["views"]] == [nx.ref_of(view, "modeling_view")]
    rows = {r["id"]: r for r in ok.data["components"]}
    assert set(rows) == {nx.a.ref, nx.b.ref, nx.sub.ref, nx.n.ref}
    assert rows[nx.n.ref]["path"] == "SUB/N"
    assert "nx_edit_explosion" in ok.warnings[0]["message"]  # nothing is exploded yet
    dup = run(nx, "nx_create_explosion", part="asm", name="e1")
    assert dup.error["code"] == "NX_NAME_CONFLICT" and dup.mutation_outcome == "not_started"
    assert dup.error["details"]["existing"]["id"] == ok.data["explosion"]["id"]
    assert "nx_edit_explosion" in dup.error["hint"]
    spaced = run(nx, "nx_create_explosion", part="asm", name="E2 ")
    assert spaced.error["field"] == "/name"
    nx.session.Parts.Display = nx.blk
    other = run(nx, "nx_create_explosion", part="asm", name="E3")  # asm shown for the call
    assert other.ok and nx.session.Parts.Display is nx.blk, other


def test_create_explosion_with_initial_placements(nx):
    ok = run(nx, "nx_create_explosion", name="E1", placements=[
        {"component": nx.b.ref, "offset": [0, 0, 40]},
        {"component": nx.n.ref, "pose": {"translation": [0, 0, 100], "rotation": RZ90}},
    ])  # fmt: skip
    assert ok.ok and not ok.warnings, ok
    assert ok.data["moved_count"] == 2 and ok.data["component_count"] == 4
    rows = {r["component"]["id"]: r for r in ok.data["placed"]}
    assert rows[nx.b.ref]["translation"] == pytest.approx([30, 0, 40])
    assert rows[nx.b.ref]["assembled_translation"] == [30, 0, 0] and nx.b.t == [30, 0, 0]
    assert flat(rows[nx.n.ref]["rotation"]) == pytest.approx(flat(RZ90))
    assert nx.assembly.explosions[0].pose(nx.n)[0] == pytest.approx([0, 0, 100])


def test_create_explosion_refuses_bad_placements_before_creating(nx):
    nx.b.IsSuppressed = True
    cases = [
        ([{"component": nx.b.ref, "offset": [0, 0, 1]}], "/placements/0/component"),
        ([{"component": nx.a.ref, "offset": [0, 0, 1]}, {"component": nx.a.ref,
          "offset": [1, 0, 0]}], "/placements/1/component"),
        ([{"component": nx.a.ref}], "/placements/0"),
    ]  # fmt: skip
    for placements, field in cases:
        bad = run(nx, "nx_create_explosion", name="E1", placements=placements)
        assert bad.error["field"] == field and bad.mutation_outcome == "not_started", bad
    assert not nx.assembly.explosions
    api = nx.uf.Assem
    explode = api.ExplodeComponent
    api.ExplodeComponent = lambda e, c, m: explode(
        e, c, [r[:3] + [r[3] + 1] for r in m[:3]] + [m[3]]
    )
    drift = run(nx, "nx_create_explosion", name="E1",
                placements=[{"component": nx.a.ref, "offset": [0, 0, 5]}])  # fmt: skip
    assert drift.mutation_outcome == "rolled_back" and not nx.assembly.explosions


def test_edit_explosion_sets_absolute_nested_poses_and_keeps_assembled_ones(nx):
    ex = explosion(nx)
    ok = run(nx, "nx_edit_explosion", explosion=ex, placements=[
        {"component": nx.sub.ref, "pose": {"translation": [0, 0, 50]}},
        {"component": nx.n.ref, "pose": {"translation": [0, 0, 100], "rotation": RZ90}},
        {"component": nx.b.ref, "pose": {"translation": [60, 0, 0], "rotation": RZ90}},
    ])  # fmt: skip
    assert ok.ok, ok
    rows = {r["component"]["id"]: r for r in ok.data["components"]}
    assert rows[nx.n.ref]["translation"] == pytest.approx([0, 0, 100])
    assert flat(rows[nx.n.ref]["rotation"]) == pytest.approx(flat(RZ90))
    assert rows[nx.b.ref]["assembled_translation"] == [30, 0, 0] and nx.b.t == [30, 0, 0]
    assert ok.data["moved_count"] == 3
    # Resetting the subassembly drops only its own post-transform.
    reset = run(nx, "nx_edit_explosion", explosion=ex, reset_components=[nx.sub.ref])
    assert reset.ok, reset
    info = run(nx, "nx_get_explosion", explosion=ex, limit=10)
    got = {r["component"]["id"]: r for r in info.data["components"]}
    assert got[nx.sub.ref]["translation"] == [0, 0, 0]
    assert got[nx.n.ref]["translation"] == pytest.approx([0, 0, 50])
    again = run(nx, "nx_edit_explosion", explosion=ex, placements=[
        {"component": nx.b.ref, "pose": {"translation": [60, 0, 0], "rotation": RZ90}}])  # fmt: skip
    assert again.ok and again.data["moved_count"] == 0


def test_edit_explosion_offsets_move_from_the_unexploded_pose(nx):
    ex = explosion(nx)
    ok = run(nx, "nx_edit_explosion", explosion=ex, placements=[
        {"component": nx.n.ref, "offset": [5, 0, 0]},
        {"component": nx.sub.ref, "offset": [0, 0, 50]},
        {"component": nx.b.ref, "offset": [0, 0, 10]},
    ])  # fmt: skip
    assert ok.ok, ok
    rows = {r["component"]["id"]: r for r in ok.data["components"]}
    assert rows[nx.sub.ref]["translation"] == pytest.approx([0, 0, 50])
    # A nested component moves from where its exploded parent carries it.
    assert rows[nx.n.ref]["translation"] == pytest.approx([5, 10, 50])
    assert rows[nx.b.ref]["translation"] == pytest.approx([30, 0, 10])
    assert rows[nx.b.ref]["assembled_translation"] == [30, 0, 0] and ok.data["moved_count"] == 3
    # An offset is from the unexploded pose, not added to the current exploded one.
    again = run(nx, "nx_edit_explosion", explosion=ex, placements=[
        {"component": nx.b.ref, "offset": [0, 0, 10]}])  # fmt: skip
    assert again.ok and again.data["moved_count"] == 0
    back = run(nx, "nx_edit_explosion", explosion=ex, placements=[
        {"component": nx.b.ref, "offset": [0, 0, 0]}])  # fmt: skip
    assert back.data["components"][0]["translation"] == pytest.approx([30, 0, 0])


def test_edit_explosion_rejections_change_nothing(nx):
    ex = explosion(nx)
    nothing = run(nx, "nx_edit_explosion", explosion=ex)
    assert nothing.error["code"] == "NX_INVALID_ARGUMENT" and "offset" in nothing.error["hint"]
    both = run(nx, "nx_edit_explosion", explosion=ex, placements=[
        {"component": nx.a.ref, "offset": [0, 0, 1], "pose": {"translation": [0, 0, 1]}}])  # fmt: skip
    assert both.error["field"] == "/placements/0" and both.mutation_outcome == "not_started"
    neither = run(nx, "nx_edit_explosion", explosion=ex, placements=[{"component": nx.a.ref}])
    assert neither.error["field"] == "/placements/0"
    twice = run(nx, "nx_edit_explosion", explosion=ex, reset_components=[nx.a.ref],
                placements=[{"component": nx.a.ref, "pose": {"translation": [1, 0, 0]}}])  # fmt: skip
    assert twice.error["field"] == "/placements/0/component"
    nx.b.IsSuppressed = True
    hidden = run(nx, "nx_edit_explosion", explosion=ex, reset_components=[nx.b.ref])
    assert hidden.error["field"] == "/reset_components/0"
    skew = run(nx, "nx_edit_explosion", explosion=ex, placements=[
        {"component": nx.a.ref, "pose": {"translation": [1, 0, 0],
                                         "rotation": [[1, 0, 0], [0, 1, 0], [0, 0, -1]]}}])  # fmt: skip
    assert skew.error["field"] == "/placements/0/pose/rotation"
    assert all(not e.deltas for e in nx.assembly.explosions)


def test_explosion_readback_failure_rolls_back(nx):
    ex = explosion(nx)
    api = nx.uf.Assem
    explode = api.ExplodeComponent
    api.ExplodeComponent = lambda e, c, m: explode(
        e, c, [r[:3] + [r[3] + 1] for r in m[:3]] + [m[3]]
    )
    bad = run(nx, "nx_edit_explosion", explosion=ex, placements=[
        {"component": nx.a.ref, "pose": {"translation": [0, 0, 40]}}])  # fmt: skip
    assert bad.error["details"]["check"].startswith("placements[0]")
    assert bad.mutation_outcome == "rolled_back"
    assert not nx.assembly.explosions[0].deltas


def test_display_attaches_and_detaches_an_explosion(nx):
    ex = explosion(nx)
    view = nx.asm.ModelingViews.WorkView
    ok = run(nx, "nx_set_explosion_display", explosion=ex)
    assert ok.ok and nx.assembly.view_explosion[int(view.Tag)] == int(nx.assembly.explosions[0].Tag)
    assert ok.data["view_kind"] == "modeling_view" and nx.fitted
    listed = hooks("lister")["explosion"](nx.tx, None, None)
    assert listed[0][2]["details"]["views"] == [ok.data["view"]["id"]]
    assembled = run(nx, "nx_set_explosion_display", part="asm")
    assert assembled.ok and nx.assembly.view_explosion[int(view.Tag)] == 0
    both = run(nx, "nx_set_explosion_display", part="asm", drawing_view="v:1", model_view="mv:2")
    assert both.error["field"] == "/model_view"


def test_create_and_edit_show_the_explosion_in_the_work_view_unless_display_false(nx):
    view = nx.asm.ModelingViews.WorkView
    shown = run(nx, "nx_create_explosion", name="E1", placements=[
        {"component": nx.b.ref, "offset": [0, 0, 40]}])  # fmt: skip
    first = nx.assembly.explosions[0]
    assert shown.ok and nx.assembly.view_explosion[int(view.Tag)] == int(first.Tag), shown
    assert shown.data["views"][0]["kind"] == "modeling_view" and nx.fitted
    kept = run(nx, "nx_create_explosion", part="asm", name="E2", display=False)
    assert kept.ok and kept.data["views"] == []
    assert nx.assembly.view_explosion[int(view.Tag)] == int(first.Tag)  # still E1
    second = kept.data["explosion"]["id"]
    quiet = run(nx, "nx_edit_explosion", explosion=second, display=False,
                placements=[{"component": nx.a.ref, "offset": [0, 0, 5]}])  # fmt: skip
    assert quiet.ok and quiet.data["views"] == []
    edited = run(nx, "nx_edit_explosion", explosion=second,
                 placements=[{"component": nx.a.ref, "offset": [0, 0, 9]}])  # fmt: skip
    assert edited.ok and edited.data["views"][0]["kind"] == "modeling_view", edited
    assert nx.assembly.view_explosion[int(view.Tag)] == int(nx.assembly.explosions[1].Tag)
    # A broken read-back rolls the call back.
    nx.uf.Assem.SetViewExplosion = lambda tag, ex_tag: None
    bad = run(nx, "nx_edit_explosion", explosion=shown.data["explosion"]["id"],
              placements=[{"component": nx.a.ref, "offset": [0, 0, 1]}])  # fmt: skip
    assert bad.mutation_outcome == "rolled_back" and bad.error["details"]["check"] == "view"


def test_fit_false_shows_an_explosion_and_keeps_the_camera(nx):
    made = run(nx, "nx_create_explosion", name="E1", fit=False,
               placements=[{"component": nx.b.ref, "offset": [0, 0, 40]}])  # fmt: skip
    assert made.ok and made.data["views"] and not nx.fitted, made
    ex = made.data["explosion"]["id"]
    edited = run(nx, "nx_edit_explosion", explosion=ex,  # already shown: no fit
                 placements=[{"component": nx.a.ref, "offset": [0, 0, 5]}])  # fmt: skip
    run(nx, "nx_set_explosion_display", part="asm", fit=False)
    shown = run(nx, "nx_set_explosion_display", explosion=ex, fit=False)
    assert edited.ok and shown.ok and not nx.fitted
    run(nx, "nx_set_explosion_display", part="asm")
    assert nx.fitted  # the default still fits


def test_explosion_is_not_shown_while_a_drawing_sheet_is_open(nx):
    from types import SimpleNamespace as NS

    nx.asm.DrawingSheets = NS(CurrentDrawingSheet=object())
    ok = run(nx, "nx_create_explosion", part="asm", name="E1")
    assert ok.ok and ok.data["views"] == [] and not nx.assembly.view_explosion
    assert any("nx_set_explosion_display" in w["message"] for w in ok.warnings
               if w["code"] == "NX_NOTE")  # fmt: skip


def test_delete_refuses_an_explosion_in_use(nx):
    ex = explosion(nx)
    run(nx, "nx_set_explosion_display", explosion=ex)
    obj = nx.assembly.explosions[0]
    with pytest.raises(Exception) as error:
        hooks("deleter")["explosion"](nx.tx, [obj])
    assert error.value.code == "NX_IN_USE"
    run(nx, "nx_set_explosion_display", part="asm")
    hooks("deleter")["explosion"](nx.tx, [obj])
    assert not nx.assembly.explosions


def trace(nx, ex, start=0, end=0):
    e1 = nx.a.edge([0, 0, 10], [40, 0, 10])
    e2 = nx.b.edge([0, 0, 0], [0, 20, 0])
    return run(nx, "nx_create_explosion_trace", explosion=ex, start_edge=nx.ref_of(e1, "edge"),
               end_edge=nx.ref_of(e2, "edge"), start_percent=start, end_percent=end)  # fmt: skip


def test_trace_anchors_follow_explosion_edits(nx):
    ex = explosion(nx)
    ok = trace(nx, ex, 25, 100)
    assert ok.ok, ok
    assert ok.data["start"] == pytest.approx([10, 0, 10]) and ok.data["end"] == pytest.approx(
        [30, 20, 0]
    )
    line = nx.asm.Tracelines[0]
    records = json.loads(line.GetStringAttribute(exploded.TRACE_ATTRIBUTE))
    assert [r["percent"] for r in records] == [25, 100]
    moved = run(nx, "nx_edit_explosion", explosion=ex, placements=[
        {"component": nx.a.ref, "pose": {"translation": [0, 0, 40]}}])  # fmt: skip
    assert moved.ok
    assert exploded.endpoints(line)[0] == pytest.approx([10, 0, 50])
    edited = run(nx, "nx_edit_explosion_trace", trace=ok.data["trace"]["id"], start_percent=50,
                 end_offset=3)  # fmt: skip
    assert edited.ok and edited.data["start"] == pytest.approx([20, 0, 50])
    assert edited.data["end_offset"] == 3 and edited.data["start_percent"] == 50
    assert edited.data["trace"]["name"] == "TRACE1"  # NX would rename it
    assert edited.data["start_edge"] == ok.data["start_edge"]
    got = run(nx, "nx_get_explosion", explosion=ex)
    (row,) = got.data["traces"]
    assert row["trace"] == ok.data["trace"] and row["start"] == pytest.approx([20, 0, 50])
    assert (row["start_percent"], row["end_percent"], row["end_offset"]) == (50, 100, 3)
    assert row["start_edge"] == ok.data["start_edge"] and row["start_direction"] == [0, 0, 1]
    view = nx.asm.ModelingViews.WorkView
    assert got.data["model_views"] == [{**got.data["model_views"][0],
                                        "id": nx.ref_of(view, "modeling_view")}]  # fmt: skip


def test_trace_result_names_its_anchors(nx):
    ex = explosion(nx)
    first, second = trace(nx, ex, 25, 100), trace(nx, ex)
    assert first.ok and second.ok, second
    data = first.data
    assert [data["trace"]["name"], second.data["trace"]["name"]] == ["TRACE1", "TRACE2"]
    assert data["start_edge"]["kind"] == "edge" and data["end_edge"]["kind"] == "edge"
    assert data["start_edge"]["id"] != data["end_edge"]["id"]
    assert (data["start_percent"], data["end_percent"]) == (25, 100)
    assert data["start_direction"] == [0, 0, 1] and data["end_direction"] == [0, 0, 1]
    assert data["start_offset"] == 0 and data["end_offset"] == 0


def test_trace_rules(nx):
    ex = explosion(nx)
    own = nx.ref_of(nx.blk.Bodies[0] if nx.blk.Bodies else nx.a.face(), "face")
    bad = run(nx, "nx_create_explosion_trace", explosion=ex, start_edge=own, end_edge=own)
    assert bad.error["code"] == "NX_WRONG_KIND"
    nx.b.IsSuppressed = True
    hidden = trace(nx, ex)
    assert hidden.error["field"] == "/end_edge" and hidden.mutation_outcome == "not_started"
    nothing = run(nx, "nx_edit_explosion_trace", part="asm", trace="tl:999")
    assert nothing.error["code"] == "NX_INVALID_ARGUMENT"
    nx.b.IsSuppressed = False
    edge = nx.ref_of(nx.a.edge([0, 0, 10], [40, 0, 10]), "edge")
    same = run(nx, "nx_create_explosion_trace", explosion=ex, start_edge=edge, end_edge=edge)
    assert same.error["field"] == "/end_edge" and same.mutation_outcome == "not_started", same
    assert not nx.asm.Tracelines


def test_trace_edit_turns_legs_and_refuses_negative_offsets(nx):
    ex = explosion(nx)
    ok = trace(nx, ex)
    line = ok.data["trace"]["id"]
    turned = run(nx, "nx_edit_explosion_trace", trace=line, start_direction=[0, 0, -2],
                 end_direction=[1, 0, 0], start_offset="5 mm")  # fmt: skip
    assert turned.ok, turned
    assert turned.data["start_direction"] == [0, 0, -1]
    assert turned.data["end_direction"] == [1, 0, 0]
    assert turned.data["start_offset"] == 5
    negative = run(nx, "nx_edit_explosion_trace", trace=line, end_offset=-5)
    assert negative.error["field"] == "/end_offset" and negative.mutation_outcome == "not_started"
    zero = run(nx, "nx_edit_explosion_trace", trace=line, end_direction=[0, 0, 0])
    assert zero.error["field"] == "/end_direction"
    assert nx.asm.Tracelines[0].EndOffset == 0


def test_animation_renders_frames_and_restores_poses(nx, monkeypatch):
    from nx_mcp.kit import capture

    ex = explosion(nx, display=False)
    run(nx, "nx_edit_explosion", explosion=ex, display=False, placements=[
        {"component": nx.b.ref, "pose": {"translation": [30, 0, 60], "rotation": RZ90}}])  # fmt: skip
    trace(nx, ex)
    seen = []

    def render(tx, path, width, height, **_kw):
        b = nx.assembly.explosions[0].pose(nx.b)
        seen.append(b[0][2])
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 8 + width.to_bytes(4, "big")
                         + height.to_bytes(4, "big"))  # fmt: skip
        return width, height

    monkeypatch.setattr(capture, "studio_png", render)
    _solid(nx, nx.b)
    nx.regenerated.clear()
    ok = run(nx, "nx_export_explosion_animation", explosion=ex, path="out/e.html", frames=3,
             fps=2, width=320, height=240, fit=False)  # fmt: skip
    assert ok.ok, ok
    assert seen == pytest.approx([0, 30, 60])
    assert ok.data["frame_count"] == 3 and ok.data["path"] == "out/e.html"
    assert ok.data["trace_count"] == 1
    assert (nx.root / "out" / "e.html").read_text().count("data:image/png;base64,") == 3
    # one regeneration for the first frame and one on restoring, a cheap refresh between
    assert len(nx.regenerated) == 2 and len(nx.refreshed) == 2
    assert nx.assembly.explosions[0].pose(nx.b)[0] == pytest.approx([30, 0, 60])
    view = nx.asm.ModelingViews.WorkView
    assert nx.assembly.view_explosion.get(int(view.Tag), 0) == 0
    again = run(nx, "nx_export_explosion_animation", explosion=ex, path="out/e.html")
    assert again.error["code"] == "NX_ALREADY_EXISTS"


def _solid(nx, component):
    """A solid occurrence body of ``component`` (box in assembled coordinates)."""
    proto = Body("PROTO")
    component.Prototype.Bodies.append(proto)
    occ = Body("OCC", [component.t[0], component.t[1], component.t[2],
                       component.t[0] + 10, component.t[1] + 10, component.t[2] + 10])  # fmt: skip
    occ.IsOccurrence, occ.OwningComponent = True, component
    component.occurrences[int(proto.Tag)] = occ
    return occ


def test_animation_refuses_moved_components_without_solids(nx, monkeypatch):
    from nx_mcp.kit import capture

    ex = explosion(nx, display=False)
    run(nx, "nx_edit_explosion", explosion=ex, display=False, placements=[
        {"component": nx.b.ref, "pose": {"translation": [30, 0, 60]}}])  # fmt: skip
    monkeypatch.setattr(capture, "studio_png", lambda *a, **k: pytest.fail("rendered"))
    bad = run(nx, "nx_export_explosion_animation", explosion=ex, path="out/n.html", frames=2)
    assert bad.error["code"] == "NX_WRONG_GEOMETRY" and bad.error["field"] == "/explosion", bad
    assert "assembly cut" in bad.error["hint"] and bad.mutation_outcome == "not_started"


def test_animation_counts_the_solids_inside_a_moved_sub_assembly(nx, monkeypatch):
    from nx_mcp.kit import capture

    def render(tx, path, width, height, **_kw):
        path.write_bytes(b"png")
        return width, height

    monkeypatch.setattr(capture, "studio_png", render)
    ex = explosion(nx, display=False)
    run(nx, "nx_edit_explosion", explosion=ex, display=False, placements=[
        {"component": nx.sub.ref, "offset": [0, 0, 40]}])  # fmt: skip
    empty = run(nx, "nx_export_explosion_animation", explosion=ex, path="out/s.html", frames=2)
    assert empty.error["code"] == "NX_WRONG_GEOMETRY", empty  # no solid anywhere inside it
    _solid(nx, nx.n)  # SUB itself holds no body, its child N does and moves with it
    ok = run(nx, "nx_export_explosion_animation", explosion=ex, path="out/s.html", frames=2,
             fit=False)  # fmt: skip
    assert ok.ok and not ok.warnings, ok


def test_animation_fit_frames_the_assembled_and_exploded_states(nx, monkeypatch):
    from nx_mcp.domains.assembly import animation
    from nx_mcp.kit import capture

    ex = explosion(nx, display=False)
    run(nx, "nx_edit_explosion", explosion=ex, display=False, placements=[
        {"component": nx.b.ref, "pose": {"translation": [30, 0, 60]}}])  # fmt: skip
    _solid(nx, nx.b)
    front = [[1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [0.0, -1.0, 0.0]]  # right x, up z
    cams = [{"rotation": front, "origin": [0.0, 0.0, 0.0], "scale": 2.0}]
    calls = []

    def set_camera(tx, view, rotation, origin, scale):
        cams.append({"rotation": rotation, "origin": origin, "scale": scale})
        calls.append(scale)
        return cams[-1]

    def bounds(tx, objects, exact=False):
        boxes = [o.box for o in objects]
        return ([min(b[i] for b in boxes) for i in range(3)],
                [max(b[i + 3] for b in boxes) for i in range(3)])  # fmt: skip

    monkeypatch.setattr(animation.display, "camera", lambda tx, view: cams[-1])
    monkeypatch.setattr(animation.display, "set_camera", set_camera)
    monkeypatch.setattr(animation.display, "fit", lambda tx, view: {"bodies": 1})
    monkeypatch.setattr(animation.display, "shown_bodies",
                        lambda tx: [nx.b.occurrences[k] for k in nx.b.occurrences])  # fmt: skip
    monkeypatch.setattr(animation.measure, "bounds", bounds)

    def render(tx, path, width, height, **_kw):
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 8 + width.to_bytes(4, "big")
                         + height.to_bytes(4, "big"))  # fmt: skip
        return width, height

    monkeypatch.setattr(capture, "studio_png", render)
    ok = run(nx, "nx_export_explosion_animation", explosion=ex, path="out/fit.html", frames=2,
             hide_datums=False)  # fmt: skip
    assert ok.ok, ok
    # The assembled box spans 10 x 10 on screen; with the exploded one 10 x 70 (z 0..70):
    # the fitted scale 2 shrinks by 10/70 (and the margin), then the camera is put back.
    assert calls[0] == pytest.approx(2.0 * 10 / 70 * animation.FIT_MARGIN)
    assert cams[1]["origin"] == pytest.approx([-35.0, 35.0, -5.0])  # box centre [35, 5, 35]
    assert calls[-1] == 2.0 and cams[-1]["origin"] == [0.0, 0.0, 0.0]


def test_animation_failure_leaves_no_file_and_restores_the_view(nx, monkeypatch):
    from nx_mcp.kit import capture

    ex = explosion(nx, display=False)

    def fail(*_a, **_k):
        raise RuntimeError("render failed")

    monkeypatch.setattr(capture, "studio_png", fail)
    bad = run(nx, "nx_export_explosion_animation", explosion=ex, path="out/f.html", frames=2)
    assert not bad.ok and not (nx.root / "out" / "f.html").exists()
    view = nx.asm.ModelingViews.WorkView
    assert nx.assembly.view_explosion.get(int(view.Tag), 0) == 0


def test_update_assembly_solves_and_refreshes(nx):
    ok = run(nx, "nx_create_assembly_constraint", type="fix", component=nx.a.ref)
    ex = explosion(nx)
    trace(nx, ex)
    done = run(nx, "nx_update_assembly", part="asm")
    assert done.ok, done
    assert done.data["constraint_counts"] == {"total": 1, "solved": 1, "suppressed": 0}
    assert done.data["constraints"] == []
    assert len(done.data["traces"]) == 1 and done.data["documentation_complete"]
    nx.assembly.solver_status = STATUS.NotSolved
    bad = run(nx, "nx_update_assembly", part="asm")
    assert (
        bad.error["code"] == "NX_CONSTRAINT_UNSATISFIED" and bad.mutation_outcome == "rolled_back"
    )
    assert ok.ok


def test_reference_set_keeps_only_requested_members_when_nx_seeds_components(nx):
    """NX 2406 seeds a new assembly reference set with every component."""
    ok = run(nx, "nx_create_reference_set", name="ASMSET", objects=[nx.a.ref])
    assert ok.ok and ok.data["member_count"] == 1
    assert ok.data["members"][0]["id"] == nx.a.ref
    assert nx.asm.reference_sets[0].Name == "ASMSET"
    dup = run(nx, "nx_create_reference_set", name="asmset", objects=[nx.b.ref])
    assert dup.error["code"] == "NX_ALREADY_EXISTS" and dup.mutation_outcome == "not_started"
    builtin = run(nx, "nx_create_reference_set", name="Empty", objects=[nx.b.ref])
    assert builtin.error["field"] == "/name"
    nested = run(nx, "nx_create_reference_set", name="X", objects=[nx.n.ref])
    assert nested.ok  # a nested occurrence still belongs to the work part
    listed = hooks("lister")["reference_set"](nx.tx, None, None)
    assert [r[2]["details"]["member_count"] for r in listed] == [1, 1]


def test_replace_gives_an_existing_reference_set_exactly_the_new_members(nx):
    ok = run(nx, "nx_create_reference_set", name="ASMSET", objects=[nx.a.ref])
    assert ok.ok
    dup = run(nx, "nx_create_reference_set", name="asmset", objects=[nx.b.ref])
    assert dup.error["code"] == "NX_ALREADY_EXISTS" and "replace=true" in dup.error["hint"]
    again = run(nx, "nx_create_reference_set", name="asmset", objects=[nx.b.ref], replace=True)
    assert again.ok and again.data["member_count"] == 1, again
    assert again.data["members"][0]["id"] == nx.b.ref
    assert again.data["reference_set"]["name"] == "ASMSET"  # the existing set, not a new one
    assert [r.Name for r in nx.asm.reference_sets] == ["ASMSET"]
    fresh = run(nx, "nx_create_reference_set", name="NEW", objects=[nx.a.ref], replace=True)
    assert fresh.ok and fresh.data["member_count"] == 1  # nothing to replace: created


def _body(nx, component):
    """A body of ``component``'s part and its occurrence in the assembly."""
    from tests.kit.objects import Body

    proto = Body("BODY")
    proto.OwningPart, proto.IsOccurrence = component.Prototype, False
    component.Prototype.Bodies.append(proto)
    occ = Body("BODY")
    occ.OwningPart, occ.IsOccurrence = nx.asm, True
    occ.OwningComponent, occ.Prototype = component, proto
    component.occurrences[int(proto.Tag)] = occ
    return nx.ref_of(proto, "body"), nx.ref_of(occ, "body"), proto


def test_reference_set_in_a_component_part_restores_the_work_part(nx):
    proto_ref, occ_ref, proto = _body(nx, nx.b)
    proto2_ref, occ2_ref, proto2 = _body(nx, nx.a)  # a blk body shown by A (B's part too)
    parts = nx.session.Parts
    other = run(nx, "nx_create_reference_set", name="LIGHT", objects=[occ_ref, occ2_ref],
                component=nx.b.ref)  # fmt: skip
    assert other.error["code"] == "NX_WRONG_OWNER" and other.error["field"] == "/objects/1"
    ok = run(nx, "nx_create_reference_set", name="LIGHT", objects=[occ_ref, proto2_ref],
             component=nx.b.ref)  # fmt: skip
    assert ok.ok, ok
    rs = nx.blk.reference_sets[-1]
    assert rs.Name == "LIGHT" and rs.members == [proto, proto2] and rs.created_in_work is nx.blk
    assert [m["id"] for m in ok.data["members"]] == [proto_ref, proto2_ref]
    assert parts.Work is nx.asm and parts.WorkComponent is None
    assert parts.work_calls == [nx.b, None]
    assert nx.asm.reference_sets == []
    dup = run(nx, "nx_create_reference_set", name="solid", objects=[occ_ref], component=nx.b.ref)
    assert dup.error["code"] == "NX_ALREADY_EXISTS" and dup.mutation_outcome == "not_started"
    twice = run(nx, "nx_create_reference_set", name="X", objects=[occ_ref, proto_ref],
                component=nx.b.ref)  # fmt: skip
    assert twice.error["field"] == "/objects/1"
    comp = run(nx, "nx_create_reference_set", name="X", objects=[nx.a.ref], component=nx.b.ref)
    assert comp.error["code"] == "NX_UNSUPPORTED_OPTION"
    plain = run(nx, "nx_create_reference_set", name="X", objects=[occ_ref])
    assert plain.error["code"] == "NX_WRONG_OWNER" and "component=" in plain.error["hint"]


def test_reference_set_in_a_component_rolls_back_and_restores_on_failure(nx):
    _proto_ref, occ_ref, _proto = _body(nx, nx.b)
    create = nx.blk.CreateReferenceSet

    def lossy():
        rs = create()
        rs.members.clear()  # nothing seeded: the requested member must be added, and is lost
        rs.AddObjectsToReferenceSet = lambda objs: rs.members.clear()
        return rs

    nx.blk.CreateReferenceSet = lossy
    bad = run(nx, "nx_create_reference_set", name="LOSSY", objects=[occ_ref], component=nx.b.ref)
    assert bad.error["details"]["check"] == "members" and bad.mutation_outcome == "rolled_back"
    assert [r.Name for r in nx.blk.reference_sets] == ["SOLID"]
    assert nx.session.Parts.Work is nx.asm and nx.session.Parts.WorkComponent is None


def test_reference_set_membership_mismatch_rolls_back(nx):
    create = nx.asm.CreateReferenceSet

    def lossy():
        rs = create()
        rs.members.clear()  # nothing seeded: the requested member must be added, and is lost
        rs.AddObjectsToReferenceSet = lambda objs: rs.members.clear()
        return rs

    nx.asm.CreateReferenceSet = lossy
    bad = run(nx, "nx_create_reference_set", name="LOSSY", objects=[nx.a.ref])
    assert bad.error["details"]["check"] == "members" and bad.mutation_outcome == "rolled_back"


def test_component_and_trace_deleters_and_listers(nx):
    with pytest.raises(Exception) as error:
        hooks("deleter")["component"](nx.tx, [nx.n])
    assert error.value.code == "NX_WRONG_OWNER"
    hooks("deleter")["component"](nx.tx, [nx.b])
    assert nx.b in nx.assembly.deleted
    run(nx, "nx_create_assembly_constraint", type="fix", component=nx.a.ref)
    rows = hooks("lister")["assembly_constraint"](nx.tx, None, None)
    assert rows[0][2]["type"] == "fix" and rows[0][2]["details"]["components"] == [nx.a.ref]
    made = run(nx, "nx_create_component_pattern", component=nx.a.ref,
               layout={"linear": {"direction": [1, 0, 0], "count": 2, "spacing": 5}})  # fmt: skip
    assert made.ok
    patterns = hooks("lister")["component_pattern"](nx.tx, None, None)
    assert patterns[0][2]["type"] == "linear" and patterns[0][2]["details"]["count"] == 2


def test_get_explosion_defaults_to_the_shown_or_only_explosion(nx):
    none = run(nx, "nx_get_explosion", part="asm")
    assert none.error["code"] == "NX_NOT_FOUND" and none.error["field"] == "/explosion", none
    first = explosion(nx, "E1", display=False)
    only = run(nx, "nx_get_explosion", part="asm")
    assert only.ok and only.data["explosion"]["id"] == first, only
    second = explosion(nx, "E2")  # shown in the work view
    shown = run(nx, "nx_get_explosion", part="asm")
    assert shown.ok and shown.data["explosion"]["id"] == second, shown
    assert run(nx, "nx_set_explosion_display", part="asm").ok  # the assembled state: none shown
    several = run(nx, "nx_get_explosion", part="asm")
    assert several.error["code"] == "NX_INVALID_ARGUMENT", several
    assert several.mutation_outcome == "not_applicable"
    listed = [r["id"] for r in several.error["details"]["explosions"]]
    assert listed == [first, second] and "2 explosions" in several.error["message"]


def test_compensation_sets_an_explosion_edit_back(nx):
    ex = explosion(nx)
    run(nx, "nx_edit_explosion", explosion=ex, placements=[
        {"component": nx.b.ref, "offset": [0, 0, 10]}])  # fmt: skip
    moved = run(nx, "nx_edit_explosion", explosion=ex, placements=[
        {"component": nx.b.ref, "offset": [0, 0, 40]}], reset_components=[nx.a.ref])  # fmt: skip
    assert moved.ok, moved
    undo = run(nx, "nx_undo_operation", part="asm", mode="compensate")
    assert undo.ok and undo.data["compensated"], undo
    assert nx.assembly.explosions[0].pose(nx.b)[0] == pytest.approx([30, 0, 10])
    assert nx.assembly.explosions[0].pose(nx.a)[0] == pytest.approx([0, 0, 0])
    first = run(nx, "nx_edit_explosion", explosion=ex, placements=[
        {"component": nx.a.ref, "offset": [5, 0, 0]}])  # fmt: skip
    run(nx, "nx_edit_explosion", explosion=ex, placements=[
        {"component": nx.a.ref, "offset": [9, 0, 0]}])  # fmt: skip
    late = run(nx, "nx_undo_operation", part="asm", operation=first.operation_id,
               mode="compensate")  # fmt: skip
    assert late.error["code"] == "NX_DEPENDENCY_ORDER", late


def test_a_repeated_offset_says_nothing_moved_and_a_huge_one_is_refused(nx):
    ex = explosion(nx)
    place_b = [{"component": nx.b.ref, "offset": [0, 0, 10]}]
    assert run(nx, "nx_edit_explosion", explosion=ex, placements=place_b).ok
    again = run(nx, "nx_edit_explosion", explosion=ex, placements=place_b)
    assert again.ok and again.warnings[0]["code"] == "NX_NO_EFFECT", again
    huge = run(nx, "nx_edit_explosion", explosion=ex, placements=[
        {"component": nx.b.ref, "offset": [0, 0, 1e12]}])  # fmt: skip
    assert huge.error["field"] == "/placements/0/offset" and huge.mutation_outcome == "not_started"


def test_get_explosion_says_whether_the_work_view_shows_it(nx):
    shown = explosion(nx, "E1")
    hidden = explosion(nx, "E2", display=False)
    assert run(nx, "nx_get_explosion", part="asm", explosion=shown).data["shown"] is True
    assert run(nx, "nx_get_explosion", part="asm", explosion=hidden).data["shown"] is False


def test_compensation_sets_a_trace_edit_back(nx):
    ex = explosion(nx)
    made = trace(nx, ex, 25, 100)
    ref = made.data["trace"]["id"]
    edited = run(nx, "nx_edit_explosion_trace", trace=ref, start_percent=50, end_offset=3,
                 start_direction=[1, 0, 0])  # fmt: skip
    assert edited.ok and edited.changes["modified"][0]["id"] == ref, edited
    undo = run(nx, "nx_undo_operation", part="asm", mode="compensate")
    assert undo.ok and undo.data["compensated"], undo
    got = run(nx, "nx_get_explosion", explosion=ex).data["traces"][0]
    assert (got["start_percent"], got["end_offset"]) == (25, 0)
    assert got["start_direction"] == [0, 0, 1] and got["start"] == pytest.approx([10, 0, 10])


def test_pattern_constraint_and_reference_set_deleters(nx):
    made = run(nx, "nx_create_component_pattern", component=nx.a.ref,
               layout={"linear": {"direction": [1, 0, 0], "count": 2, "spacing": 5}})  # fmt: skip
    fix = run(nx, "nx_create_assembly_constraint", type="fix", component=nx.a.ref)
    assert made.ok and fix.ok
    pattern = nx.assembly.patterns[0]
    constraint = nx.assembly.positioner.Constraints[0]
    hooks("deleter")["component_pattern"](nx.tx, [pattern])
    hooks("deleter")["assembly_constraint"](nx.tx, [constraint])
    assert pattern in nx.assembly.deleted and constraint in nx.assembly.deleted
    removed = []
    nx.asm.DeleteReferenceSet = removed.append
    rs = type("RS", (), {"OwningPart": nx.asm, "Tag": 4242})()
    hooks("deleter")["reference_set"](nx.tx, [rs])
    assert removed == [rs]


def test_a_reference_set_in_the_engineers_part_is_refused(nx):
    from tests.kit.kernel import services

    _proto_ref, occ_ref, _proto = _body(nx, nx.b)
    kit = services(nx)
    key = kit.part_key(nx.b.Prototype)
    kit.foreign.add(key)
    kit.modified_flags = lambda: {key: True}
    before = len(nx.blk.reference_sets)
    bad = run(nx, "nx_create_reference_set", name="LIGHT", objects=[occ_ref], component=nx.b.ref)
    assert bad.error["code"] == "NX_PART_NOT_GRANTED" and bad.error["field"] == "/component", bad
    assert bad.mutation_outcome == "not_started" and len(nx.blk.reference_sets) == before
