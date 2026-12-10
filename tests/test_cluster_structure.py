"""Exercise the actual dashboard component and the stored graph read path."""

from pathlib import Path

from apitofsim.workflow import SuperClusterDatabase
from playwright.sync_api import expect

from vms.app import templates
from vms.cluster_info import cluster_displays, detail_structures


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
            content_type="text/html",
            body=f"""<div x-data="{{current_cluster:{cluster_id}, showDiagram:true, preferredDiagramMode:null}}">{panel}</div>""",
        ),
    )
    page.route(
        "**/fragments/cluster-structure/*",
        lambda route: route.fulfill(content_type="text/html", body=content),
    )
    page.goto("http://viewer.test/")
    page.add_style_tag(path=str(static / "index.css"))
    page.add_script_tag(path=str(static / "index.js"))
    expect(
        page.get_by_role("button", name="Constituents", exact=True)
    ).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_role("button", name="Cluster coordinates")).to_have_attribute(
        "aria-pressed", "true"
    )
    canvas = page.locator("canvas")
    expect(canvas).to_be_visible()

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
    expect(tip).to_have_text("Constituent atoms mapped by proximity.")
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
    bonds = expanded.get_by_role("group", name="Bonds")
    bounds = bonds.bounding_box()
    assert bounds["x"] <= 8 and bounds["y"] <= 8
    expect(canvas).to_have_css("width", f"{page.viewport_size['width']}px")
    expect(canvas).to_have_css("height", f"{page.viewport_size['height']}px")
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
        assert cells.all_text_contents()[1:5] == [
            "Names",
            "Molecules",
            "SMILES",
            "Atomic mass",
        ]
        pills = table.get_by_role("row", name="Molecules").locator("molecule-pill")
        expect(pills).to_have_text(
            [part["text"] for part in views[basis]["molecules"]["constituents"]]
        )

    check_rows("constituents")
    original = positions()
    page.get_by_role("button", name="Geometry", exact=True).click()
    expect(page.get_by_role("button", name="Geometry", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )
    check_rows("geometry")
    expect(heading).to_have_text(title)
    assert original == positions()
    smiles = views["geometry"]["smiles"]
    expect(page.locator("code:visible")).to_have_text(smiles)
    page.get_by_role("button", name="Molecule coordinates").click()
    page.wait_for_function(
        "(old)=>JSON.stringify(document.querySelector('canvas')._3dmol_viewer.getModel().selectedAtoms({}).map(a=>[a.elem,a.x,a.y,a.z]).sort())!==JSON.stringify(old)",
        arg=original,
    )
    expect(page.locator("code:visible")).to_have_text(smiles)
    page.get_by_role("button", name="2D", exact=True).click()
    expect(
        page.locator("svg:visible").filter(has_not=page.locator("use"))
    ).to_be_visible()
    expect(page.get_by_role("button", name="Cluster coordinates")).to_be_hidden()
    fullscreen.click()
    expect(fullscreen).to_have_attribute("aria-pressed", "true")
    page.get_by_role("button", name="Hide diagram").click()
    expect(expanded).to_have_count(0)
    show = page.get_by_role("button", name="Show diagram")
    expect(show).to_be_focused()
    show.click()
    expect(page.get_by_role("button", name="Hide diagram")).to_be_focused()
