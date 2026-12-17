from collections import Counter

from apitofsim.workflow.structures import (
    cluster_annotations,
    cluster_structures,
    structure_molecule,
)
from rdkit import Chem
from rdkit.Chem import Draw, rdDepictor

SUBSCRIPTS = str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")
SUPERSCRIPTS = str.maketrans("0123456789+-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻")


def formula_text(formula, charge):
    magnitude = str(abs(charge)) if abs(charge) > 1 else ""
    sign = "+" if charge > 0 else "-" if charge < 0 else ""
    return formula.translate(SUBSCRIPTS) + (magnitude + sign).translate(SUPERSCRIPTS)


def cluster_display(name, constituents=(), source=None, variant=None):
    parts = [
        {**part, "text": formula_text(part["formula"], part["charge"])}
        for part in constituents
    ]
    text = " · ".join(
        part["text"] + (f" ×{part['count']}" if part["count"] > 1 else "")
        for part in parts
    )
    return dict(
        name=name,
        text=text or name,
        constituents=parts,
        source=source or "Unknown source",
        variant=(variant or {}).get("label"),
    )


def display_text(display):
    extra = " · ".join(filter(None, (display["variant"], display.get("record"))))
    return f"{display['text']} ({extra})" if extra else display["text"]


def cluster_displays(connection, ids=None, *, separate_sources=False):
    displays = {
        i: cluster_display(**annotation)
        for i, annotation in cluster_annotations(connection, ids).items()
    }

    def key(d):
        return d["text"], d["variant"], d["source"] if separate_sources else None

    duplicates = Counter(key(d) for d in displays.values())
    for i, d in displays.items():
        if duplicates[key(d)] > 1:
            d["record"] = f"Record {i}"
    return displays


def constituent_overlay(declared, geometry, mol):
    """Express individual catalogue fragments in geometry SDF atom order."""
    nominal = Chem.MolFromMolBlock(declared["graph"], removeHs=False)
    by_ase = {j: i for i, j in enumerate(geometry["atom_map"])}
    indices = [by_ase[j] for j in declared["atom_map"]]
    # Keep copies separate, even when they share a legend entry.
    fragments = iter(Chem.GetMolFrags(nominal))
    groups = [[] for _ in declared["constituents"]]
    membership = {}
    for group, part in enumerate(declared["constituents"]):
        for copy in range(part["count"]):
            for i in next(fragments):
                membership[indices[i]] = (group, copy)

    # A reassigned H stays in its declared colour, with no bridge to its
    # nominal parent or to the molecule that now binds it.
    within = Chem.RWMol(mol)
    for bond in mol.GetBonds():
        a, b = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        if membership[a] != membership[b]:
            within.RemoveBond(a, b)
    for fragment in Chem.GetMolFrags(within):
        group, _ = membership[fragment[0]]
        groups[group].append(list(fragment))
    return dict(
        groups=groups,
        proximity=declared["provenance"]["mapping"] == "proximity",
    )


def detail_structures(db, cluster_id):
    views = {}
    blocks = {}
    graphs = cluster_structures(db.db, cluster_id)
    declared = graphs.get("constituents")
    for basis, graph in graphs.items():
        drawing = Chem.MolFromMolBlock(graph["graph"], removeHs=False)
        smiles = Chem.MolToSmiles(Chem.RemoveHs(drawing))
        rdDepictor.Compute2DCoords(drawing)
        pictures = {"2D": Draw.MolToSVG(drawing, size=(400, 400))}
        if drawing.GetNumBonds():
            pictures["ACS"] = Draw.MolToACS1996SVG(drawing)
        coords = {}
        overlay = None
        if basis == "geometry" and graph["atom_map"] is not None:
            atoms = db.ase_db.get(graph["ase_id"]).toatoms()
            mol = structure_molecule(graph, "cluster", atoms)
            coords["cluster"] = Chem.MolToMolBlock(mol)
            if declared and declared["atom_map"] is not None:
                overlay = constituent_overlay(declared, graph, mol)
        try:
            coords["molecule"] = Chem.MolToMolBlock(
                structure_molecule(graph, "molecule")
            )
        except ValueError:
            pass
        blocks[basis] = coords
        views[basis] = dict(
            molecules=cluster_display(None, graph["constituents"]),
            smiles=smiles,
            pictures=pictures,
            overlay=overlay,
        )
    return views, blocks
