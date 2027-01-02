"""The very call that just failed, sent again unchanged and next: the error says so."""

import time

from nx_mcp.core import catalogue, kernel
from tests.kit.kernel import Result, services
from tests.unit.modeling.fakes import modeling_nx


def _call(nx, caller, operation_id=None, **args):
    spec = catalogue.load()["nx_set_expression"]
    ctx = kernel.Context(services(nx), operation_id=operation_id, caller=caller)
    return Result(kernel.run(spec, args, ctx))


def test_an_unchanged_retry_in_a_row_is_named_and_any_other_call_starts_over():
    kernel._REPEATS.clear()
    nx = modeling_nx()
    me, other = "dev-me.1", "dev-other.1"
    first = _call(nx, me, name="wall", formula="invalid")
    assert first.error["code"] == "NX_INVALID_FORMULA"
    assert "repeated" not in (first.error.get("details") or {})
    again = _call(nx, me, operation_id="retry_01", name="wall", formula="invalid")
    assert again.error["details"]["repeated"] == 2, again
    assert again.error["hint"].startswith("This exact call failed 2 times in a row")
    assert "repeated" not in (_call(nx, other, name="wall", formula="invalid").error["details"])
    assert _call(nx, me, name="wall", formula="invalid").error["details"]["repeated"] == 3
    later = time.time() + 600  # a new start deadline is not another call; another part is
    assert (
        _call(nx, me, name="wall", formula="invalid", expires_at=later).error["details"]["repeated"]
        == 4
    )
    assert _call(nx, me, name="wall", formula="3", units="mm").ok
    after = _call(nx, me, name="wall", formula="invalid")
    assert "repeated" not in (after.error.get("details") or {})  # another call came between
    anonymous = [_call(nx, None, name="wall", formula="invalid") for _ in range(2)]
    assert "repeated" not in (anonymous[1].error.get("details") or {})  # agents unknown
