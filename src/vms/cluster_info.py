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


def composition_key(parts):
    counts = Counter()
    for part in parts:
        counts[
            (part["formula"], part["charge"], part.get("id") or part.get("smiles"))
        ] += part["count"]
    return counts


def detail_structures(db, cluster_id, declared):
    views = {}
    blocks = {}
    for basis, graph in cluster_structures(db.db, cluster_id).items():
        mol = Chem.MolFromMolBlock(graph["graph"], removeHs=False)
        drawing = Chem.RemoveHs(mol)
        smiles = Chem.MolToSmiles(drawing)
        rdDepictor.Compute2DCoords(drawing)
        pictures = {"2D": Draw.MolToSVG(drawing, size=(400, 400))}
        if drawing.GetNumBonds():
            pictures["ACS"] = Draw.MolToACS1996SVG(drawing)
        coords = {}
        if graph["atom_map"] is not None:
            atoms = db.ase_db.get(graph["ase_id"]).toatoms()
            coords["cluster"] = Chem.MolToMolBlock(
                structure_molecule(graph, "cluster", atoms)
            )
        try:
            coords["molecule"] = Chem.MolToMolBlock(
                structure_molecule(graph, "molecule")
            )
        except ValueError:
            pass
        blocks[basis] = coords
        parts = graph["constituents"]
        title = " · ".join(
            (p["common_name"] or formula_text(p["formula"], p["charge"]))
            + (f" ×{p['count']}" if p["count"] > 1 else "")
            for p in parts
        )
        views[basis] = dict(
            title=title,
            smiles=smiles,
            pictures=pictures,
            differs=bool(declared["constituents"])
            and composition_key(parts) != composition_key(declared["constituents"]),
            mapped=graph["provenance"]["mapping"] == "proximity",
        )
    return views, blocks
