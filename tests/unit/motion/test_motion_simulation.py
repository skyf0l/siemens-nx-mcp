"""Creating a simulation part and reading what one holds."""

from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from tests.kit import run
from tests.kit.objects import Object, Part
from tests.unit.motion.fakes import motion_nx
from tests.unit.motion.simulation_fakes import Rec, install, simulation_nx
from tests.unit.motion.test_motion_bodies_joints import body, drive, joint, mechanism, refused

UNITS = NS(Millimeters="mm", Inches="in")


def blank(template: str) -> bool:
    """NX's motion template has no file."""
    return not template.endswith(".prt")


class FileNew(Rec):
    """``Parts.FileNew()``: only the members of the NX reference the tool sets."""

    def __init__(self, nx):
        super().__init__(
            nx=nx, TemplateFileName=None, ApplicationName=None, Units=None, NewFileName=None,
            UsesMasterModel=None, MasterFileName=None, MakeDisplayedPart=True,
            DisplayPartOption=None, UseBlankTemplate=False, post=True, destroyed=False,
        )  # fmt: skip

    def GetTemplates(self):
        return [
            NS(GetName=lambda n=n: n, GetUnits=lambda u=u: u, IsBlank=lambda n=n: blank(n))
            for n, u in self.nx.templates
        ]

    def GetApplicationNames(self):
        return list(self.nx.applications)

    def AllowTemplatePostPartCreationAction(self, allow):
        self.post = allow

    def Commit(self):
        nx = self.nx
        if blank(self.TemplateFileName) and not self.UseBlankTemplate:
            raise RuntimeError("The selected template doesn't exist")
        parts = nx.session.Parts
        shown = parts.Work, parts.Display
        part = Part(nx.session, Path(self.NewFileName), self.Units)
        parts.Work, parts.Display = shown
        part.MotionManager = nx.mgr
        part.ComponentAssembly = NS(RootComponent=None)
        if nx.makes_simulation:
            nx.simulations.append(part)
        if nx.adds_master:
            nx.attach(part, nx.asm)
        nx.made = part
        return Object("COMMITTED")

    def Destroy(self):
        self.destroyed = True


@pytest.fixture
def nx():
    nx = install(motion_nx())
    nx.templates = [("model-plain-1-mm-template.prt", "mm"), ("Motion inch", "in"),
                    ("Motion Simcenter mm", "mm"), ("Motion other mm", "mm")]  # fmt: skip
    nx.applications = ["ModelTemplate", "MotionSimTemplate"]
    nx.makes_simulation, nx.adds_master = True, True
    nx.new, nx.attached, nx.made = [], [], None

    def attach(part, master):
        child = NS(Prototype=master, GetChildren=lambda: [])
        part.ComponentAssembly = NS(RootComponent=NS(GetChildren=lambda: [child]))

    def add_source(part, master):
        nx.attached.append(master)
        attach(part, master)

    def file_new():
        nx.new.append(FileNew(nx))
        return nx.new[-1]

    nx.attach = attach
    nx.session.Parts.FileNew = file_new
    nx.session.MotionSimulation.AddCADSourcePart = add_source
    nx.nx.Part = NS(Units=UNITS)
    nx.nx.DisplayPartOption = NS(AllowAdditional="additional")
    nx.nx.PartDisplayPartWorkPartOption = NS(SameAsDisplay=1)
    nx.nx.BasePart.CloseWholeTree = NS(FalseValue=0)
    nx.nx.BasePart.CloseModified = NS(CloseModified=1)
    nx.asm.Save()
    nx.ref = nx.ref_of(nx.asm, "part")
    return nx


def create(nx, path="hatch_motion.sim", **more):
    return run(nx, "nx_create_motion_simulation", path=path, assembly=nx.ref, **more)


def test_creates_a_simulation_of_the_assembly(nx):
    ok = create(nx)
    assert ok.ok, ok.error
    data = ok.data
    assert data["path"] == "hatch_motion.sim" and data["solver"] == "Simcenter"
    assert data["template"] == "Motion Simcenter mm" and data["saved"] is False
    builder = nx.new[0]
    assert builder.ApplicationName == "MotionSimTemplate" and builder.UsesMasterModel == "Yes"
    assert builder.MasterFileName == nx.asm.FullPath and builder.post is False
    assert builder.destroyed and nx.attached == []
    assert nx.refs[data["simulation"]["id"]][0] is nx.made


def test_adds_the_assembly_when_the_template_did_not_and_takes_a_named_template(nx):
    nx.adds_master = False
    ok = create(nx, template="motion OTHER mm")
    assert ok.ok, ok.error
    assert nx.attached == [nx.asm] and ok.data["template"] == "Motion other mm"


@pytest.mark.parametrize("feature", ["mechanisms", "sc_motion_solver"])
def test_a_missing_license_is_refused_before_nx_is_asked(nx, feature):
    nx.licenses.discard(feature)
    error = refused(create(nx), "NX_LICENSE_UNAVAILABLE")
    assert error["details"]["license"] == feature and "nx_run_motion_sweep" in error["hint"]
    assert nx.new == []


def test_refusals_before_nx(nx):
    Path(nx.asm.FullPath).unlink()
    refused(create(nx), "NX_UNSAVED_PART", "/assembly")
    nx.asm.Save()
    refused(create(nx, "work.sim"), "NX_NAME_CONFLICT", "/path")
    refused(create(nx, "work2.prt"), "NX_UNSUPPORTED_FILE_TYPE", "/path")
    nx.asm.FullPath = str(Path(nx.asm.FullPath).with_suffix(".sim"))
    refused(create(nx), "NX_INVALID_ARGUMENT", "/assembly")
    assert nx.new == []


def test_nx_without_motion_templates_or_application(nx):
    offered = nx.templates
    nx.templates = offered[:2]
    error = refused(create(nx), "NX_CATALOG_UNAVAILABLE", outcome="rolled_back")
    assert error["details"]["templates"] == ["model-plain-1-mm-template.prt"]
    nx.templates = offered
    error = refused(create(nx, template="Motion inch"), "NX_NOT_FOUND", "/template", "rolled_back")
    assert error["details"]["templates"] == ["Motion Simcenter mm", "Motion other mm"]
    nx.applications = ["ModelTemplate"]
    refused(create(nx), "NX_CATALOG_UNAVAILABLE", outcome="rolled_back")
    assert nx.made is None and all(b.destroyed for b in nx.new)


def test_a_part_that_is_no_simulation_is_closed_again(nx):
    nx.makes_simulation = False
    error = refused(create(nx), "NX_VERIFICATION_FAILED", outcome="rolled_back")
    assert error["details"]["check"] == "motion_part"
    assert list(nx.session.Parts) == [nx.asm] and nx.session.Parts.Work is nx.asm


# ---- inventory ----------------------------------------------------------------------
def test_inventory_names_everything():
    nx = mechanism()
    joint(nx, "slider", name="Slide", body="Frame")
    drive(nx, velocity=90)
    drive(nx, "harmonic", name="Shake", joint="Slide", amplitude=2, frequency=1)
    run(nx, "nx_create_motion_force", type="force", name="Push", body="Lid", point=[0, 0, 0],
        vector=[0, 0, 1])  # fmt: skip
    run(nx, "nx_run_motion_solution", solution="Swing", end_time=2, steps=40)
    ok = run(nx, "nx_get_motion_simulation")
    assert ok.ok, ok.error
    data = ok.data
    assert data["bodies"] == [
        {"name": "Lid", "fixed": False, "mass": 2.0, "objects": 1},
        {"name": "Frame", "fixed": False, "mass": 2.0, "objects": 1},
    ]
    assert data["joints"][0] == {"name": "Hinge", "type": "revolute", "body": "Lid", "base": "ground",
                                 "origin": [0, 100, 15], "axis": [0, 0, 1]}  # fmt: skip
    assert data["drivers"] == [
        {"name": "Open", "joint": "Hinge", "type": "constant"},
        {"name": "Shake", "joint": "Slide", "type": "harmonic"},
    ]
    assert data["solutions"] == [{"name": "Swing", "active": True, "end_time": 2.0, "steps": 40}]
    assert data["elements"] == {"forces": ["Push"]} and data["counts"]["forces"] == 1
    assert data["degrees_of_freedom"] == 0 and data["truncated"] is False and nx.open == 0


def test_inventory_of_an_empty_simulation_and_of_a_design_part():
    nx = simulation_nx()
    ok = run(nx, "nx_get_motion_simulation")
    assert ok.ok and ok.data["bodies"] == [] and ok.data["elements"] == {}
    assert body(nx, "Lid", nx.lid.ref).ok
    nx.simulations.clear()
    refused(run(nx, "nx_get_motion_simulation"), "NX_WRONG_PART_CONTEXT", outcome="not_applicable")


# ---- motion context -----------------------------------------------------------------
def test_a_hidden_simulation_is_displayed_for_the_call_only():
    nx = simulation_nx()
    nx.nx.DisplayPartOption = NS(AllowAdditional=1, ReplaceExisting=0)  # tab switches
    nx.nx.PartDisplayPartWorkPartOption = NS(SameAsDisplay=0, UseLast=1)
    parts = nx.session.Parts
    other = Part(nx.session, Path(nx.asm.FullPath).with_name("other.prt"), "mm")
    parts.Display = parts.Work = other
    ok = body(nx, "Lid", nx.lid.ref)
    assert ok.ok, ok
    assert nx.initialized and parts.Display is other


def test_a_simulation_nx_does_not_initialize_is_refused():
    nx = simulation_nx()
    nx.session.MotionSession.InitializeSimulation = lambda part: None
    error = refused(body(nx, "Lid", nx.lid.ref), "NX_WRONG_PART_CONTEXT")
    assert "displayed" in error["hint"] and nx.commits == []
