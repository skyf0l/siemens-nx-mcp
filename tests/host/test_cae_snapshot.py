"""The host snapshots the base parts while NX shows a FEM or SIM part."""

from types import SimpleNamespace

from nx_mcp.host.services import NXServices


def test_dev_snapshot_reads_base_parts_when_cae_is_displayed():
    sim = SimpleNamespace(FullPath="C:/work/beam_sim1.sim")

    class Parts:
        BaseDisplay = sim
        BaseWork = sim

        @property
        def Work(self):
            raise RuntimeError("The part file is not a .prt part")

        @property
        def Display(self):
            raise RuntimeError("The part file is not a .prt part")

    services = SimpleNamespace(session=SimpleNamespace(Parts=Parts()))
    assert NXServices.shown_parts(services) == (sim, sim)
