from collections import Counter

from rdkit import Chem as rdchem
from rdkit.Chem import Draw as rddraw
from rdkit.Chem import rdDepictor

from .cluster_structure import (
    AMMONIA_SULFURIC_ACID,
    CONSTITUENTS_KEY,
    DIMETHYLAMINE_SULFURIC_ACID,
    STRUCTURE_KEY,
    infer_structure,
    molecule_from_structure,
    named_constituents,
)

SUBSCRIPTS = str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")
SUPERSCRIPTS = str.maketrans("0123456789+-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻")


def formula_text(formula, charge):
    magnitude = str(abs(charge)) if abs(charge) > 1 else ""
    sign = "+" if charge > 0 else "-" if charge < 0 else ""
    return formula.translate(SUBSCRIPTS) + (magnitude + sign).translate(SUPERSCRIPTS)


def read_cluster_display(ase_db, name, charge, ase_id):
    row = ase_db.get(ase_id) if ase_db is not None and ase_id is not None else None
    return cluster_display(name, charge, row)


def cluster_display(name, charge, row=None):
    constituents = row.data.get(CONSTITUENTS_KEY) if row is not None else None
    constituents = constituents or named_constituents(name)
    if not constituents and row is not None:
        constituents = [
            {
                "formula": row.formula,
                "charge": charge or 0,
                "common_name": "",
                "count": 1,
            }
        ]
    parts = [
        {**part, "text": formula_text(part["formula"], part["charge"])}
        for part in constituents
    ]
    text = (
        " · ".join(
            part["text"] + (f" ×{part['count']}" if part["count"] > 1 else "")
            for part in parts
        )
        or name
    )
    source, variant = cluster_provenance(name)
    return {
        "name": name,
        "text": text,
        "constituents": parts,
        "source": source,
        "variant": variant,
    }


def cluster_provenance(name):
    name = name or ""
    if match := AMMONIA_SULFURIC_ACID.fullmatch(name):
        variant = match[3]
        return (
            "Besel 2020",
            "Without symmetry" if variant == "withoutSymmetry" else variant,
        )
    if DIMETHYLAMINE_SULFURIC_ACID.fullmatch(name):
        return "Alfaouri 2022", None
    if name.startswith(("1ABisopooh", "1brd-")):
        return "Atomprod", None
    if name in {"1hom1nt", "1hom", "1nt"}:
        return "Tunning", None
    return "Unknown source", None


def display_text(display):
    extra = " · ".join(filter(None, (display["variant"], display.get("record"))))
    return f"{display['text']} ({extra})" if extra else display["text"]


def cluster_displays(ase_db, rows, *, separate_sources=False):
    """Distinguish records with identical display labels."""
    entries = [
        (id, read_cluster_display(ase_db, name, charge, ase_id))
        for id, name, charge, ase_id in rows
    ]

    def label_key(display):
        source = display["source"] if separate_sources else None
        return display["text"], display["variant"], source

    duplicates = Counter(label_key(display) for _, display in entries)
    for id, display in entries:
        if duplicates[label_key(display)] > 1:
            display["record"] = f"Record {id}"
    return dict(entries)


def enrich_cluster(ase_db, cluster, *, details=True):
    ase_id = cluster["ase_mol_id"]
    row = ase_db.get(ase_id) if ase_db is not None and ase_id is not None else None
    cluster["has_ase"] = row is not None
    cluster["display"] = cluster_display(
        cluster.get("common_name"), cluster["charge"], row
    )
    if row is None or not details:
        return
    atoms = row.toatoms()
    cluster["formula"] = atoms.get_chemical_formula()
    cluster["symbols"] = str(atoms.symbols)
    try:
        charge = cluster["charge"]
        structure = row.data.get(STRUCTURE_KEY)
        if structure is None:
            structure = infer_structure(atoms, charge)
        rdkit_atoms = molecule_from_structure(atoms, structure, charge)
    except (KeyError, TypeError, ValueError) as e:
        cluster["conversion_error"] = str(e)
        cluster["has_rdkit"] = False
    else:
        cluster["has_rdkit"] = True
        cluster["smiles"] = rdchem.MolToSmiles(rdkit_atoms)
        cluster["rd_molblock"] = rdchem.MolToMolBlock(rdkit_atoms)
        rdDepictor.Compute2DCoords(rdkit_atoms)
        cluster["rd_svg"] = rddraw.MolToSVG(rdkit_atoms, size=(400, 400))
        try:
            cluster["rd_svgacs"] = rddraw.MolToACS1996SVG(rdkit_atoms)
        except ValueError:
            # The ACS style needs a mean bond length, so it cannot draw
            # atom-like products
            pass
