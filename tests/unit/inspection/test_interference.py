"""nx_check_interference and nx_export_inspection_report on the fake kit."""

import contextlib
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from nx_mcp.core.errors import NXError
from nx_mcp.kit import capture
from tests.kit import run
from tests.kit.kernel import services
from tests.unit.inspection.fakes import assembly, inspection_nx


def _asm(nx):
    return assembly(
        nx,
        ("A", [0, 0, 0, 10, 10, 10]),
        ("B", [15, 0, 0, 25, 10, 10]),  # 5 from A
        ("C", [5, 5, 5, 15, 15, 15]),  # overlaps A by 125
        ("D", [10, 0, 0, 12, 10, 10]),  # touches A
    )


@pytest.mark.parametrize("tool", ["nx_check_interference", "nx_measure_bounds", "nx_measure_mass"])
def test_whole_assembly_needs_complete_prototypes_but_selection_can_be_local(tool):
    nx = inspection_nx()
    a, b, c, _ = _asm(nx)
    c.Prototype.IsFullyLoaded = False
    bad = run(nx, tool)
    assert bad.error["code"] == "NX_NOT_LOADED"
    assert bad.error["details"]["components"] == ["C"]
    refs = "objects" if tool == "nx_check_interference" else "bodies"
    local = {refs: [nx.ref_of(a, "component"), nx.ref_of(b, "component")]}
    assert run(nx, tool, **local).ok
    assert run(nx, tool, **{refs: [nx.ref_of(c, "component")]}).error["code"] == "NX_NOT_LOADED"
    if tool == "nx_check_interference":
        assert run(nx, tool, **local, against_rest=True).error["code"] == "NX_NOT_LOADED"
    c.IsSuppressed = True
    assert run(nx, tool).ok


def test_assembly_pairs_classified_with_overlap_volume_and_rollback():
    nx = inspection_nx()
    _asm(nx)
    bodies_before = list(nx.part.Bodies)
    ok = run(nx, "nx_check_interference")
    assert ok.ok and ok.mutation_outcome == "not_applicable", ok
    data = ok.data
    assert data["pair_count"] == 6 and data["bodies"] == 4
    counts = data["counts"]
    assert counts["penetration"] == 2 and counts["contact"] == 2
    hit = next(p for p in data["pairs"] if p["classification"] == "penetration")
    assert hit["overlap_volume"] == pytest.approx(125) and hit["distance"] == 0
    assert data["skipped_pairs"] + data["checked_pairs"] == 6
    assert list(nx.part.Bodies) == bodies_before and nx.undo_marks == []


def _scratch_marks(monkeypatch, nx) -> list:
    """The scratch undo marks a call sets (the kit's ``set_mark`` counted)."""
    kit = services(nx)
    marks: list = []
    original = kit.set_mark

    def counted(name, visible=True):
        if name == "NX MCP: scratch":
            marks.append(name)
        return original(name, visible=visible)

    monkeypatch.setattr(kit, "set_mark", counted)
    return marks


def test_every_touching_pair_shares_one_scratch(monkeypatch):
    nx = inspection_nx()
    _asm(nx)
    bodies_before = list(nx.part.Bodies)
    marks = _scratch_marks(monkeypatch, nx)
    ok = run(nx, "nx_check_interference")
    counts = ok.data["counts"]
    assert counts["penetration"] + counts["contact"] == 4 and nx.interference_checks == 4
    assert marks == ["NX MCP: scratch"]  # one for the call, not one per touching pair
    assert list(nx.part.Bodies) == bodies_before and nx.undo_marks == []
    seconds = ok.data["seconds"]
    assert set(seconds) == {"boxes", "distance", "overlap", "scratch"}
    assert all(v >= 0 for v in seconds.values())


def test_scratch_rolls_back_every_scratch_pairs_pairs(monkeypatch):
    from nx_mcp.domains.inspection import interference

    nx = inspection_nx()
    _asm(nx)
    bodies_before = list(nx.part.Bodies)
    marks = _scratch_marks(monkeypatch, nx)
    monkeypatch.setattr(interference, "SCRATCH_PAIRS", 3)
    ok = run(nx, "nx_check_interference")
    assert ok.ok and nx.interference_checks == 4
    assert marks == ["NX MCP: scratch"] * 2  # 3 pairs, then the last one
    assert list(nx.part.Bodies) == bodies_before and nx.undo_marks == []


def test_checks_adding_marks_never_evict_the_scratch_mark(monkeypatch):
    """NX keeps ~180 undo marks and the checks add their own: a scratch kept open over
    hundreds of touching pairs lost its mark ("Undo mark is missing", a large assembly)."""
    from nx_mcp.domains.inspection import interference
    from tests.unit.inspection import fakes

    nx = inspection_nx()
    _asm(nx)
    bodies_before = list(nx.part.Bodies)
    real = fakes.Interference.PerformCheck

    def marking(self):
        for _ in range(3):
            self.nx.session.SetUndoMark(0, "Simple Interference")
        return real(self)

    monkeypatch.setattr(fakes.Interference, "PerformCheck", marking)
    nx.session.mark_cap = 8  # 4 touching pairs x 3 marks evict a scratch kept open
    monkeypatch.setattr(interference, "SCRATCH_PAIRS", 2)
    ok = run(nx, "nx_check_interference")
    assert ok.ok, ok.error
    assert list(nx.part.Bodies) == bodies_before


def test_no_touching_pair_opens_no_scratch(monkeypatch):
    nx = inspection_nx()
    a, b, _c, _d = _asm(nx)
    marks = _scratch_marks(monkeypatch, nx)
    refs = [nx.ref_of(x, "component") for x in (a, b)]
    ok = run(nx, "nx_check_interference", objects=refs, clearance=6)
    assert ok.data["counts"]["below_clearance"] == 1 and marks == []
    assert ok.data["seconds"]["scratch"] == 0 and ok.data["seconds"]["overlap"] == 0


def test_a_failing_pair_rolls_back_the_bodies_of_earlier_pairs(monkeypatch):
    nx = inspection_nx()
    _asm(nx)
    bodies_before = list(nx.part.Bodies)
    from tests.unit.inspection import fakes

    real = fakes.Interference.PerformCheck
    calls = []

    def second_fails(self):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("PerformCheck exploded")
        return real(self)

    monkeypatch.setattr(fakes.Interference, "PerformCheck", second_fails)
    bad = run(nx, "nx_check_interference")
    assert bad.error["code"] == "NX_ERROR" and "exploded" in bad.error["message"]
    assert list(nx.part.Bodies) == bodies_before and nx.undo_marks == []


def test_clearance_flags_close_pairs_and_contact_can_be_hidden():
    nx = inspection_nx()
    a, b, _c, _d = _asm(nx)
    refs = [nx.ref_of(x, "component") for x in (a, b)]
    near = run(nx, "nx_check_interference", objects=refs, clearance=6)
    assert near.data["counts"]["below_clearance"] == 1 and near.data["pairs"][0]["distance"] == 5
    far = run(nx, "nx_check_interference", objects=refs, clearance=1)
    assert far.data["pairs"] == [] and far.data["skipped_pairs"] == 1
    assert far.data["checked_pairs"] == 0 and far.data["counts"]["clear"] == 0
    assert far.data["counts"]["skipped"] == 1 and "cannot touch" in far.data["skipped_reason"]
    listed = run(nx, "nx_check_interference", objects=refs, include_clear=True)
    assert listed.data["pairs"][0]["classification"] == "clear"
    hidden = run(nx, "nx_check_interference", include_contact=False)
    assert all(p["classification"] != "contact" for p in hidden.data["pairs"])
    assert hidden.data["counts"]["contact"] == 2


def test_max_pairs_counts_only_native_checks():
    nx = inspection_nx()
    _asm(nx)
    refused = run(nx, "nx_check_interference", max_pairs=1)
    assert refused.error["code"] == "NX_TOO_MANY_OBJECTS" and refused.error["field"] == "/max_pairs"
    assert refused.error["details"]["native_pairs"] == 4
    assert getattr(nx, "interference_checks", 0) == 0
    bad = run(nx, "nx_check_interference", max_pairs=10001)
    assert bad.error["category"] == "invalid_argument"
    negative = run(nx, "nx_check_interference", clearance=-1)
    assert negative.error["field"] == "/clearance"


def test_same_body_twice_is_invalid():
    nx = inspection_nx()
    body = nx.block(1, 1, 1)
    bad = run(nx, "nx_check_interference", objects=[body.ref, body.ref])
    assert bad.error["code"] == "NX_INVALID_ARGUMENT" and bad.error["field"] == "/objects"


def test_failed_rollback_keeps_the_original_error(monkeypatch):
    nx = inspection_nx()
    a = nx.block(10, 10, 10)
    b = nx.block(10, 10, 10, origin=(5, 0, 0))

    def broken(*_args):
        raise RuntimeError("PerformCheck exploded")

    from tests.unit.inspection import fakes

    monkeypatch.setattr(fakes.Interference, "PerformCheck", broken)
    kit = services(nx)
    monkeypatch.setattr(kit, "undo_to", lambda mark: (_ for _ in ()).throw(RuntimeError("no undo")))
    bad = run(nx, "nx_check_interference", objects=[a.ref, b.ref])
    assert bad.error["code"] == "NX_ROLLBACK_FAILED" and bad.mutation_outcome == "partial"
    original = bad.error["details"]["original_error"]
    assert original["code"] == "NX_ERROR" and "exploded" in original["message"]


def test_report_zip_has_manifest_captures_and_restores_view(monkeypatch, tmp_path):
    nx = inspection_nx()
    _asm(nx)
    shots = []

    def fake_png(tx, path, width, height, **_):
        Path(path).write_bytes(b"\x89PNG fake " + Path(path).name.encode())
        shots.append((Path(path).name, nx.camera.get("scale")))
        return width, height

    monkeypatch.setattr(capture, "studio_png", fake_png)
    nx.camera["scale"] = 3.0
    root = services(nx).root
    ok = run(
        nx, "nx_export_inspection_report", path=str(root / "reports" / "r.zip"),
        section_planes=[{"origin": [5, 5, 5], "normal": [0, 0, 1]}],
    )  # fmt: skip
    assert ok.ok, ok
    data = ok.data
    assert data["path"] == "reports/r.zip" and data["captures"] == 6
    names = [s[0] for s in shots]
    assert names == ["overview.png", *[f"pair-{i}.png" for i in range(1, 5)], "section-1.png"]
    assert nx.part.DynamicSections == []
    with zipfile.ZipFile(root / "reports" / "r.zip") as archive:
        listed = set(archive.namelist())
        manifest = json.loads(archive.read("manifest.json"))
        report = json.loads(archive.read("report.json"))
    assert {"report.json", "index.html", "manifest.json", "overview.png"} <= listed
    import hashlib

    with zipfile.ZipFile(root / "reports" / "r.zip") as archive:
        for name, digest in manifest.items():
            assert hashlib.sha256(archive.read(name)).hexdigest() == digest
    assert report["interference"]["counts"]["penetration"] == 2 and report["units"] == "mm"
    assert nx.camera["scale"] == 3.0 and nx.highlighted == []
    assert not any(getattr(b, "highlighted", False) for b in nx.objects.values())
    assert all(not b.IsBlanked for b in nx.part.Bodies)
    exists = run(nx, "nx_export_inspection_report", path=str(root / "reports" / "r.zip"))
    assert exists.error["category"] in ("already_exists", "invalid_argument")


def test_report_argument_rules_change_nothing(monkeypatch):
    nx = inspection_nx()
    _asm(nx)
    kit = services(nx)
    root = kit.root

    @contextlib.contextmanager
    def touched():  # live NX: the handler's first NXOpen call marks the call touched
        yield SimpleNamespace(touched=True)

    monkeypatch.setattr(kit, "observe", touched)
    planes = run(
        nx, "nx_export_inspection_report", path=str(root / "x.zip"), capture=False,
        section_planes=[{"origin": [0, 0, 0], "normal": [0, 0, 1]}],
    )  # fmt: skip
    assert planes.error["field"] == "/section_planes" and planes.mutation_outcome == "not_started"
    txt = run(nx, "nx_export_inspection_report", path=str(root / "x.txt"))
    assert txt.error["category"] in ("invalid_argument", "unsupported", "path_rejected")
    zero = run(
        nx, "nx_export_inspection_report", path=str(root / "y.zip"),
        section_planes=[{"origin": [0, 0, 0], "normal": [0, 0, 0]}],
    )  # fmt: skip
    assert zero.error["field"] == "/section_planes/0/normal"
    assert zero.mutation_outcome == "not_started"
    negative = run(nx, "nx_export_inspection_report", path=str(root / "y.zip"), clearance=-1)
    assert negative.error["field"] == "/clearance" and negative.mutation_outcome == "not_started"
    assert not (root / "x.zip").exists() and not (root / "y.zip").exists()
    one = nx.block(1, 1, 1)  # live: one body was reported rolled_back
    single = run(nx, "nx_export_inspection_report", path=str(root / "z.zip"),
                 objects=[one.ref, one.ref])  # fmt: skip
    assert single.error["field"] == "/objects" and single.mutation_outcome == "not_started"


def test_report_without_capture(monkeypatch):
    nx = inspection_nx()
    _asm(nx)
    monkeypatch.setattr(
        capture, "studio_png", lambda *a, **k: (_ for _ in ()).throw(NXError("NX_ERROR", "no"))
    )
    root = services(nx).root
    ok = run(nx, "nx_export_inspection_report", path=str(root / "plain.zip"), capture=False)
    assert ok.ok and ok.data["captures"] == 0, ok
    assert ok.data["files"] == ["report.json", "index.html", "manifest.json"]


def _sheet(nx, box):
    body = nx.block(box[3] - box[0], box[4] - box[1], box[5] - box[2], origin=tuple(box[:3]))
    body.IsSolidBody = False
    return body


def test_whole_model_check_skips_sheet_bodies_and_lists_them():
    nx = inspection_nx()
    nx.block(10, 10, 10)
    nx.block(10, 10, 10, origin=(5, 0, 0))
    sheet = _sheet(nx, [0, 0, 0, 10, 10, 10])
    ok = run(nx, "nx_check_interference")
    assert ok.ok, ok
    assert ok.data["bodies"] == 2 and ok.data["pair_count"] == 1
    assert [r["id"] for r in ok.data["skipped_sheet_bodies"]] == [sheet.ref]
    hit = ok.data["pairs"][0]
    assert hit["classification"] == "penetration" and hit["overlap_volume"] == pytest.approx(500)
    assert hit["overlap_box"] == {"min": [5, 0, 0], "max": [10, 10, 10]}


def test_a_sheet_object_is_named_in_the_error():
    nx = inspection_nx()
    solid = nx.block(10, 10, 10)
    sheet = _sheet(nx, [20, 0, 0, 30, 10, 10])
    bad = run(nx, "nx_check_interference", objects=[solid.ref, sheet.ref])
    assert bad.error["code"] == "NX_WRONG_GEOMETRY" and bad.error["field"] == "/objects/1"
    assert sheet.ref in bad.error["message"]
    assert bad.error["details"]["sheet_bodies"][0]["id"] == sheet.ref


def test_only_sheet_bodies_is_wrong_geometry():
    nx = inspection_nx()
    _sheet(nx, [0, 0, 0, 10, 10, 10])
    _sheet(nx, [20, 0, 0, 30, 10, 10])
    bad = run(nx, "nx_check_interference")
    assert bad.error["code"] == "NX_WRONG_GEOMETRY" and "2 sheet" in bad.error["message"]
    assert len(bad.error["details"]["sheet_bodies"]) == 2


def test_report_on_a_model_with_sheets_checks_the_solids(monkeypatch):
    nx = inspection_nx()
    nx.block(10, 10, 10)
    nx.block(10, 10, 10, origin=(5, 0, 0))
    _sheet(nx, [0, 0, 0, 10, 10, 10])
    root = services(nx).root
    ok = run(nx, "nx_export_inspection_report", path=str(root / "s.zip"), capture=False)
    assert ok.ok, ok
    assert ok.data["counts"]["penetration"] == 1
    with zipfile.ZipFile(root / "s.zip") as archive:
        report = json.loads(archive.read("report.json"))
    assert len(report["interference"]["skipped_sheet_bodies"]) == 1


def test_an_interference_without_volume_is_contact(monkeypatch):
    """Faces lying on each other: NX reports an interference whose bodies have no volume
    (or none at all); that is contact, not penetration."""
    from tests.unit.inspection import fakes

    nx = inspection_nx()
    a, b = assembly(nx, ("A", [0, 0, 0, 10, 10, 10]), ("B", [10, 0, 0, 20, 10, 10]))
    refs = [nx.ref_of(x, "component") for x in (a, b)]

    def coincident(self):  # a face-thin interference body of zero volume
        body = fakes.Body("INTERFERENCE", [10, 0, 0, 10, 10, 10])
        body.volume = 0.0
        body.OwningPart, body.IsOccurrence = self.nx.part, False
        self.nx.remember(body)
        self.nx.part.Bodies.append(body)
        self.results.append(body)
        return 1

    monkeypatch.setattr(fakes.Interference, "PerformCheck", coincident)
    ok = run(nx, "nx_check_interference", objects=refs)
    assert ok.ok and ok.data["counts"]["contact"] == 1, ok
    assert ok.data["counts"]["penetration"] == 0
    (pair,) = ok.data["pairs"]
    assert pair["classification"] == "contact" and "overlap_volume" not in pair
    monkeypatch.setattr(fakes.Interference, "PerformCheck", lambda self: 1)  # no bodies
    none = run(nx, "nx_check_interference", objects=refs)
    assert none.data["counts"] == {**ok.data["counts"]}
    assert none.data["pairs"][0]["classification"] == "contact"


def test_report_repeats_its_pair_table_and_takes_include_clear(monkeypatch):
    nx = inspection_nx()
    nx.block(10, 10, 10)
    nx.block(10, 10, 10, origin=(5, 0, 0))  # overlaps the first
    nx.block(10, 10, 10, origin=(40, 0, 0))  # 30 and 25 away: clear
    root = services(nx).root
    plain = run(nx, "nx_export_inspection_report", path=str(root / "a.zip"), capture=False,
                clearance=1)  # fmt: skip
    assert plain.ok, plain
    assert [p["classification"] for p in plain.data["pairs"]] == ["penetration"]
    assert plain.data["counts"]["skipped"] == 2
    assert "include_clear=true" in plain.data["skipped_reason"]
    every = run(nx, "nx_export_inspection_report", path=str(root / "b.zip"), capture=False,
                clearance=1, include_clear=True)  # fmt: skip
    assert every.ok and "skipped_reason" not in every.data, every
    kinds = sorted(p["classification"] for p in every.data["pairs"])
    assert kinds == ["clear", "clear", "penetration"] and every.data["counts"]["clear"] == 2
    with zipfile.ZipFile(root / "b.zip") as archive:
        report = json.loads(archive.read("report.json"))
    assert report["interference"]["pairs"] == every.data["pairs"]


def test_isolated_bodies_are_the_ones_touching_nothing():
    nx = inspection_nx()
    *_rest, far = assembly(
        nx,
        ("A", [0, 0, 0, 10, 10, 10]),
        ("C", [5, 5, 5, 15, 15, 15]),  # overlaps A
        ("E", [100, 0, 0, 110, 10, 10]),  # floats
    )
    ok = run(nx, "nx_check_interference")
    assert ok.ok, ok
    assert ok.data["isolated_count"] == 1
    assert (
        ok.data["isolated"][0]["id"] == run(nx, "nx_check_interference").data["isolated"][0]["id"]
    )
    touching = run(nx, "nx_check_interference", objects=[nx.ref_of(c, "component") for c in _rest])
    assert "isolated" not in touching.data  # A and C touch each other


def test_against_rest_checks_the_objects_against_everything_else_only():
    """After changing a few parts: the changed ones against each other and the rest,
    never the unchanged rest among itself (A-B, A-D, B-D are not checked)."""
    nx = inspection_nx()
    a, b, c, d = _asm(nx)
    ok = run(nx, "nx_check_interference", objects=[nx.ref_of(c, "component")], against_rest=True)
    assert ok.ok, ok
    assert ok.data["pair_count"] == 3 and ok.data["bodies"] == 4  # C-A, C-B, C-D
    assert ok.data["counts"]["penetration"] == 2  # C overlaps A and D
    assert "isolated" not in ok.data  # C touches A; untouched rest is not "isolated"
    two = run(nx, "nx_check_interference", against_rest=True,
              objects=[nx.ref_of(x, "component") for x in (b, c)])  # fmt: skip
    assert two.data["pair_count"] == 5  # B-C, then B and C against A and D
    bad = run(nx, "nx_check_interference", against_rest=True)
    assert bad.error["field"] == "/against_rest" and bad.error["code"] == "NX_INVALID_ARGUMENT"


def _multibody(nx):
    from tests.unit.inspection.fakes import Body, Component

    root = nx.part.ComponentAssembly.RootComponent
    sub = Component("SUB", [Body("P", [0, 0, 0, 10, 10, 10]), Body("Q", [5, 0, 0, 15, 10, 10])],
                    parent=root)  # fmt: skip
    for occurrence in sub.occurrences.values():
        occurrence.OwningPart = nx.part
        nx.remember(occurrence)
    nx.remember(sub)
    return nx.ref_of(sub, "component")


def test_one_object_is_checked_inside_itself():
    nx = inspection_nx()
    (a,) = assembly(nx, ("A", [0, 0, 0, 10, 10, 10]))
    ok = run(nx, "nx_check_interference", objects=[_multibody(nx)])
    assert ok.ok and ok.data["pair_count"] == 1, ok
    assert ok.data["counts"]["penetration"] == 1
    assert ok.data["excluded_internal_pairs"] == 0
    lone = run(nx, "nx_check_interference", objects=[nx.ref_of(a, "component")])
    assert lone.error["code"] == "NX_INVALID_ARGUMENT" and "one solid body" in lone.error["message"]


@pytest.mark.parametrize("rest", [False, True])
def test_internal_pairs_are_distinct_from_skips_and_can_be_included(rest):
    nx = inspection_nx()
    (far,) = assembly(nx, ("FAR", [30, 0, 0, 40, 10, 10]))
    refs = [_multibody(nx)]
    if not rest:
        refs.append(nx.ref_of(far, "component"))
    args = {"objects": refs, "against_rest": rest}
    cross = run(nx, "nx_check_interference", **args)
    assert cross.ok, cross
    assert cross.data["pair_count"] == cross.data["skipped_pairs"] == 2
    assert cross.data["excluded_internal_pairs"] == 1
    assert cross.data["counts"]["penetration"] == 0
    full = run(nx, "nx_check_interference", include_internal=True, **args)
    assert full.ok, full
    assert full.data["pair_count"] == 3
    assert full.data["skipped_pairs"] == 2
    assert full.data["excluded_internal_pairs"] == 0
    assert full.data["counts"]["penetration"] == 1
    assert full.data["pairs"][0]["overlap_volume"] == pytest.approx(500)


def test_only_internal_pairs_gives_actionable_error():
    nx = inspection_nx()
    assembly(nx)
    args = {"objects": [_multibody(nx)], "against_rest": True}
    bad = run(nx, "nx_check_interference", **args)
    assert bad.error["field"] == "/against_rest"
    assert bad.error["details"]["excluded_internal_pairs"] == 1
    assert "include_internal" in bad.error["hint"]
    ok = run(nx, "nx_check_interference", **args, include_internal=True)
    assert ok.ok and ok.data["pair_count"] == 1, ok


def test_overlapping_selections_cover_each_pair_at_most_once():
    nx = inspection_nx()
    assembly(nx)
    sub = _multibody(nx)
    for include in (False, True):
        ok = run(nx, "nx_check_interference", objects=[sub, sub], include_internal=include)
        assert ok.ok, ok
        assert ok.data["excluded_internal_pairs"] == 0
        assert ok.data["pair_count"] == ok.data["counts"]["penetration"] == 1


def test_large_change_set_streams_pairs_and_excludes_only_selected_internals():
    from nx_mcp.domains.inspection.interference import _selected_pairs

    # 64 changed components, 73 bodies, including a two-body part and a nine-body part.
    found = list(range(73))
    groups = [[i] for i in range(62)] + [found[62:64], found[64:]]
    pairs, excluded = _selected_pairs(found, groups)
    assert iter(pairs) is pairs
    assert excluded == 1 + 36
    assert sum(1 for _ in pairs) + len(found) * (3059 - len(found)) == 220569


def test_report_includes_the_internal_pair_scope():
    nx = inspection_nx()
    (far,) = assembly(nx, ("FAR", [30, 0, 0, 40, 10, 10]))
    refs = [_multibody(nx), nx.ref_of(far, "component")]
    for include in (False, True):
        path = services(nx).root / f"changed-{include}.zip"
        ok = run(nx, "nx_export_inspection_report", objects=refs, path=str(path),
                 include_internal=include, capture=False)  # fmt: skip
        assert ok.ok, ok
        assert ok.data["excluded_internal_pairs"] == int(not include)
        assert ok.data["counts"]["penetration"] == int(include)
        with zipfile.ZipFile(path) as archive:
            report = json.loads(archive.read("report.json"))
            assert report["interference"]["excluded_internal_pairs"] == int(not include)
            assert (
                b"Pairs inside selected objects left out: 1" in archive.read("index.html")
            ) != include


def test_missing_pair_fails_before_any_native_check(monkeypatch):
    from nx_mcp.domains.inspection import interference

    nx = inspection_nx()
    _asm(nx)
    monkeypatch.setattr(interference, "_selected_pairs", lambda found, groups: ([], 0))
    bad = run(nx, "nx_check_interference")
    assert bad.error["code"] == "NX_INCOMPLETE_RESULT"
    assert bad.error["details"]["expected_with_internal"] == 6
    assert getattr(nx, "interference_checks", 0) == 0


def test_a_pair_nx_cannot_classify_is_listed_and_the_rest_still_count(monkeypatch):
    from tests.unit.inspection import fakes

    nx = inspection_nx()
    _asm(nx)
    real = fakes.Interference.PerformCheck
    calls = []

    def second_unknown(self):
        calls.append(1)
        return 0 if len(calls) == 2 else real(self)  # none of NX's three classes

    monkeypatch.setattr(fakes.Interference, "PerformCheck", second_unknown)
    ok = run(nx, "nx_check_interference", include_contact=False)
    assert ok.ok, ok.error
    counts = ok.data["counts"]
    assert counts["unclassified"] == 1 and counts["penetration"] + counts["contact"] == 3
    listed = [p for p in ok.data["pairs"] if p["classification"] == "unclassified"]
    assert len(listed) == 1  # listed although contact pairs are hidden
    assert any(w["code"] == "NX_UNVERIFIED" and "unclassified" in w["message"]
               for w in ok.warnings)  # fmt: skip


def test_component_body_rows_carry_the_component_path():
    """The anchor names NX's instances (ASSY,SUB 2), not the components: rows say the
    path nx_list_components gives, so a body is matched to its component."""
    nx = inspection_nx()
    _asm(nx)
    ok = run(nx, "nx_check_interference")
    rows = [o for p in ok.data["pairs"] for o in p["objects"]]
    assert rows and {r.get("path") for r in rows} <= {"A", "B", "C", "D"}
    assert {r["path"] for r in rows} >= {"A", "C"}


def test_an_identical_relation_copies_the_checked_pair_and_carries_its_points(monkeypatch):
    """Two occurrences of prototypes P and Q at the same relative pose (the other side):
    one native check; the copy's closest points follow its own pose. A moved relation, a
    pair given the other way round and penetration keep their own handling."""
    from types import SimpleNamespace as NS

    from nx_mcp.domains.inspection import interference as itf

    rz90 = [[0.0, -1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]]
    i3 = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
    poses = {}

    def body(tag, proto, pose):
        owner = NS(Tag=tag + 1000)
        poses[owner.Tag] = pose
        return NS(Tag=tag, IsOccurrence=True, Prototype=NS(Tag=proto), OwningComponent=owner)

    monkeypatch.setattr(itf.kinematics, "pose", lambda c: poses[c.Tag])
    left = (body(1, 10, ([0.0, 0.0, 0.0], i3)), body(2, 20, ([5.0, 0.0, 0.0], i3)))
    # the same pair turned 90 deg about z and moved: Q sits 5 along P's own x
    right = (body(3, 10, ([100.0, 0.0, 0.0], rz90)), body(4, 20, ([100.0, 5.0, 0.0], rz90)))
    same = itf._Same()
    assert same.get(*left) is None
    same.put(*left, "contact", 0.0, [5.0, 1.0, 2.0], [5.0, 1.0, 2.0])
    kind, distance, p1, p2 = same.get(*right)
    assert (kind, distance) == ("contact", 0.0) and p1 == pytest.approx([99.0, 5.0, 2.0])
    kind, _d, q1, q2 = same.get(right[1], right[0])  # the other way round: points swap too
    assert q1 == pytest.approx(p2) and q2 == pytest.approx(p1) and same.reused == 2
    moved = (body(5, 10, ([0.0, 50.0, 0.0], i3)), body(6, 20, ([6.0, 50.0, 0.0], i3)))
    assert same.get(*moved) is None  # 6 apart, not 5: a relation of its own
    same.put(*moved, "penetration", 0.0, [0.0] * 3, [0.0] * 3)
    assert (
        same.get(body(7, 10, ([0.0, 90.0, 0.0], i3)), body(8, 20, ([6.0, 90.0, 0.0], i3))) is None
    )
    plain = NS(Tag=9, IsOccurrence=False)  # a body of the work part: its own relation
    assert same.frame(plain) == (9, ([0.0, 0.0, 0.0], i3))
