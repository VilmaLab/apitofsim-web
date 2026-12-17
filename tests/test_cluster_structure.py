"""Exercise the actual dashboard component and the stored graph read path."""

from pathlib import Path

from apitofsim.workflow import SuperClusterDatabase
from apitofsim.workflow.structures import cluster_structures
from playwright.sync_api import expect
from rdkit import Chem

from vms.app import templates
from vms.cluster_info import cluster_displays, constituent_overlay, detail_structures


def test_switch_coordinates_and_bonds(page, test_db):
    with SuperClusterDatabase(test_db, ase=True, readonly=True) as db:
        cluster_id = db.db.execute("select cluster_id from pathway limit 1").fetchone()[
            0
        ]
        declared = cluster_displays(db.db, [cluster_id])[cluster_id]
        views, blocks = detail_structures(db, cluster_id)
    modes = {basis: ["3D", *view["pictures"]] for basis, view in views.items()}
    content = templates.env.get_template("settings/_cluster_structures.html").render(
        views=views,
        blocks=blocks,
        modes=modes,
        declared=declared,
        cluster_id=cluster_id,
    )
    static = Path(__file__).resolve().parents[1] / "src/vms/static"
    panel = (
        templates.env.get_template("settings/_render_pathways.html")
        .make_module({"primary_cluster": None})
        .cluster_details(dict(id=cluster_id, display=declared, electronic_energy=0))
    )
    page.route(
        "http://viewer.test/",
        lambda route: route.fulfill(
            content_type="text/html; charset=utf-8",
            body=f"""<div x-data="{{current_cluster:{cluster_id}, showDiagram:true, preferredDiagramMode:null}}">{panel}</div>""",
        ),
    )
    page.route(
        "**/fragments/cluster-structure/*",
        lambda route: route.fulfill(
            content_type="text/html; charset=utf-8", body=content
        ),
    )
    page.goto("http://viewer.test/")
    page.add_style_tag(path=str(static / "index.css"))
    page.add_script_tag(path=str(static / "index.js"))
    representation = page.get_by_role("group", name="Representation")
    expect(representation).to_be_hidden()
    overlay = page.get_by_role("checkbox", name="Show constituents")
    expect(overlay).to_be_checked()
    expect(page.get_by_role("button", name="Cluster coordinates")).to_have_attribute(
        "aria-pressed", "true"
    )
    canvas = page.locator("canvas")
    expect(canvas).to_be_visible()

    def scene():
        return canvas.evaluate("""c => {
            const v = c._3dmol_viewer;
            return [v.getView(), v.getModel().selectedAtoms({}).map(a => [a.x,a.y,a.z,a.bonds])];
        }""")

    original_scene = scene()
    assert original_scene[1][4][3] == [0]
    h = page.get_by_role("button", name="H5", exact=True)
    marker = canvas.evaluate("""c => {
        const viewer = c._3dmol_viewer;
        return viewer.modelToScreen(viewer.getModel().selectedAtoms({})[4]);
    }""")
    page.mouse.move(marker["x"], marker["y"])
    expect(page.get_by_text("Declared sulfuric acid", exact=False)).to_be_visible()
    page.mouse.click(marker["x"], marker["y"])
    expect(h).to_have_attribute("aria-pressed", "true")
    page.mouse.move(0, 0)
    expect(page.get_by_text("Geometry ammonium", exact=False)).to_contain_text(
        "N–H 1.08 Å"
    )
    legend = page.get_by_role("group", name="Declared constituents")
    acid = legend.get_by_role("button").nth(1)
    acid.hover()
    page.wait_for_function(
        "() => document.querySelector('canvas')._3dmol_viewer.shapes.length === 2"
    )
    acid.click()
    expect(acid).to_have_attribute("aria-pressed", "true")
    expect(h).to_have_attribute("aria-pressed", "false")
    overlay.uncheck()
    expect(legend).to_be_hidden()
    assert scene() == original_scene
    overlay.check()
    assert scene() == original_scene

    controls = page.get_by_role("group", name="Diagram controls")
    coordinates = page.get_by_role("group", name="Coordinates")
    diagram = canvas.bounding_box()
    top = controls.bounding_box()
    bottom = coordinates.bounding_box()
    assert 0 <= top["y"] - diagram["y"] <= 8
    assert 0 <= diagram["x"] + diagram["width"] - top["x"] - top["width"] <= 8
    assert 0 <= bottom["x"] - diagram["x"] <= 8
    assert 0 <= diagram["y"] + diagram["height"] - bottom["y"] - bottom["height"] <= 8

    warning = page.get_by_role(
        "button", name="More information about proximity mapping"
    )
    tip = page.get_by_role("tooltip")
    expect(tip).to_be_hidden()
    warning.hover()
    expect(tip).to_contain_text("Constituent atoms mapped by proximity.")
    page.keyboard.press("Escape")
    expect(tip).to_be_hidden()
    warning.focus()
    expect(tip).to_be_visible()
    page.get_by_role("button", name="Molecule coordinates").click()
    expect(warning).to_be_hidden()
    page.get_by_role("button", name="Cluster coordinates").click()

    fullscreen = controls.get_by_role("button", name="Fullscreen")
    fullscreen.click()
    expect(fullscreen).to_have_attribute("aria-pressed", "true")
    expanded = page.locator(":fullscreen")
    expect(expanded.get_by_role("group", name="Coordinates")).to_be_visible()
    expect(
        expanded.get_by_role("button", name="More information about proximity mapping")
    ).to_be_visible()
    expect(expanded.get_by_role("checkbox", name="Show constituents")).to_be_visible()
    expect(canvas).to_have_css("width", f"{page.viewport_size['width']}px")
    assert canvas.bounding_box()["height"] >= page.viewport_size["height"] * 0.8
    fullscreen.click()
    expect(expanded).to_have_count(0)
    expect(canvas).to_have_css("width", f"{diagram['width']}px")

    def positions():
        return canvas.evaluate(
            "(c)=>c._3dmol_viewer.getModel().selectedAtoms({}).map(a=>[a.elem,a.x,a.y,a.z]).sort()"
        )

    heading = page.get_by_role("heading")
    expect(heading.locator("molecule-pill")).to_have_count(
        len(declared["constituents"])
    )
    title = heading.text_content()
    assert declared["name"] not in title
    table = page.get_by_role("table")

    def check_rows(basis):
        cells = table.locator("tr:visible > td:first-child")
        expect(cells.nth(2)).to_have_text(
            "Geometry-derived molecules" if basis == "geometry" else "Molecules"
        )
        assert cells.all_text_contents()[1:5] == [
            "Names",
            "Geometry-derived molecules" if basis == "geometry" else "Molecules",
            "SMILES",
            "Atomic mass",
        ]
        pills = table.get_by_role("row", name="molecules").locator("molecule-pill")
        expect(pills).to_have_text(
            [part["text"] for part in views[basis]["molecules"]["constituents"]]
        )

    check_rows("geometry")
    original = positions()
    smiles = views["geometry"]["smiles"]
    expect(page.locator("code:visible")).to_have_text(smiles)
    page.get_by_role("button", name="Molecule coordinates").click()
    page.wait_for_function(
        "(old)=>JSON.stringify(document.querySelector('canvas')._3dmol_viewer.getModel().selectedAtoms({}).map(a=>[a.elem,a.x,a.y,a.z]).sort())!==JSON.stringify(old)",
        arg=original,
    )
    expect(page.locator("code:visible")).to_have_text(smiles)
    page.get_by_role("button", name="Constituents", exact=True).click()
    check_rows("constituents")
    expect(heading).to_have_text(title)
    page.get_by_role("button", name="Cluster coordinates").click()
    expect(representation).to_be_hidden()
    check_rows("geometry")
    assert original == positions()
    page.get_by_role("button", name="2D", exact=True).click()
    check_rows("constituents")
    expect(
        page.locator("svg:visible").filter(has_not=page.locator("use"))
    ).to_be_visible()
    expect(page.get_by_role("button", name="Cluster coordinates")).to_be_hidden()
    page.get_by_role("button", name="ACS", exact=True).click()
    page.get_by_role("button", name="Geometry", exact=True).click()
    check_rows("geometry")
    fullscreen.click()
    expect(fullscreen).to_have_attribute("aria-pressed", "true")
    page.get_by_role("button", name="Hide diagram").click()
    expect(expanded).to_have_count(0)
    show = page.get_by_role("button", name="Show diagram")
    expect(show).to_be_focused()
    show.click()
    expect(page.get_by_role("button", name="Hide diagram")).to_be_focused()


def test_multiple_assignments():
    nominal = Chem.AddHs(Chem.MolFromSmiles("Cl.Cl.N.N"))
    mol = Chem.AddHs(Chem.MolFromSmiles("[Cl-].[Cl-].[NH4+].[NH4+]"))
    mol.AddConformer(Chem.Conformer(mol.GetNumAtoms()))
    declared = dict(
        graph=Chem.MolToMolBlock(nominal),
        constituents=[dict(count=2), dict(count=2)],
        provenance=dict(mapping="supplied"),
        atom_map=[0, 1, 2, 3, 4, 8, 5, 6, 7, 9, 10, 11],
    )
    geometry = dict(atom_map=list(range(12)), constituents=[])
    overlay = constituent_overlay(declared, geometry, mol)
    assert overlay["groups"][0] == [0, 4, 1, 8]
    assert [h["index"] for h in overlay["changes"]] == [4, 8]
    assert not overlay["proximity"]


def test_unmapped_constituents(test_db, monkeypatch):
    with SuperClusterDatabase(test_db, ase=True, readonly=True) as db:
        cluster_id = db.db.execute(
            "select id from cluster where common_name='1SA_neutral'"
        ).fetchone()[0]
        graphs = cluster_structures(db.db, cluster_id)
        views, blocks = detail_structures(db, cluster_id)
        assert views["geometry"]["overlay"]["changes"] == []
        assert "cluster" not in blocks["constituents"]
        monkeypatch.setattr("vms.cluster_info.cluster_structures", lambda *_: graphs)
        graphs["constituents"]["atom_map"] = None
        views, blocks = detail_structures(db, cluster_id)
        assert views["geometry"]["overlay"] is None
        assert "cluster" in blocks["geometry"]
        del graphs["geometry"]
        _, blocks = detail_structures(db, cluster_id)
        assert set(blocks["constituents"]) == {"molecule"}
