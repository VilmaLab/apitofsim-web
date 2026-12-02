from pathlib import Path

import duckdb
import numpy as np
import pytest
from ase import Atoms
from ase.db import connect
from playwright.sync_api import expect
from rdkit import Chem

from vms import cluster_info
from vms.app import templates
from vms.cluster_structure import (
    CONSTITUENTS_KEY,
    STRUCTURE_KEY,
    prepare_cluster_structures,
)


@pytest.fixture
def cluster_database(tmp_path):
    ase_db = connect(tmp_path / "ase.sqlite.db")
    nitrate = Atoms(
        "NO3",
        positions=[(0, 0, 3), (1.24, 0, 3), (-0.62, 1.07, 3), (-0.62, -1.07, 3)],
    )
    ase_db.write(nitrate, data={"source": "nitrate fixture"})
    ase_db.write(Atoms("Br", positions=[(2, 4, 6)]))
    with duckdb.connect(tmp_path / "database.duckdb") as db:
        db.execute(
            "CREATE TABLE cluster (id INTEGER, common_name VARCHAR, "
            "ase_mol_id INTEGER, charge INTEGER)"
        )
        db.execute(
            "INSERT INTO cluster VALUES (10, 'Nitrate', 1, -1), (20, 'Bromide', 2, -1)"
        )
    return ase_db


def test_prepared_structures_supply_the_3d_molblock(
    tmp_path, cluster_database, monkeypatch
):
    assert prepare_cluster_structures(tmp_path) == 2
    assert prepare_cluster_structures(tmp_path) == 2

    def unexpected_inference(*args):
        pytest.fail("A prepared row should use stored molecular structure")

    monkeypatch.setattr(cluster_info, "infer_structure", unexpected_inference)
    for ase_id, bonds in ((1, 3), (2, 0)):
        row = cluster_database.get(ase_id)
        assert len(row.data[STRUCTURE_KEY]["bonds"]) == bonds
        cluster = {"ase_mol_id": ase_id, "charge": -1}
        cluster_info.enrich_cluster(cluster_database, cluster)
        assert cluster["has_rdkit"]
        assert cluster["rd_svg"]
        molecule = Chem.MolFromMolBlock(cluster["rd_molblock"], removeHs=False)
        assert Chem.GetFormalCharge(molecule) == -1
        assert molecule.GetNumBonds() == bonds
        assert molecule.GetConformer().Is3D()
        np.testing.assert_allclose(
            molecule.GetConformer().GetPositions(), row.positions
        )
    assert cluster_database.get(1).data["source"] == "nitrate fixture"
    assert cluster_database.get(1).data[CONSTITUENTS_KEY] == [
        {"formula": "NO3", "charge": -1, "common_name": "nitrate", "count": 1}
    ]


def test_charge_validation_happens_before_writes(tmp_path, cluster_database):
    cluster_database.update(
        2, data={STRUCTURE_KEY: {"bonds": [], "formal_charges": [0]}}
    )
    with pytest.raises(
        ValueError, match=r"Cluster 20 \(Bromide\).*sum to 0, expected -1"
    ):
        prepare_cluster_structures(tmp_path)
    assert STRUCTURE_KEY not in cluster_database.get(1).data
    assert CONSTITUENTS_KEY not in cluster_database.get(1).data


def test_unresolved_parent_uses_bond_orders_from_a_fragmentation_product(
    tmp_path, cluster_database, monkeypatch
):
    ethene = Atoms(
        "C2H4",
        positions=[
            (-0.67, 0, 0),
            (0.67, 0, 0),
            (-1.20, 0.94, 0),
            (-1.20, -0.94, 0),
            (1.20, 0.94, 0),
            (1.20, -0.94, 0),
        ],
    )
    structure = {
        "bonds": [[0, 1, 2], [0, 2, 1], [0, 3, 1], [1, 4, 1], [1, 5, 1]],
        "formal_charges": [0] * 6,
    }
    product = cluster_database.write(ethene, data={STRUCTURE_KEY: structure})
    parent = cluster_database.write(ethene + Atoms("Br", positions=[(0, 0, 5)]))
    with duckdb.connect(tmp_path / "database.duckdb") as db:
        db.execute(
            "INSERT INTO cluster VALUES (30, 'Ethene', ?, 0), (40, 'Cluster', ?, -1)",
            [product, parent],
        )
        db.execute(
            "CREATE TABLE pathway (cluster_id INTEGER, product1_id INTEGER, product2_id INTEGER)"
        )
        db.execute("INSERT INTO pathway VALUES (40, 30, 20)")

    def unexpected_fallback(*args, **kwargs):
        pytest.fail("The validated product supplies the parent fragment's bond orders")

    monkeypatch.setattr(
        "vms.cluster_structure.rdDetermineBonds.DetermineBondOrders",
        unexpected_fallback,
    )
    assert prepare_cluster_structures(tmp_path) == 4
    assert cluster_database.get(product).data[STRUCTURE_KEY] == structure
    assert cluster_database.get(parent).data[STRUCTURE_KEY] == {
        **structure,
        "formal_charges": [0] * 6 + [-1],
    }


def test_rdkit_3d_viewer_loads_the_legacy_cluster_geometry(page, cluster_database):
    cluster = {"id": 1, "ase_mol_id": 1, "charge": -1}
    cluster_info.enrich_cluster(cluster_database, cluster)
    template = templates.env.get_template("settings/_render_pathways.html")
    module = template.make_module({"primary_cluster": None})
    diagram = module.cluster_diagram(cluster)
    other_diagram = module.cluster_diagram(
        dict(cluster, id=2, rd_molblock=None, rd_svgacs=None)
    )
    static = Path(__file__).resolve().parents[1] / "src/vms/static"
    page.route(
        "http://testserver/index.js",
        lambda route: route.fulfill(path=static / "index.js"),
    )
    page.route(
        "http://testserver/index.css",
        lambda route: route.fulfill(path=static / "index.css"),
    )
    page.route(
        "http://testserver/",
        lambda route: route.fulfill(
            body=f"""<!doctype html><html><head>
                <link rel="stylesheet" href="/index.css">
                <script src="/index.js" defer></script>
                </head><body>
                <div x-data="{{ showDiagram: true, preferredDiagramMode: null, current: 1 }}">
                    <button @click="current = 1">First cluster</button>
                    <button @click="current = 2">Second cluster</button>
                    <div id="first-cluster" x-show="current === 1">{diagram}</div>
                    <div id="second-cluster" x-show="current === 2">{other_diagram}</div>
                </div>
                </body>""",
        ),
    )
    page.goto("http://testserver/")
    canvas = page.locator("#viewer-rdkit-1 canvas")
    expect(canvas).to_be_visible()
    atoms = canvas.evaluate(
        "(canvas) => canvas._3dmol_viewer.getModel().selectedAtoms({})"
        ".map(({x,y,z,bonds}) => [x,y,z,bonds.length])"
    )
    np.testing.assert_allclose(
        atoms,
        [[0, 0, 3, 3], [1.24, 0, 3, 1], [-0.62, 1.07, 3, 1], [-0.62, -1.07, 3, 1]],
    )
    diagram_svg = page.locator('[x-show^="diagramMode"] > svg:visible')
    page.get_by_role("button", name="2D", exact=True).click()
    expect(canvas).to_be_hidden()
    svg_size = diagram_svg.bounding_box()
    assert svg_size["width"] > 0
    page.get_by_role("button", name="ACS", exact=True).click()
    assert diagram_svg.bounding_box() == svg_size
    page.get_by_role("button", name="Hide diagram").click()
    expect(diagram_svg).to_be_hidden()
    page.get_by_role("button", name="Show diagram").click()
    expect(diagram_svg).to_be_visible()
    page.get_by_role("button", name="Hide diagram").click()
    page.get_by_role("button", name="Second cluster").click()
    second = page.locator("#second-cluster")
    expect(second.get_by_role("button", name="Show diagram")).to_be_visible()
    second.get_by_role("button", name="Show diagram").click()
    expect(second.get_by_role("button", name="2D", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )
    page.get_by_role("button", name="First cluster").click()
    expect(page.get_by_role("button", name="ACS", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )
    page.get_by_role("button", name="3D", exact=True).click()
    expect(canvas).to_be_visible()
