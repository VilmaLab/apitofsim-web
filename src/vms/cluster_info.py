import base64
import os
import warnings
from collections import Counter
from io import StringIO, UnsupportedOperation

from ase.io import write as ase_write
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
    match = AMMONIA_SULFURIC_ACID.fullmatch(name or "")
    variant = match[3] if match else None
    return {
        "name": name,
        "text": text,
        "constituents": parts,
        "variant": "Without symmetry" if variant == "withoutSymmetry" else variant,
    }


def display_text(display):
    text = display["text"]
    variant = display["variant"]
    return f"{text} ({variant})" if variant else text


def cluster_displays(ase_db, rows):
    """Provide distinct source or variant labels for identical compositions."""
    entries = [
        (id, read_cluster_display(ase_db, name, charge, ase_id))
        for id, name, charge, ase_id in rows
    ]

    def composition(display):
        return tuple(
            sorted((part["text"], part["count"]) for part in display["constituents"])
        )

    duplicates = Counter(
        composition(display) for _, display in entries if display["constituents"]
    )
    for _, display in entries:
        if duplicates[composition(display)] <= 1:
            continue
        name = display["name"] or ""
        if DIMETHYLAMINE_SULFURIC_ACID.fullmatch(name):
            source = "Alfaouri 2022"
        elif AMMONIA_SULFURIC_ACID.fullmatch(name):
            source = "Besel 2020"
        else:
            source = name
        display["variant"] = " · ".join(filter(None, (source, display["variant"])))
    duplicates = Counter(
        (display["text"], display["variant"]) for _, display in entries
    )
    for id, display in entries:
        if duplicates[display["text"], display["variant"]] > 1:
            display["variant"] = " · ".join(
                filter(None, (display["variant"], f"Record {id}"))
            )
    return dict(entries)


def ase_write_string(atoms, format):
    f = StringIO()
    try:
        ase_write(f, atoms, format=format)
    except UnsupportedOperation:
        if not hasattr(os, "memfd_create"):
            warnings.warn(
                f"Could not convert to {format}. StringIO failed and memfd_create not supported."
            )
            return None
        fd = os.memfd_create("ase_convert_" + format)
        f = os.fdopen(fd, "w+")
        ase_write(f, atoms, format=format)
        f.seek(0)
        return f.read()
    else:
        return f.getvalue()


def rddraw_html(rdkit_atoms, image_type="png", **kwargs):
    if image_type not in ("png", "svg", "acs1996svg"):
        raise ValueError(f"Unknown image type {image_type}")
    drawfn = None
    if image_type == "png":
        drawfn = rddraw._moltoimg
        kwargs["returnPNG"] = True
    elif image_type == "svg":
        drawfn = rddraw._moltoSVG
    if image_type == "acs1996svg":
        img = rddraw.MolToACS1996SVG(rdkit_atoms, **kwargs)
    else:
        assert drawfn is not None
        kwargs.setdefault("sz", kwargs.get("size", (300, 300)))
        kwargs.setdefault("highlights", kwargs.get("highlightBonds", []))
        kwargs.setdefault("legend", "")
        kwargs.setdefault("kekulize", True)
        kwargs.setdefault("wedgeBonds", True)
        img = drawfn(rdkit_atoms, **kwargs, options={"bgColor": (1, 1, 1, 0)})
    if image_type == "png":
        encoded = base64.b64encode(img).decode("utf-8")
        return f'<img src="data:image/png;base64, {encoded}">'
    else:
        return img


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
    cluster["ase_xyz"] = ase_write_string(atoms, "xyz")
    cluster["ase_cube"] = ase_write_string(atoms, "cube")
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
        cluster["rd_png"] = rddraw_html(rdkit_atoms, size=(400, 400))
        cluster["rd_svg"] = rddraw_html(rdkit_atoms, size=(400, 400), image_type="svg")
        try:
            cluster["rd_svgacs"] = rddraw_html(rdkit_atoms, image_type="acs1996svg")
        except ValueError:
            # The ACS style needs a mean bond length, so it cannot draw
            # atom-like products
            pass
