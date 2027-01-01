"""nx_set_suppression_expression (Suppress by Expression) through the real kernel."""

from tests.kit import run
from tests.unit.modeling.fakes import feature, modeling_nx, new_body

KIND = "SuppressByExpressionBuilder"
TOOL = "nx_set_suppression_expression"


def setup():
    """Three features; the fake keeps feature tag -> suppress expression in ``links``."""
    nx = modeling_nx()
    found = [feature(nx, "EXTRUDE", [new_body(nx, [i, 0, 0, i + 1, 1, 1])]) for i in range(3)]
    links = {}
    for f in found:
        f.Suppressed = False
    nx.uf.ModlGeneral.AskSuppressExpTag = lambda tag: links.get(int(tag), 0)
    nx.part.Expressions.CreateSuppressByExpressionBuilder = lambda *a: nx.builder(KIND, *a)
    action = nx.nx.SuppressByExpressionBuilder.ExpressionAction

    def commit(b):
        targets = b.FeatureList.Add.calls[0][0][0]
        if b.SuppressAction is action.DeleteEach:
            for f in targets:
                links.pop(int(f.Tag))
            return None
        shared = None
        for f in targets:
            if shared is None or b.SuppressAction is action.CreateEach:
                shared = nx.expression(f"p{len(nx.part.Expressions) + 1}", "1", 1.0)
            links[int(f.Tag)] = int(shared.Tag)
        return None

    def update(_mark):
        for f in found:
            exp = next((e for e in nx.part.Expressions if e.Tag == links.get(int(f.Tag))), None)
            if exp is not None:
                named = {e.Name: e.Value for e in nx.part.Expressions}
                rhs = exp.RightHandSide.split(" //")[0]
                exp.Value = float(named.get(rhs, rhs))
                exp.RightHandSide = f"{rhs} // Used By {f.Name}"  # as NX 2406 lists it
                f.Suppressed = exp.Value != 1  # NX 2406
        return 0

    nx.renamed = []

    def rename(exp, name):
        nx.renamed.append((exp.Name, name))
        exp.Name = name

    nx.part.Expressions.Rename = rename
    nx.on_commit(KIND, commit)
    nx.session.UpdateManager.DoUpdate = update
    return nx, found, links


def refs(nx, *features):
    return [nx.ref_of(f, "feature") for f in features]


def test_shared_expression_follows_a_named_one():
    nx, (a, b, c), links = setup()
    nx.expression("with_ribs", "0", 0.0)
    ok = run(nx, TOOL, features=refs(nx, b, c), name="ribs_on", formula="with_ribs")
    assert ok.ok, ok
    rows = ok.data["features"]
    assert [r["suppressed"] for r in rows] == [True, True] and rows[0]["value"] == 0.0
    assert rows[0]["expression"] == rows[1]["expression"]
    assert rows[0]["expression"]["name"] == "ribs_on" and rows[0]["formula"] == "with_ribs"
    assert [new for _old, new in nx.renamed] == ["ribs_on"]  # Rename, not SetName
    assert links[b.Tag] == links[c.Tag] and int(a.Tag) not in links
    built = nx.last(KIND)
    assert built.args == () and built.destroyed
    assert built.SuppressAction is nx.nx.SuppressByExpressionBuilder.ExpressionAction.CreateShared


def test_nx_suppresses_at_every_value_but_one():
    nx, (a, b, _c), _links = setup()
    odd = run(nx, TOOL, features=refs(nx, a), mode="each", formula="2")
    assert odd.ok and odd.data["features"][0]["suppressed"] is True, odd
    assert "2: NX suppresses at every value but 1" in odd.warnings[0]["message"]
    on = run(nx, TOOL, features=refs(nx, b), mode="each", formula="1")
    assert on.data["features"][0]["suppressed"] is False and not on.warnings


def test_one_expression_each_then_remove():
    nx, (a, b, _), links = setup()
    ok = run(nx, TOOL, features=refs(nx, a, b), mode="each")
    assert ok.ok, ok
    first, second = (r["expression"]["id"] for r in ok.data["features"])
    assert first != second and [r["suppressed"] for r in ok.data["features"]] == [False, False]
    again = run(nx, TOOL, features=refs(nx, a), mode="each")
    assert again.error["field"] == "/features/0" and again.mutation_outcome == "not_started"
    off = run(nx, TOOL, features=refs(nx, a), mode="remove")
    assert off.ok and off.data["features"][0]["expression"] is None, off
    assert list(links) == [int(b.Tag)]


def test_a_feature_that_ignores_its_expression_rolls_back():
    nx, (a, _, _), _ = setup()
    nx.session.UpdateManager.DoUpdate = lambda mark: 0

    def zero(exp, formula):
        exp.RightHandSide, exp.Value = formula, 0.0

    nx.part.Expressions.EditExpression = zero
    bad = run(nx, TOOL, features=refs(nx, a), formula="0")
    assert bad.error["details"]["check"] == "suppressed" and bad.mutation_outcome == "rolled_back"


def test_a_suppressed_feature_is_refused_before_nx():
    nx, (a, b, _), _ = setup()
    nx.suppress_codes[int(b.Tag)] = 1  # suppressed by the user
    for mode in ("each", "shared"):
        bad = run(nx, TOOL, features=refs(nx, a, b), mode=mode)
        assert bad.error["field"] == "/features/1" and bad.mutation_outcome == "not_started", bad
        assert "nx_set_feature_suppression" in bad.error["hint"]
    assert not nx.builders


def test_nx_makes_no_expression_or_refuses_the_formula():
    nx, (a, _, _), _ = setup()
    nx.on_commit(KIND, lambda b: None)
    none = run(nx, TOOL, features=refs(nx, a))
    assert none.error["details"]["check"] == "expression"
    assert none.mutation_outcome == "rolled_back"
    nx, (a, _, _), _ = setup()
    bad = run(nx, TOOL, features=refs(nx, a), formula="invalid")
    assert bad.error["code"] == "NX_INVALID_FORMULA" and bad.error["field"] == "/formula", bad
    assert bad.mutation_outcome == "rolled_back"


def test_refusals_before_nx():
    nx, (a, b, c), _ = setup()
    nx.expression("taken", "1", 1.0)
    nx.suppress_codes[int(c.Tag)] = 16  # after the current feature
    for field, args in (
        ("/name", {"features": refs(nx, a), "mode": "each", "name": "x"}),
        ("/formula", {"features": refs(nx, a), "mode": "remove", "formula": "1"}),
        ("/features/1", {"features": refs(nx, a, c)}),
        ("/features/0", {"features": refs(nx, a), "mode": "remove"}),
        ("/name", {"features": refs(nx, a), "name": "taken"}),
    ):
        bad = run(nx, TOOL, **args)
        assert bad.error["field"] == field and bad.mutation_outcome == "not_started", (field, bad)
    assert not nx.builders
    nx.refuse(KIND)
    refused = run(nx, TOOL, features=refs(nx, b))
    assert refused.error["code"] == "NX_BUILD_FAILED" and nx.live_builders == 0
