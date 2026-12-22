"""Exercise the actual dashboard component and the stored graph read path."""

from importlib.resources import files
from pathlib import Path

from apitofsim.workflow import SuperClusterDatabase
from apitofsim.workflow.structures import cluster_structures
from playwright.sync_api import expect
from rdkit import Chem

from vms.app import templates
from vms.cluster_info import cluster_displays, constituent_overlay, detail_structures


def open_structure(page, test_db, name):
    with SuperClusterDatabase(test_db, ase=True, readonly=True) as db:
        cluster_id = db.db.execute(
            "select id from cluster where common_name=?", [name]
        ).fetchone()[0]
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
    page.add_script_tag(
        path=str(files("apitofresview") / "static/components/molecule-pill.js")
    )
    page.add_script_tag(path=str(static / "index.js"))
    expect(page.locator("canvas")).to_be_visible()
    return declared, views


def test_equivalent_representations(page, test_db):
    _, views = open_structure(page, test_db, "1A_1SA_negative")
    assert views["geometry"]["smiles"] == views["constituents"]["smiles"]
    page.get_by_role("button", name="Molecule coordinates").click()
    expect(page.get_by_role("group", name="Representation")).to_be_hidden()
    page.get_by_role("button", name="2D", exact=True).click()
    expect(page.get_by_role("group", name="Representation")).to_be_hidden()
    assert page.locator("tr:visible > td:first-child").all_text_contents()[1:4] == [
        "Molecules",
        "SMILES",
        "Atomic mass",
    ]
    expect(page.locator("code")).to_have_text(views["geometry"]["smiles"])


def test_switch_coordinates_and_bonds(page, test_db):
    declared, views = open_structure(page, test_db, "1A_2SA_negative")
    representation = page.get_by_role("group", name="Representation")
    expect(representation).to_be_hidden()
    overlay = page.get_by_role("group", name="Overlay")
    constituents = overlay.get_by_role("button", name="Constituents")
    expect(constituents).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_role("button", name="Cluster coordinates")).to_have_attribute(
        "aria-pressed", "true"
    )
    canvas = page.locator("canvas")

    def scene():
        return canvas.evaluate("""c => {
            const v = c._3dmol_viewer;
            return [v.getView(), v.getModel().selectedAtoms({}).map(a => [a.x,a.y,a.z,a.bonds])];
        }""")

    original_scene = scene()
    # H5 has an N–H stick but belongs to the acid envelope via its nominal O–H bond.
    assert original_scene[1][4][3] == [0]
    acid_copy = views["geometry"]["overlay"]["groups"][1][0]
    ids = acid_copy["indices"]
    assert any({ids[i], ids[j]} == {4, 6} for i, j in acid_copy["bonds"])
    legend = page.get_by_role("group", name="Declared constituents")

    def visible_shapes(count):
        page.wait_for_function(
            "n => document.querySelector('canvas')._3dmol_viewer.shapes.filter(s => !s.hidden).length === n",
            arg=count,
            timeout=5000,
        )

    visible_shapes(3)

    viewport = page.viewport_size
    page.set_viewport_size({"width": 320, "height": 680})
    box = overlay.bounding_box()
    key = legend.bounding_box()
    assert box["x"] + box["width"] <= key["x"]
    assert key["x"] + key["width"] <= 320
    page.set_viewport_size(viewport)
    acid = legend.get_by_role("button").nth(1)
    acid.hover()
    visible_shapes(1)
    acid.click()
    expect(acid).to_have_attribute("aria-pressed", "true")
    overlay.get_by_role("button", name="None").click()
    expect(legend).to_be_hidden()
    visible_shapes(0)
    assert scene() == original_scene
    expect(overlay.get_by_role("button")).to_have_text(["None", "Constituents"])
    constituents.click()
    visible_shapes(3)
    assert scene() == original_scene

    controls = page.get_by_role("group", name="Diagram controls")
    coordinates = page.get_by_role("group", name="Coordinates")
    diagram = canvas.bounding_box()
    top = controls.bounding_box()
    bottom = coordinates.bounding_box()
    upper = overlay.bounding_box()
    assert upper["x"] == bottom["x"]
    assert 0 < bottom["y"] - upper["y"] - upper["height"] <= 8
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
    expect(overlay).to_be_hidden()
    page.get_by_role("button", name="Cluster coordinates").click()

    fullscreen = controls.get_by_role("button", name="Fullscreen")
    fullscreen.click()
    expect(fullscreen).to_have_attribute("aria-pressed", "true")
    expanded = page.locator(":fullscreen")
    expect(expanded.get_by_role("group", name="Coordinates")).to_be_visible()
    expect(
        expanded.get_by_role("button", name="More information about proximity mapping")
    ).to_be_visible()
    expect(expanded.get_by_role("group", name="Overlay")).to_be_visible()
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

    def check_rows():
        cells = table.locator("tr:visible > td:first-child:not([colspan])")
        assert cells.all_text_contents()[:5] == [
            "Molecules (geometry)",
            "Molecules (constituents)",
            "SMILES (geometry)",
            "SMILES (constituents)",
            "Atomic mass",
        ]
        for basis in ("geometry", "constituents"):
            row = table.get_by_role("row", name=f"Molecules ({basis})")
            expect(row.locator("molecule-pill")).to_contain_text(
                [part["text"] for part in views[basis]["molecules"]["constituents"]]
            )
            row = table.get_by_role("row", name=f"SMILES ({basis})")
            expect(row.locator("code")).to_have_text(views[basis]["smiles"])

    check_rows()
    original = positions()
    page.get_by_role("button", name="Molecule coordinates").click()
    page.wait_for_function(
        "(old)=>JSON.stringify(document.querySelector('canvas')._3dmol_viewer.getModel().selectedAtoms({}).map(a=>[a.elem,a.x,a.y,a.z]).sort())!==JSON.stringify(old)",
        arg=original,
    )
    upper = representation.bounding_box()
    lower = coordinates.bounding_box()
    assert upper["x"] == lower["x"]
    assert 0 < lower["y"] - upper["y"] - upper["height"] <= 8
    page.get_by_role("button", name="Constituents", exact=True).click()
    check_rows()
    assert heading.text_content() == title
    page.get_by_role("button", name="Cluster coordinates").click()
    expect(representation).to_be_hidden()
    check_rows()
    assert original == positions()
    page.get_by_role("button", name="2D", exact=True).click()
    check_rows()
    expect(
        page.locator("svg:visible").filter(has_not=page.locator("use"))
    ).to_be_visible()
    expect(coordinates).to_be_hidden()
    expect(representation.get_by_role("button", name="Constituents")).to_have_attribute(
        "aria-pressed", "true"
    )
    assert representation.bounding_box()["y"] == lower["y"]
    page.get_by_role("button", name="ACS", exact=True).click()
    page.get_by_role("button", name="Geometry", exact=True).click()
    check_rows()
    fullscreen.click()
    expect(fullscreen).to_have_attribute("aria-pressed", "true")
    page.get_by_role("button", name="Hide diagram").click()
    expect(expanded).to_have_count(0)
    expect(representation).to_be_hidden()
    check_rows()
    show = page.get_by_role("button", name="Show diagram")
    expect(show).to_be_focused()
    for width in (viewport["width"], 320):
        page.set_viewport_size({"width": width, "height": viewport["height"]})
        title_box = heading.bounding_box()
        button_box = show.bounding_box()
        assert button_box["y"] == title_box["y"]
        assert button_box["x"] >= title_box["x"] + title_box["width"]
        assert button_box["x"] + button_box["width"] == width
    show.click()
    expect(page.get_by_role("button", name="Hide diagram")).to_be_focused()


def test_separate_molecule_copies():
    nominal = Chem.AddHs(Chem.MolFromSmiles("Cl.Cl.N.N"))
    declared = dict(
        graph=Chem.MolToMolBlock(nominal),
        constituents=[dict(count=2), dict(count=2)],
        provenance=dict(mapping="supplied"),
        atom_map=[0, 1, 2, 3, 4, 8, 5, 6, 7, 9, 10, 11],
    )
    geometry = dict(atom_map=list(range(12)), constituents=[])
    overlay = constituent_overlay(declared, geometry)
    assert overlay["groups"][0] == [
        dict(indices=[0, 4], bonds=[(0, 1)]),
        dict(indices=[1, 8], bonds=[(0, 1)]),
    ]
    assert [copy["indices"] for copy in overlay["groups"][1]] == [
        [2, 5, 6, 7],
        [3, 9, 10, 11],
    ]
    assert not overlay["proximity"]


def test_unmapped_constituents(test_db, monkeypatch):
    with SuperClusterDatabase(test_db, ase=True, readonly=True) as db:
        cluster_id = db.db.execute(
            "select id from cluster where common_name='1SA_neutral'"
        ).fetchone()[0]
        graphs = cluster_structures(db.db, cluster_id)
        views, blocks = detail_structures(db, cluster_id)
        assert len(views["geometry"]["overlay"]["groups"]) == 1
        assert "cluster" not in blocks["constituents"]
        monkeypatch.setattr("vms.cluster_info.cluster_structures", lambda *_: graphs)
        graphs["constituents"]["atom_map"] = None
        views, blocks = detail_structures(db, cluster_id)
        assert views["geometry"]["overlay"] is None
        assert "cluster" in blocks["geometry"]
        del graphs["geometry"]
        _, blocks = detail_structures(db, cluster_id)
        assert set(blocks["constituents"]) == {"molecule"}


def test_molecule_tooltip(page, test_db):
    open_structure(page, test_db, "1A_2SA_negative")
    tip = page.get_by_role("tooltip")
    canvas = page.locator("canvas")

    def check(name, formula):
        expect(tip).to_be_visible()
        expect(tip).to_contain_text(name)
        pill = tip.locator("molecule-pill:visible")
        expect(pill).to_contain_text(formula)
        expect(pill).to_have_attribute("count", "1")

    def hover_atom(index, dx=0):
        pos = canvas.evaluate(
            """(c,i) => {
            const v = c._3dmol_viewer;
            return v.modelToScreen(v.getModel().selectedAtoms({})[i]);
        }""",
            index,
        )
        page.mouse.move(pos["x"] + dx, pos["y"])

    hover_atom(0)
    check("ammonium", "NH₄⁺")
    hover_atom(4, 14)  # Inside the envelope but outside the stick.
    expect(tip).to_be_hidden()
    hover_atom(4)
    check("ammonium", "NH₄⁺")
    page.keyboard.press("Escape")
    expect(tip).to_be_hidden()
    hover_atom(5)
    check("bisulfate", "HSO₄⁻")
    page.mouse.move(0, 0)
    expect(tip).to_be_hidden()
    page.get_by_role("button", name="2D", exact=True).click()

    def picture(basis, mode):
        return page.locator(f'[data-picture="{basis}-{mode}"]')

    picture("geometry", "2D").locator(".atom-selector.atom-0").hover()
    check("ammonium", "NH₄⁺")
    page.get_by_role("button", name="Constituents", exact=True).click()
    picture("constituents", "2D").locator(".atom-selector.atom-0").hover()
    check("bisulfate", "HSO₄⁻")
    page.get_by_role("button", name="ACS", exact=True).click()
    picture("constituents", "ACS").locator(".bond-selector.bond-0").hover(timeout=4000)
    check("bisulfate", "HSO₄⁻")
    page.get_by_role("button", name="3D", exact=True).click()
    page.get_by_role("button", name="Molecule coordinates").click()
    expect(
        page.get_by_role("button", name="Constituents", exact=True)
    ).to_have_attribute("aria-pressed", "true")
    page.wait_for_function(
        "() => document.querySelector('canvas')._3dmol_viewer.getModel().selectedAtoms({})[0].elem === 'O'",
        timeout=4000,
    )
    hover_atom(0)
    check("bisulfate", "HSO₄⁻")
