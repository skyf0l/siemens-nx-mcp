"""nx_delete_parameters (Remove Parameters) on the shared fake through the real kernel."""

from tests.kit import run
from tests.unit.modeling.fakes import feature
from tests.unit.modeling.shape_fakes import shaped_nx

KIND = "RemoveParametersBuilder"
TOOL = "nx_delete_parameters"


def setup():
    """Two blocks, each made by an extrude and a blend."""
    nx = shaped_nx()
    blocks = [nx.block(60, 40, 20), nx.block(10, 10, 10, origin=(100.0, 0.0, 0.0))]
    for body in blocks:
        for kind in ("EXTRUDE", "BLEND"):
            feature(nx, kind, [body])
        body.GetFeatures = lambda body=body: [f for f in nx.part.Features if body in f.bodies]
    return nx, blocks


def strips(nx, keep=False, change=None):
    def commit(b):
        for body in b.Objects.Add.calls[0][0][0]:
            if not keep:
                for f in body.GetFeatures():
                    nx.part.Features.remove(f)
            plain = feature(nx, "UNPARAMETERIZED_FEATURE", [body])
            plain.expressions = []
            if change:
                change(body)
        return None

    return commit


def test_body_keeps_its_shape_and_loses_its_features():
    nx, (a, b) = setup()
    nx.on_commit(KIND, strips(nx))
    ok = run(nx, TOOL, bodies=[a.ref])
    assert ok.ok, ok
    assert ok.data["removed"] == ["EXTRUDE(1)", "BLEND(2)"] and ok.data["removed_count"] == 2
    assert ok.data["volume"] == 48000.0 and ok.data["feature_count"] == 3
    assert len(b.GetFeatures()) == 2
    built = nx.last(KIND)
    assert built.args == () and built.Objects.Add.calls[0][0] == ([a],) and built.destroyed
    again = run(nx, TOOL, bodies=[a.ref])
    assert again.error["field"] == "/bodies" and again.mutation_outcome == "not_started"


def test_kept_parameters_or_a_changed_body_roll_back():
    nx, (a, _) = setup()
    nx.on_commit(KIND, strips(nx, keep=True))
    kept = run(nx, TOOL, bodies=[a.ref])
    assert kept.error["details"]["check"] == "parameters", kept
    assert kept.mutation_outcome == "rolled_back" and len(nx.part.Features) == 4
    nx.on_commit(KIND, strips(nx, change=lambda body: setattr(body, "box", [0, 0, 1, 60, 40, 21])))
    moved = run(nx, TOOL, bodies=[a.ref])
    assert moved.error["details"]["check"] == "bounds" and moved.mutation_outcome == "rolled_back"


def test_a_lost_body_rolls_back_and_nx_refusal():
    nx, (a, b) = setup()
    nx.on_commit(KIND, strips(nx, change=lambda body: nx.part.Bodies.remove(b)))
    lost = run(nx, TOOL, bodies=[a.ref])
    assert lost.error["details"]["check"] == "other_bodies"
    assert lost.mutation_outcome == "rolled_back" and b in nx.part.Bodies
    twice = run(nx, TOOL, bodies=[a.ref, a.ref])
    assert twice.error["field"].startswith("/bodies") and twice.mutation_outcome == "not_started"
    nx.refuse(KIND)
    refused = run(nx, TOOL, bodies=[a.ref])
    assert refused.error["code"] == "NX_BUILD_FAILED" and nx.live_builders == 0
