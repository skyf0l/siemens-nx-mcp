"""nx_list_wave_links, nx_edit_wave_link and nx_create_promotion on the WAVE fake.

The seams follow what NX 2406 showed live: the link builder cannot open an existing link,
UF ``Wave.SetLinkData`` relinks it, and a promoted body takes the place of its source."""

from types import SimpleNamespace as NS

import pytest

from tests.kit import run
from tests.kit.objects import Feature, NXException
from tests.unit.assembly.test_wave import Comp, World


class LinkWorld(World):
    """``World`` with link states: ``links`` maps a feature tag to its source object
    (None: the source part is not loaded), ``broken`` the cut links."""

    def __init__(self):
        super().__init__()
        nx = self.nx
        self.links, self.broken, self.stale, self.fault = {}, set(), set(), set()
        self.timed = set()
        self.gone = "parts/old.prt"
        everything = {}

        def source(tag, load):
            assert load is False  # a listing never loads parts
            obj = self.links.get(tag)
            if obj is None:
                raise NXException(1, "Source not loaded")
            everything[int(obj.Tag)] = obj
            return int(obj.Tag)

        nx.uf.Wave = NS(
            IsLinkBroken=lambda tag: tag in self.broken,
            AskLinkSource=source,
            AskBrokenLinkSourcePart=lambda tag: (self.gone, "R-12"),
            AskLinkUpdateTime=self._update_time,
            SetLinkData=self._set_link,
        )
        nx.uf.So = NS(CreateXformAssyCtxt=lambda obj, source, to: (obj, source, to))
        nx.nx.TaggedObjectManager = NS(GetTaggedObject=lambda tag: everything[int(tag)])
        nx.on_commit("WaveLinkBuilder", self._open)
        nx.on_commit("PromotionBuilder", self._promote)
        self.boxes = {}
        nx.uf.ModlGeneral = NS(AskBoundingBox=lambda tag: self.boxes[int(tag)])
        # undo marks also restore what the seams above change
        session = nx.session
        set_mark, undo, saved = session.SetUndoMark, session.UndoToMark, {}

        def set_undo_mark(*args):
            mark = set_mark(*args)
            links = [f for p in (self.a, self.b, self.asm) for f in p.Features]
            saved[mark] = (dict(self.links), set(self.broken), [(f, f.bodies) for f in links])
            return mark

        def undo_to_mark(mark, *args):
            undo(mark, *args)
            self.links, self.broken, rows = (
                dict(saved[mark][0]),
                set(saved[mark][1]),
                saved[mark][2],
            )
            for f, bodies in rows:
                f.bodies = bodies

        session.SetUndoMark, session.UndoToMark = set_undo_mark, undo_to_mark

    # -- links -------------------------------------------------------------------
    def link(self, name, source, bodies=(), entities=()):
        f = Feature(name, list(bodies))
        f.FeatureType = name
        f.GetFeatureName = lambda: name
        f.entities = list(entities)
        f.GetEntities = lambda: list(f.entities)
        f.OwningPart = self.b
        f.IsOutOfDate = lambda: int(f.Tag) in self.stale
        f.BreakWaveLink = lambda: self._cut(f)
        self.b.Features.append(f)
        self.b.Bodies.extend(bodies)
        self.links[f.Tag] = source
        f.ref = self.nx.ref_of(f, "feature")
        return f

    def _cut(self, f):
        if "refuses" in self.fault:
            return False
        if "shrinks" in self.fault:
            f.bodies[0].volume -= 1.0
        if "keeps" not in self.fault:
            self.broken.add(f.Tag)
        return True

    def body_link(self, volume=6000.0):
        source = self.body(self.a, volume)
        self.occurrence(source)
        copy = self._copy_body([source])
        return self.link("LINKED_BODY", source, [copy]), source

    def _update_time(self, tag, load):
        assert load is False and tag not in self.broken
        return 77 if tag in self.timed else 0

    def _set_link(self, tag, source, xform, at_timestamp):
        """UF relink: the feature keeps its tag. The transform goes from the component that
        shows the source to the receiving one."""
        f = next(f for f in self.b.Features if f.Tag == tag)
        comp, occurrence = next(
            (c, o)
            for c in self.children
            for o in c.occurrences.values()
            if o.Prototype.Tag == source
        )
        if xform != (tag, comp.Tag, self.nx.session.Parts.WorkComponent.Tag):
            raise NXException(1105006, "The third parameter passed in was invalid.")
        assert at_timestamp is (tag in self.timed)
        if "stays" in self.fault:
            return
        self.broken.discard(tag)
        self.links[tag] = occurrence.Prototype
        if f.FeatureType == "LINKED_CURVE":
            f.entities[:] = [self._copy_curve(occurrence)]
            return
        made = self._copy_body([occurrence], faces=f.FeatureType == "LINKED_FACE")
        if int(occurrence.Tag) in self.boxes:
            shift = 1.0 if "moves" in self.fault else 0.0
            shown = self.occurrence(made, self.nx.session.Parts.WorkComponent)
            self.boxes[int(shown.Tag)] = [v + shift for v in self.boxes[int(occurrence.Tag)]]
        f.bodies = [made]

    def _open(self, b):
        """NX 2406 refuses the builder on an existing link."""
        if b.args[0] is not None:
            raise NXException(670006, "Error during part conversion.")
        return self._link(b)

    # -- promotion ---------------------------------------------------------------
    def _promote(self, b):
        source = b.Body.Add.calls[-1][0][0]
        assert b.ConvertToLinkedBody is False
        shown = source.OwningComponent.occurrences
        if shown.pop(int(source.Prototype.Tag), None) is None:
            raise NXException(1750002, "The Selected Body Is Already Promoted In The Work Part.")
        body = self._copy_body([source])
        shift = 1.0 if "moves" in self.fault else 0.0
        self.boxes[int(body.Tag)] = [v + shift for v in self.boxes[int(source.Tag)]]
        f = self._feature(b, "PROMOTION", [body])
        f.FeatureType = "PROMOTION"
        shown[int(body.Tag)], source.Prototype = source, body
        return f

    def box(self, occurrence, low, high):
        self.boxes[int(occurrence.Tag)] = [*low, *high]
        return self.nx.ref_of(occurrence, "body")


@pytest.fixture
def w():
    return LinkWorld()


def states(result):
    return [(r["kind"], r["state"]) for r in result.data["items"]]


# ---- list --------------------------------------------------------------------------


def test_lists_links_with_their_state(w):
    current, source = w.body_link()
    stale, _ = w.body_link()
    w.stale.add(int(stale.Tag))
    w.link("LINKED_CURVE", None)
    gone = w.link("LINKED_DATUM", None)
    w.broken.add(gone.Tag)
    w.b.Features.append(Feature("EXTRUDE"))
    ok = run(w.nx, "nx_list_wave_links", part="b")
    assert ok.ok, ok
    assert states(ok) == [("body", "current"), ("body", "out_of_date"),
                          ("curve", "source_unloaded"), ("datum", "broken")]  # fmt: skip
    assert ok.data["counts"] == {"current": 1, "out_of_date": 1, "source_unloaded": 1, "broken": 1}
    assert ok.data["items"][0]["feature"]["id"] == current.ref
    assert ok.data["items"][0]["source"]["object"] == source.Name
    assert ok.data["items"][0]["source"]["part"].endswith("a.prt")
    assert ok.data["items"][3]["source"]["part"].endswith("old.prt")
    assert ok.data["items"][3]["out_of_date"] is None
    only = run(w.nx, "nx_list_wave_links", part="b", state="broken")
    assert states(only) == [("datum", "broken")] and only.data["counts"]["current"] == 1
    page = run(w.nx, "nx_list_wave_links", part="b", limit=1, offset=1)
    assert states(page) == [("body", "out_of_date")] and page.page["next_offset"] == 2


def test_an_unlicensed_update_check_is_unknown(w):
    link, _ = w.body_link()

    def refuse():
        raise NXException(949895, "License Error")

    link.IsOutOfDate = refuse
    ok = run(w.nx, "nx_list_wave_links", part="b")
    assert ok.data["items"][0]["out_of_date"] is None and states(ok) == [("body", "current")]


# ---- break -------------------------------------------------------------------------


def test_break_keeps_the_geometry(w):
    link, _ = w.body_link()
    ok = run(w.nx, "nx_edit_wave_link", feature=link.ref, action="break")
    assert ok.ok, ok
    assert ok.data["link"]["state"] == "broken" and ok.data["previous_state"] == "current"
    assert ok.data["volume"] == 6000 and link.ref in [r["id"] for r in ok.changes["modified"]]
    again = run(w.nx, "nx_edit_wave_link", feature=link.ref, action="break")
    assert again.error["field"] == "/feature" and again.mutation_outcome == "not_started"


@pytest.mark.parametrize(
    ("fault", "check"), [("refuses", "break"), ("keeps", "broken"), ("shrinks", "volume")]
)
def test_a_wrong_break_rolls_back(w, fault, check):
    link, _ = w.body_link()
    w.fault.add(fault)
    bad = run(w.nx, "nx_edit_wave_link", feature=link.ref, action="break")
    assert bad.error["details"]["check"] == check and bad.mutation_outcome == "rolled_back", bad
    assert w.broken == set()


# ---- relink ------------------------------------------------------------------------


def test_relink_repairs_the_same_feature(w):
    link, _ = w.body_link()
    w.broken.add(link.Tag)
    w.next_source = w.body(w.a, volume=2500.0)
    w.occurrence(w.next_source)
    ok = run(w.nx, "nx_edit_wave_link", feature=link.ref, action="relink",
             sources=[w.next_source.ref], component=w.A.ref)  # fmt: skip
    assert ok.ok, ok
    assert ok.data["volume"] == 2500 and ok.data["previous_state"] == "broken"
    assert ok.data["link"]["state"] == "current" and ok.data["link"]["feature"]["id"] == link.ref
    assert ok.data["sources"][0]["name"] == "A/BODY" and len(ok.data["bodies"]) == 1
    assert not any(b.kind == "WaveLinkBuilder" for b in w.nx.builders)


def test_a_relinked_body_must_lie_on_its_source(w):
    link, _ = w.body_link()
    source = w.body(w.a, volume=2500.0)
    w.box(w.occurrence(source), [0, 0, 0], [10, 10, 25])
    args = {"feature": link.ref, "action": "relink", "sources": [source.ref], "component": w.A.ref}
    w.fault.add("moves")
    bad = run(w.nx, "nx_edit_wave_link", **args)
    assert bad.error["details"]["check"] == "box.low", bad
    assert bad.mutation_outcome == "rolled_back" and link.bodies[0].volume == 6000
    w.fault.clear()
    assert run(w.nx, "nx_edit_wave_link", **args).ok
    other = w.body(w.a)
    w.occurrence(other)
    bad = run(w.nx, "nx_edit_wave_link", **{**args, "sources": [source.ref, other.ref]})
    assert bad.error["field"] == "/sources" and bad.mutation_outcome == "not_started", bad


def test_a_relink_nx_ignores_rolls_back(w):
    link, _ = w.body_link()
    source = w.body(w.a, volume=2500.0)
    w.occurrence(source)
    w.fault.add("stays")
    bad = run(w.nx, "nx_edit_wave_link", feature=link.ref, action="relink",
              sources=[source.ref], component=w.A.ref)  # fmt: skip
    assert bad.error["details"]["check"] == "volume" and bad.mutation_outcome == "rolled_back"


def test_relink_curves_and_faces(w):
    old = w.curve(w.a, 10.0)
    link = w.link("LINKED_CURVE", old, entities=[w._copy_curve(old)])
    new = w.curve(w.a, 33.0)
    w.occurrence(new)
    ok = run(w.nx, "nx_edit_wave_link", feature=link.ref, action="relink",
             sources=[new.ref], component=w.A.ref)  # fmt: skip
    assert ok.ok and ok.data["length"] == 33 and len(ok.data["objects"]) == 1, ok
    first, second = w.body(w.a).faces
    sheet = w.link("LINKED_FACE", first, [w._copy_body([first], faces=True)])
    w.timed.add(sheet.Tag)  # stays at its timestamp
    w.occurrence(second)
    ok = run(w.nx, "nx_edit_wave_link", feature=sheet.ref, action="relink",
             sources=[second.ref], component=w.A.ref)  # fmt: skip
    assert ok.ok and ok.data["area"] == 600, ok


def test_edit_refusals(w):
    link, source = w.body_link()
    plain = w.link("EXTRUDE", None)
    datum = w.link("LINKED_DATUM", None)
    own = w.body(w.b)

    def edit(feature, action="relink", **args):
        return run(w.nx, "nx_edit_wave_link", feature=feature.ref, action=action, **args)

    cases = [
        (edit(link, "break", sources=[source.ref]), "NX_INVALID_ARGUMENT", "/sources"),
        (edit(link), "NX_INVALID_ARGUMENT", "/sources"),
        (edit(plain, "break"), "NX_INVALID_ARGUMENT", "/feature"),
        (edit(datum, sources=[source.ref]), "NX_UNSUPPORTED_OPTION", "/feature"),
        (edit(link, sources=[own.ref]), "NX_INVALID_ARGUMENT", "/sources/0"),
        (edit(link, sources=[source.ref, source.ref]), "NX_INVALID_ARGUMENT", "/sources"),
        (edit(link, sources=[source.ref], target=w.A.ref), "NX_WRONG_OWNER", "/target"),
    ]
    for bad, code, field in cases:
        assert (bad.error["code"], bad.error["field"]) == (code, field), bad
        assert bad.mutation_outcome == "not_started"


def test_relink_asks_which_occurrence_holds_the_link(w):
    link, source = w.body_link()
    second = Comp(w, w.b, "B2", (0, 50, 0))
    second.ref = w.nx.ref_of(second, "component")
    w.children.append(second)
    bad = run(w.nx, "nx_edit_wave_link", feature=link.ref, action="relink", sources=[source.ref])
    assert bad.error["code"] == "NX_WRONG_PART_CONTEXT" and bad.error["field"] == "/target", bad
    assert bad.error["details"]["components"] == [w.B.ref, second.ref]
    ok = run(w.nx, "nx_edit_wave_link", feature=link.ref, action="relink", sources=[source.ref],
             target=second.ref)  # fmt: skip
    assert ok.ok, ok


# ---- promotion ---------------------------------------------------------------------


@pytest.fixture
def p(w):
    parts = w.nx.session.Parts
    parts.Work, parts.WorkComponent = w.asm, None
    return w


def shown(w, volume=6000.0, comp=None):
    comp = comp or w.A
    body = w.body(comp.Prototype, volume)
    occurrence = w.occurrence(body, comp)
    occurrence.ref = w.box(occurrence, [0, 0, 0], [10, 20, 30])
    return occurrence


def test_promotes_the_bodies_of_components(p):
    first, second = shown(p), shown(p, 500.0, p.B)
    ok = run(p.nx, "nx_create_promotion", part="work", bodies=[p.A.ref, second.ref])
    assert ok.ok, ok
    rows = ok.data["promoted"]
    assert [r["volume"] for r in rows] == [6000, 500]
    assert [r["component"]["id"] for r in rows] == [p.A.ref, p.B.ref]
    assert rows[0]["source"]["id"] == first.ref and rows[0]["source"]["name"] == "A/BODY"
    assert len(p.asm.Features) == 2
    assert p.nx.live_builders == 0 and ok.warnings[0]["code"] == "NX_NOTE"
    for again in (first.ref, p.A.ref):  # NX promotes a body once
        bad = run(p.nx, "nx_create_promotion", part="work", bodies=[again])
        assert bad.error["code"] == "NX_ALREADY_EXISTS" and bad.error["field"] == "/bodies/0", bad
        assert [r["id"] for r in bad.error["details"]["bodies"]] == [rows[0]["body"]["id"]]
        assert bad.mutation_outcome == "not_started" and p.nx.live_builders == 0


def test_a_promoted_body_elsewhere_rolls_back(p):
    source = shown(p)
    p.fault.add("moves")
    bad = run(p.nx, "nx_create_promotion", part="work", bodies=[source.ref])
    assert bad.error["details"]["check"] == "box[0].low", bad
    assert bad.mutation_outcome == "rolled_back" and len(p.asm.Features) == 0


def test_a_promoted_volume_that_differs_rolls_back(p):
    source = shown(p)
    p.drift = 5.0
    bad = run(p.nx, "nx_create_promotion", part="work", bodies=[source.ref])
    assert bad.error["details"]["check"] == "volume[0]", bad
    assert bad.mutation_outcome == "rolled_back" and len(p.asm.Features) == 0


def test_promotion_refusals(p):
    source = shown(p)
    own = p.body(p.a)
    cases = [
        ([own.ref], "NX_WRONG_OWNER", "/bodies/0"),
        ([source.ref, source.ref], "NX_INVALID_ARGUMENT", "/bodies/1"),
        ([p.A.ref, source.ref], "NX_INVALID_ARGUMENT", "/bodies/1"),
        ([p.B.ref], "NX_NOT_FOUND", "/bodies/0"),
    ]
    for refs, code, field in cases:
        bad = run(p.nx, "nx_create_promotion", part="work", bodies=refs)
        assert (bad.error["code"], bad.error["field"]) == (code, field), bad
        assert bad.mutation_outcome == "not_started"
    p.A.IsSuppressed = True
    bad = run(p.nx, "nx_create_promotion", part="work", bodies=[p.A.ref])
    assert bad.error["field"] == "/bodies/0"


# ---- which features are links ------------------------------------------------------


def test_links_are_recognised_whatever_they_are_named(w):
    def named(kind, name):
        f = w.link(kind, None)
        f.Name, f.GetFeatureName = name, lambda: name
        return f

    renamed = w.body_link()[0]
    renamed.Name, renamed.GetFeatureName = "COVER", lambda: "COVER"
    plate = named("EXTRUDE", "LINKED_PLATE")
    plate.JournalIdentifier = "LINKED_PLATE"  # a renamed sketch's identifier is its name
    typed = named("WAVE", "RIB")  # its source part is not loaded: only the identifier tells
    typed.JournalIdentifier = "LINKED_FACE(7)"
    source = w.body(w.a)
    odd = named("COPY", "LINKED_BODY")  # only its name tells, and NX gives its source
    w.links[odd.Tag] = source
    broken = w.nx.uf.Wave.IsLinkBroken

    def ask(tag):
        if tag == plate.Tag:
            raise NXException(1, "Not a linked feature")
        return broken(tag)

    w.nx.uf.Wave.IsLinkBroken = ask
    ok = run(w.nx, "nx_list_wave_links", part="b")
    assert ok.ok, ok
    assert [r["feature"]["id"] for r in ok.data["items"]] == [renamed.ref, typed.ref, odd.ref]
    w.nx.uf.Wave.IsLinkBroken = lambda tag: False  # an NX that answers for any feature
    ok = run(w.nx, "nx_list_wave_links", part="b")
    assert [r["feature"]["id"] for r in ok.data["items"]] == [renamed.ref, typed.ref, odd.ref]
