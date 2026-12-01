"""Prepare and read explicit molecular structures for cluster depictions."""

import argparse
from pathlib import Path

import duckdb
import networkx as nx
import numpy as np
from ase.db import connect
from molify import ase2networkx, rdkit2networkx
from molify.utils import bond_type_from_order
from rdkit import Chem
from rdkit.Chem import rdDetermineBonds

STRUCTURE_KEY = "rdkit_structure"

# Match the entire covalent fragment, including its explicit hydrogens.
FRAGMENT_SMILES = {
    "H2O4S": "O=S(=O)(O)O",
    "HO4S": "O=S(=O)([O-])O",
    "O4S": "O=S(=O)([O-])[O-]",
    "H3N": "N",
    "H4N": "[NH4+]",
    "C2H7N": "CNC",
    "C2H8N": "C[NH2+]C",
    "NO3": "[O-][N+](=O)[O-]",
    "Br": "[Br-]",
}


def editable_molecule(numbers):
    molecule = Chem.RWMol()
    for number in numbers:
        atom = Chem.Atom(int(number))
        atom.SetNoImplicit(True)
        molecule.AddAtom(atom)
    return molecule


def infer_structure(atoms, charge):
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
    for indices in nx.connected_components(graph):
        indices = sorted(indices)
        fragment = atoms[indices]
        smiles = FRAGMENT_SMILES.get(fragment.get_chemical_formula())
        if smiles is None:
            unmatched.append(indices)
            continue
        reference = rdkit2networkx(Chem.AddHs(Chem.MolFromSmiles(smiles)))
        matcher = nx.isomorphism.GraphMatcher(
            graph.subgraph(indices),
            reference,
            node_match=lambda a, b: a["atomic_number"] == b["atomic_number"],
        )
        if not matcher.is_isomorphic():
            unmatched.append(indices)
            continue
        for i, j in graph.subgraph(indices).edges:
            bonds.append(
                (i, j, reference[matcher.mapping[i]][matcher.mapping[j]]["bond_order"])
            )
        for i in indices:
            formal_charges[i] = reference.nodes[matcher.mapping[i]]["charge"]

    remaining_charge = charge - sum(formal_charges)
    if remaining_charge and len(unmatched) > 1:
        raise ValueError("Cannot assign the remaining charge to a unique fragment")
    for indices in unmatched:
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
    ase_path = directory / "ase.sqlite.db"
    if not ase_path.is_file():
        raise FileNotFoundError(ase_path)
    ase_db = connect(ase_path)
    structures = {}
    with ase_db:
        for cluster_id, name, ase_id, charge in clusters:
            try:
                row = ase_db.get(ase_id)
                atoms = row.toatoms()
                structure = structures.get(ase_id, row.data.get(STRUCTURE_KEY))
                if structure is None:
                    structure = infer_structure(atoms, charge)
                molecule_from_structure(atoms, structure, charge)
            except (KeyError, ValueError, TypeError) as error:
                raise ValueError(
                    f"Cluster {cluster_id} ({name}), ASE row {ase_id}: {error}"
                ) from error
            structures[ase_id] = structure
        # Validate all rows before writing so a cluster error leaves the input intact.
        for ase_id, structure in structures.items():
            ase_db.update(ase_id, data={STRUCTURE_KEY: structure})
    return len(structures)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Prepare explicit ASE cluster structures."
    )
    parser.add_argument("database", type=Path)
    count = prepare_cluster_structures(parser.parse_args().database)
    print(f"Prepared {count} ASE cluster structures.")
