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
    """Express catalogue fragments and H assignments in geometry SDF atom order."""
    nominal = Chem.MolFromMolBlock(declared["graph"], removeHs=False)
    by_ase = {j: i for i, j in enumerate(geometry["atom_map"])}
    indices = [by_ase[j] for j in declared["atom_map"]]
    groups = []
    # The importer concatenates the catalogue SMILES in composition order.
    fragments = iter(Chem.GetMolFrags(nominal))
    for part in declared["constituents"]:
        groups.append(
            [indices[i] for _ in range(part["count"]) for i in next(fragments)]
        )

    def parent(atom):
        if atom.GetAtomicNum() == 1 and atom.GetDegree() == 1:
            return atom.GetNeighbors()[0].GetIdx()

    names = {
        part["smiles"]: part["common_name"]
        or formula_text(part["formula"], part["charge"])
        for part in geometry["constituents"]
    }
    molecules = {}
    atom_ids = []
    frags = Chem.GetMolFrags(mol, asMols=True, fragsMolAtomMapping=atom_ids)
    for frag, ids in zip(frags, atom_ids, strict=True):
        smiles = Chem.MolToSmiles(Chem.RemoveHs(frag))
        molecules.update(dict.fromkeys(ids, names.get(smiles, smiles)))
    changes = []
    conf = mol.GetConformer()

    def distance(h, i, separator):
        length = conf.GetAtomPosition(h).Distance(conf.GetAtomPosition(i))
        return f"{mol.GetAtomWithIdx(i).GetSymbol()}{separator}H {length:.2f} Å"

    for atom in nominal.GetAtoms():
        old = parent(atom)
        if old is None:
            continue
        h = indices[atom.GetIdx()]
        old = indices[old]
        new = parent(mol.GetAtomWithIdx(h))
        if new is None or old == new:
            continue

        changes.append(
            dict(
                index=h,
                group=next(i for i, group in enumerate(groups) if h in group),
                nominal=distance(h, old, "···"),
                geometry=distance(h, new, "–"),
                molecule=molecules[h],
            )
        )
    return dict(
        groups=groups,
        changes=changes,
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
