"""nx_get_status lists the calls an NX restart left ``unknown`` until acknowledged.

Such a receipt becomes ``unknown`` ("NX process restarted before final receipt; manual
reconciliation required"); without the list no tool mentions it again.
"""

from nx_mcp.core.receipts import OperationStore
from nx_mcp.domains.session import status as st
from tests.kit import fake_nx, run
from tests.kit.kernel import services
from tests.unit.parts_files.support import side

OP = "op_restarted_01"


def interrupted(store: OperationStore, op: str = OP) -> None:
    store.put({
        "operation_id": op, "tool": "nx_create_component", "state": "running",
        "session_id": "an_earlier_nx", "mutation_outcome": "unknown", "fingerprint": "f",
        "part_file": "demo/assy.prt", "started_at": "2026-11-16T05:10:11+00:00",
    })  # fmt: skip
    store.recover("this_nx", prune=False)


def test_status_lists_unreconciled_operations_whatever_include_picks():
    nx = fake_nx()
    assert "unreconciled" not in run(nx, "nx_get_status").data  # none: nothing added
    interrupted(services(nx).store)
    for args in ({}, {"include": ["bridge"]}):
        data = run(nx, "nx_get_status", **args).data
        listed = data["unreconciled"]
        assert listed["total"] == 1
        assert listed["operations"] == [{
            "operation_id": OP, "tool": "nx_create_component",
            "part_file": "demo/assy.prt", "started_at": "2026-11-16T05:10:11+00:00",
        }]  # fmt: skip
        assert "nx_get_operation" in listed["hint"] and "Check" in listed["hint"]


def test_querying_it_with_nx_get_operation_acknowledges_it(tmp_path):
    store = OperationStore(tmp_path)
    interrupted(store)
    done = side(tmp_path, st.nx_get_operation, operation=OP)
    assert done.ok and done.data["state"] == "unknown" and done.data["acknowledged"] is True
    assert done.data["reason"].startswith("NX process restarted")
    assert store.unreconciled() == ([], 0)
    again = side(tmp_path, st.nx_get_operation, operation=OP).data
    assert again["state"] == "unknown" and "acknowledged" not in again


def test_the_sidecar_status_lists_them_too(tmp_path):
    interrupted(OperationStore(tmp_path))
    health = {"state": "down", "message": "NX is not running", "hint": "Start NX"}
    body = st.sidecar_envelope(tmp_path, health, {"include": ["bridge"]})
    assert body["data"]["unreconciled"]["operations"][0]["operation_id"] == OP
