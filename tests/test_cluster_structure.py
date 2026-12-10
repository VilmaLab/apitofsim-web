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
        views, blocks = detail_structures(db, cluster_id, declared)
    modes = {basis: ["3D", *view["pictures"]] for basis, view in views.items()}
    content = templates.env.get_template("settings/_cluster_structures.html").render(
        views=views, blocks=blocks, modes=modes, declared=declared
    )
    static = Path(__file__).resolve().parents[1] / "src/vms/static"
    page.set_content(
        """<div x-data="{showDiagram:true, preferredDiagramMode:null}">"""
        + content
        + "</div>"
    )
    page.add_style_tag(path=str(static / "index.css"))
    page.add_script_tag(path=str(static / "index.js"))
    expect(
        page.get_by_role("button", name="Bonds from constituents")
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

    def positions():
        return canvas.evaluate(
            "(c)=>c._3dmol_viewer.getModel().selectedAtoms({}).map(a=>[a.elem,a.x,a.y,a.z]).sort()"
        )

    original = positions()
    page.get_by_role("button", name="Bonds from geometry").click()
    expect(page.get_by_role("button", name="Bonds from geometry")).to_have_attribute(
        "aria-pressed", "true"
    )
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
    page.get_by_role("button", name="Hide diagram").click()
    show = page.get_by_role("button", name="Show diagram")
    expect(show).to_be_focused()
    show.click()
    expect(page.get_by_role("button", name="Hide diagram")).to_be_focused()
