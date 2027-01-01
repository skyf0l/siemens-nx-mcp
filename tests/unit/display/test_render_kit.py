"""Visual materials and decals on an NX installed without its rendering kit (UGPHOTO)."""

import pytest

from tests.kit import NXException, run
from tests.kit.kernel import services
from tests.unit.display import support
from tests.unit.display.support import make_library, visual_nx


@pytest.fixture
def nokit(tmp_path, monkeypatch):
    base = tmp_path / "nx"
    names = base / "UGII" / "visualization" / "SVM" / "Materials" / "Woods"
    names.mkdir(parents=True)
    (names / "Teak.svm").write_text("svm", encoding="utf-8")
    monkeypatch.setenv("UGII_BASE_DIR", str(base))
    nx = visual_nx()
    block = nx.block(100, 60, 20)
    image = services(nx).root / "images" / "logo.png"
    image.parent.mkdir(parents=True, exist_ok=True)
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    return nx, block, image


def _no_library(name):
    raise NXException(1, "Invalid attempt to load library")


def test_material_without_kit(nokit):
    nx, block, _ = nokit
    nx.part.VisualMaterialCollection.CreateMaterial = _no_library
    out = run(nx, "nx_set_visual_material", objects=[block.ref], material="teak")
    assert out.error["code"] == "NX_CATALOG_UNAVAILABLE" and "UGPHOTO" in out.error["message"]
    assert out.mutation_outcome in ("not_started", "rolled_back")


def test_decal_without_kit(nokit, monkeypatch):
    nx, block, image = nokit
    monkeypatch.setattr(support.StickerBuilder, "Commit", lambda self: None)
    out = run(nx, "nx_create_decal", face=block.faces[0].ref, image=str(image), width=10)
    assert out.error["code"] == "NX_CATALOG_UNAVAILABLE", out.error
    assert out.mutation_outcome in ("not_started", "rolled_back")


def test_remove_and_read_without_kit(nokit):
    nx, block, image = nokit
    materials = nx.part.VisualMaterialCollection
    made = materials.CreateMaterial("Teak")[0]
    materials.AssignMaterial(made, [block])
    nx.part.VisualMaterialCollection.CreateMaterial = _no_library
    got = run(nx, "nx_get_visual_material", objects=[block.ref])
    assert got.ok and got.data["objects"][0]["material"] == "Teak"
    assert run(nx, "nx_list_visual_materials").data["in_part"][0]["name"] == "Teak"
    gone = run(nx, "nx_set_visual_material", objects=[block.ref], remove=True)
    assert gone.ok, gone.error


def test_base_unset_is_not_refused(nokit, monkeypatch):
    nx, block, image = nokit
    monkeypatch.delenv("UGII_BASE_DIR")
    out = run(nx, "nx_create_decal", face=block.faces[0].ref, image=str(image), width=10, height=5)
    assert out.ok, out.error


def test_a_stale_base_dir_where_nx_works_is_not_refused(nokit, monkeypatch, tmp_path):
    nx, block, image = nokit
    monkeypatch.setenv("UGII_BASE_DIR", str(tmp_path / "gone"))
    out = run(nx, "nx_create_decal", face=block.faces[0].ref, image=str(image), width=10, height=5)
    assert out.ok, out.error


def test_material_already_in_the_part_without_kit(nokit):
    nx, block, _ = nokit
    nx.part.VisualMaterialCollection.CreateMaterial("Teak")
    out = run(nx, "nx_set_visual_material", objects=[block.ref], material="Teak")
    assert out.ok, out.error


def test_delete_decal_without_kit(nokit, monkeypatch):
    nx, block, image = nokit
    monkeypatch.setenv("UGII_BASE_DIR", str(make_library(services(nx).root / "k")))
    out = run(nx, "nx_create_decal", face=block.faces[0].ref, image=str(image), width=10, height=5)
    assert out.ok, out.error
    monkeypatch.setenv("UGII_BASE_DIR", str(services(nx).root))
    assert run(nx, "nx_delete_decal", names=[out.data["decal"]["name"]]).ok
