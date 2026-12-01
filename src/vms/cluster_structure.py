"""Prepare and read explicit molecular structures for cluster depictions."""

import argparse
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

import duckdb
import networkx as nx
import numpy as np
from ase.db import connect
from ase.formula import Formula
from molify import ase2networkx, rdkit2networkx
from molify.utils import bond_type_from_order
from rdkit import Chem
from rdkit.Chem import rdDetermineBonds

STRUCTURE_KEY = "rdkit_structure"
CONSTITUENTS_KEY = "constituents"


@dataclass(frozen=True)
class Constituent:
    formula: str
    charge: int
    common_name: str
    smiles: str | None = None

    def as_data(self, count):
        return {
            "formula": self.formula,
            "charge": self.charge,
            "common_name": self.common_name,
            "count": count,
        }


# Match the entire covalent fragment, including its explicit hydrogens.
MOLECULES = {
    "bisulfate": Constituent("HSO4", -1, "bisulfate", "O=S(=O)([O-])O"),
    "acid": Constituent("H2SO4", 0, "sulfuric acid", "O=S(=O)(O)O"),
    "sulfate": Constituent("SO4", -2, "sulfate", "O=S(=O)([O-])[O-]"),
    "amine": Constituent("(CH3)2NH", 0, "dimethylamine", "CNC"),
    "dimethylammonium": Constituent("(CH3)2NH2", 1, "dimethylammonium", "C[NH2+]C"),
    "ammonia": Constituent("NH3", 0, "ammonia", "N"),
    "ammonium": Constituent("NH4", 1, "ammonium", "[NH4+]"),
    "bromide": Constituent("Br", -1, "bromide", "[Br-]"),
    "water": Constituent("H2O", 0, "water", "O"),
    "isopooh": Constituent("C5H10O3", 0, "1,2-isopooh", "C=CC(C)(CO)OO"),
    "nitrate": Constituent("NO3", -1, "nitrate", "[O-][N+](=O)[O-]"),
    "hom": Constituent("C10H16O8", 0, "HOM"),
}
FRAGMENT_SMILES = {
    Formula(part.formula).format("hill"): part.smiles
    for part in MOLECULES.values()
    if part.smiles
}
AMMONIA_SULFURIC_ACID = re.compile(
    r"(?:(\d+)A_)?(?:(\d+)SA_)?(?:(qh|T248|withoutSymmetry)_)?"
    r"(negative|neutral|positive)"
)
DIMETHYLAMINE_SULFURIC_ACID = re.compile(r"(?:\d+[BAD])+")


def named_constituents(name):
    """Translate the datasets' composition labels into ordered display constituents."""
    name = name or ""
    if DIMETHYLAMINE_SULFURIC_ACID.fullmatch(name):
        counts = {
            letter: int(count) for count, letter in re.findall(r"(\d+)([BAD])", name)
        }
        entries = [
            (key, counts.get(letter, 0))
            for key, letter in (("bisulfate", "B"), ("acid", "A"), ("amine", "D"))
        ]
    elif match := AMMONIA_SULFURIC_ACID.fullmatch(name):
        ammonia, acid, _, polarity = match.groups()
        if ammonia is None and acid is None:
            return []
        positive = polarity == "positive"
        negative = polarity == "negative"
        free_ammonia = int(ammonia or 0) - positive
        free_acid = int(acid or 0) - negative
        if free_ammonia < 0 or free_acid < 0:
            return []
        entries = (
            [("ammonium", 1), ("ammonia", free_ammonia), ("acid", free_acid)]
            if positive
            else [
                ("bisulfate", negative),
                ("acid", free_acid),
                ("ammonia", free_ammonia),
            ]
        )
    elif re.match(r"1ABisopooh(?:1brd)?1w-", name):
        entries = [("bromide", "brd" in name), ("isopooh", 1), ("water", 1)]
    elif name.startswith("1brd-"):
        entries = [("bromide", 1)]
    else:
        entries = {
            "1hom1nt": [("nitrate", 1), ("hom", 1)],
            "1hom": [("hom", 1)],
            "1nt": [("nitrate", 1)],
        }.get(name, [])
    return [MOLECULES[key].as_data(int(count)) for key, count in entries if count]


def validate_constituents(atoms, constituents, charge):
    counts = Counter()
    net_charge = 0
    for part in constituents:
        count = part["count"]
        if type(count) is not int or count < 1:
            raise ValueError("Expected a positive integer constituent count")
        if type(part["charge"]) is not int:
            raise ValueError("Expected an integer constituent charge")
        for symbol, amount in Formula(part["formula"]).count().items():
            counts[symbol] += amount * count
        net_charge += part["charge"] * count
    if counts != Counter(atoms.get_chemical_symbols()) or net_charge != charge:
        raise ValueError(
            "Constituents do not match the ASE atom counts and cluster charge"
        )


def fragment_formula(mol):
    return Formula.from_list([atom.GetSymbol() for atom in mol.GetAtoms()]).format(
        "hill"
    )


def structure_constituents(molecule):
    """Describe covalent fragments for rows without a dataset composition label."""
    known = {
        Chem.MolToSmiles(Chem.MolFromSmiles(smiles)): part
        for part in MOLECULES.values()
        if (smiles := part.smiles)
    }
    counts = Counter()
    for fragment in Chem.GetMolFrags(molecule, asMols=True):
        smiles = Chem.MolToSmiles(Chem.RemoveHs(fragment), isomericSmiles=False)
        part = known.get(smiles)
        if part is None:
            part = Constituent(
                fragment_formula(fragment), Chem.GetFormalCharge(fragment), ""
            )
        counts[part] += 1
    return [part.as_data(count) for part, count in counts.items()]


def editable_molecule(numbers):
    molecule = Chem.RWMol()
    for number in numbers:
        atom = Chem.Atom(int(number))
        atom.SetNoImplicit(True)
        molecule.AddAtom(atom)
    return molecule


def match_fragment(graph, reference):
    matcher = nx.isomorphism.GraphMatcher(
        graph,
        reference,
        node_match=lambda a, b: a["atomic_number"] == b["atomic_number"],
    )
    if matcher.is_isomorphic():
        return reference, matcher.mapping
    return None


def product_references(products):
    references = defaultdict(dict)
    for product in products:
        for fragment in Chem.GetMolFrags(product, asMols=True):
            smiles = Chem.MolToSmiles(fragment, isomericSmiles=False)
            references[fragment_formula(fragment)][smiles] = (
                Chem.GetFormalCharge(fragment),
                rdkit2networkx(fragment),
            )
    return references


def infer_structure(atoms, charge, products=()):
    """Resolve atom-indexed bond orders and formal charges from ASE atoms."""
    if not len(atoms) or not np.isfinite(atoms.positions).all():
        raise ValueError("Expected a nonempty set of finite ASE coordinates")
    if charge is None:
        raise ValueError("Cluster charge is required")
    if len(atoms) == 1:
        return {"bonds": [], "formal_charges": [charge]}
    graph = ase2networkx(atoms)
    bonds = []
    formal_charges = [0] * len(atoms)
    unmatched = []

    def apply_reference(fragment, match):
        reference, mapping = match
        for i, j in fragment.edges:
            bonds.append((i, j, reference[mapping[i]][mapping[j]]["bond_order"]))
        for i in fragment:
            formal_charges[i] = reference.nodes[mapping[i]]["charge"]

    for indices in nx.connected_components(graph):
        formula = atoms[sorted(indices)].get_chemical_formula()
        fragment = graph.subgraph(indices)
        smiles = FRAGMENT_SMILES.get(formula)
        if smiles and (
            match := match_fragment(
                fragment, rdkit2networkx(Chem.AddHs(Chem.MolFromSmiles(smiles)))
            )
        ):
            apply_reference(fragment, match)
        else:
            unmatched.append((sorted(indices), formula))

    remaining_charge = charge - sum(formal_charges)
    if unmatched and products:
        references = product_references(products)
        matches = [
            [
                (q, match)
                for q, reference in references[formula].values()
                if (len(unmatched) > 1 or q == remaining_charge)
                and (match := match_fragment(graph.subgraph(indices), reference))
            ]
            for indices, formula in unmatched
        ]
        if all(len(options) == 1 for options in matches) and (
            sum(options[0][0] for options in matches) == remaining_charge
        ):
            for (indices, _), options in zip(unmatched, matches, strict=True):
                apply_reference(graph.subgraph(indices), options[0][1])
            unmatched = []
            remaining_charge = 0

    if remaining_charge and len(unmatched) > 1:
        raise ValueError("Cannot assign the remaining charge to a unique fragment")
    for indices, _ in unmatched:
        fragment = editable_molecule(atoms.numbers[indices])
        indices_in_fragment = {i: local for local, i in enumerate(indices)}
        for i, j in graph.subgraph(indices).edges:
            fragment.AddBond(
                indices_in_fragment[i], indices_in_fragment[j], Chem.BondType.SINGLE
            )
        if len(indices) == 1:
            fragment.GetAtomWithIdx(0).SetFormalCharge(remaining_charge)
        else:
            rdDetermineBonds.DetermineBondOrders(
                fragment, charge=remaining_charge, embedChiral=False
            )
        for bond in fragment.GetBonds():
            i = indices[bond.GetBeginAtomIdx()]
            j = indices[bond.GetEndAtomIdx()]
            bonds.append((i, j, bond.GetBondTypeAsDouble()))
        for i, atom in zip(indices, fragment.GetAtoms(), strict=True):
            formal_charges[i] = atom.GetFormalCharge()

    return {
        "bonds": sorted((min(i, j), max(i, j), order) for i, j, order in bonds),
        "formal_charges": formal_charges,
    }


def molecule_from_structure(atoms, structure, charge):
    if not len(atoms) or not np.isfinite(atoms.positions).all():
        raise ValueError("Expected a nonempty set of finite ASE coordinates")
    formal_charges = structure["formal_charges"]
    if len(formal_charges) != len(atoms) or any(
        type(q) is not int for q in formal_charges
    ):
        raise ValueError("Expected one integer formal charge per ASE atom")
    if sum(formal_charges) != charge:
        raise ValueError(
            f"Formal charges sum to {sum(formal_charges)}, expected {charge}"
        )

    molecule = editable_molecule(atoms.numbers)
    for atom, formal_charge in zip(molecule.GetAtoms(), formal_charges, strict=True):
        atom.SetFormalCharge(formal_charge)
    for i, j, order in structure["bonds"]:
        if not (0 <= i < j < len(atoms)) or molecule.GetBondBetweenAtoms(i, j):
            raise ValueError(f"Invalid or duplicate bond ({i}, {j})")
        molecule.AddBond(i, j, bond_type_from_order(order))
    Chem.SanitizeMol(molecule)

    conformer = Chem.Conformer(len(atoms))
    for i, position in enumerate(atoms.positions):
        conformer.SetAtomPosition(i, position)
    molecule.AddConformer(conformer, assignId=True)
    Chem.AssignStereochemistryFrom3D(molecule)
    return molecule


def prepare_cluster_structures(directory):
    """Validate cluster structures and store them on their existing ASE rows."""
    with duckdb.connect(directory / "database.duckdb", read_only=True) as db:
        clusters = db.execute(
            "SELECT id, common_name, ase_mol_id, charge FROM cluster "
            "WHERE ase_mol_id IS NOT NULL ORDER BY id"
        ).fetchall()
        product_ids = defaultdict(set)
        if "pathway" in {name for (name,) in db.execute("SHOW TABLES").fetchall()}:
            for parent, first, second in db.execute(
                "SELECT cluster_id, product1_id, product2_id FROM pathway"
            ).fetchall():
                product_ids[parent].update((first, second))
    ase_path = directory / "ase.sqlite.db"
    if not ase_path.is_file():
        raise FileNotFoundError(ase_path)
    ase_db = connect(ase_path)
    prepared = {}
    molecules = {}
    with ase_db:
        rows = {}
        for cluster_id, name, ase_id, _ in clusters:
            if ase_id in rows:
                continue
            try:
                rows[ase_id] = ase_db.get(ase_id)
            except KeyError as error:
                raise ValueError(
                    f"Cluster {cluster_id} ({name}) has no ASE row {ase_id}"
                ) from error
        # Smaller products can supply reference fragments for their parents.
        for cluster_id, name, ase_id, charge in sorted(
            clusters, key=lambda cluster: rows[cluster[2]].natoms
        ):
            try:
                row = rows[ase_id]
                atoms = row.toatoms()
                structure = prepared.get(ase_id, row.data).get(STRUCTURE_KEY)
                if structure is None:
                    products = [
                        molecules[product_id]
                        for product_id in sorted(product_ids[cluster_id])
                        if product_id in molecules
                    ]
                    structure = infer_structure(atoms, charge, products)
                molecule = molecule_from_structure(atoms, structure, charge)
                constituents = (
                    row.data.get(CONSTITUENTS_KEY)
                    or named_constituents(name)
                    or structure_constituents(molecule)
                )
                validate_constituents(atoms, constituents, charge)
                data = {STRUCTURE_KEY: structure, CONSTITUENTS_KEY: constituents}
                if ase_id in prepared and data != prepared[ase_id]:
                    raise ValueError("Shared ASE row has conflicting constituent data")
            except (KeyError, ValueError, TypeError) as error:
                raise ValueError(
                    f"Cluster {cluster_id} ({name}), ASE row {ase_id}: {error}"
                ) from error
            prepared[ase_id] = data
            molecules[cluster_id] = molecule
        # Validate all rows before writing so a cluster error leaves the input intact.
        for ase_id, data in prepared.items():
            if any(rows[ase_id].data.get(key) != value for key, value in data.items()):
                ase_db.update(ase_id, data=data)
    return len(prepared)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Prepare explicit ASE cluster structures."
    )
    parser.add_argument("database", type=Path)
    count = prepare_cluster_structures(parser.parse_args().database)
    print(f"Prepared {count} ASE cluster structures.")
