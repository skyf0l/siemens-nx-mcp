"""Operations an NX restart left ``unknown`` stay listed until someone acknowledges them.

Such a receipt becomes ``unknown`` ("NX process restarted before final receipt"); without
the list in nx_get_status nothing tells an agent to check the model.
"""

from __future__ import annotations

import json

from nx_mcp.core.receipts import OperationStore


def running(store: OperationStore, op: str, *, tool="nx_create_part", started="2026-11-16T01"):
    store.put({
        "operation_id": op, "tool": tool, "state": "running", "session_id": "old",
        "mutation_outcome": "unknown", "part_file": "demo/hoist.prt", "started_at": started,
        "fingerprint": "f",
    })  # fmt: skip


def test_recovery_lists_the_operations_it_turned_unknown(tmp_path):
    store = OperationStore(tmp_path)
    running(store, "op_first_0001", started="2026-11-16T01:00:00")
    running(store, "op_second_002", tool="nx_create_component", started="2026-11-16T05:00:00")
    assert store.unreconciled() == ([], 0)
    store.recover("new", prune=False)
    rows, total = store.unreconciled()
    assert total == 2
    assert [r["operation_id"] for r in rows] == ["op_second_002", "op_first_0001"]
    assert rows[0] == {
        "operation_id": "op_second_002",
        "tool": "nx_create_component",
        "part_file": "demo/hoist.prt",
        "started_at": "2026-11-16T05:00:00",
    }
    assert store.get("op_first_0001")["state"] == "unknown"
    # A second recovery (another restart) lists nothing twice.
    store.recover("newer", prune=False)
    assert store.unreconciled()[1] == 2


def test_acknowledge_drops_one_and_says_whether_it_was_listed(tmp_path):
    store = OperationStore(tmp_path)
    running(store, "op_first_0001")
    store.recover("new", prune=False)
    assert store.acknowledge("op_first_0001") is True
    assert store.acknowledge("op_first_0001") is False
    assert store.unreconciled() == ([], 0)


def test_a_pruned_or_rewritten_receipt_leaves_the_list(tmp_path):
    store = OperationStore(tmp_path)
    running(store, "op_first_0001")
    running(store, "op_second_002")
    store.recover("new", prune=False)
    store.path("op_first_0001").unlink()  # pruned by retention
    record = json.loads(store.path("op_second_002").read_text(encoding="utf-8"))
    store.put({**record, "state": "committed"})  # reconciled another way
    assert store.unreconciled() == ([], 0)


def test_the_list_is_bounded(tmp_path):
    store = OperationStore(tmp_path)
    for i in range(8):
        running(store, f"op_many_{i:04d}", started=f"2026-11-16T0{i}")
    store.recover("new", prune=False)
    rows, total = store.unreconciled(limit=5)
    assert total == 8 and len(rows) == 5 and rows[0]["operation_id"] == "op_many_0007"


def test_a_running_receipt_of_this_session_is_not_listed(tmp_path):
    store = OperationStore(tmp_path)
    running(store, "op_first_0001")
    store.recover("old", prune=False)
    assert store.unreconciled() == ([], 0)
