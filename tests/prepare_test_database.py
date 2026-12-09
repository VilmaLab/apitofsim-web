"""Prepare the first pathway from apitofsim's public test/data/besel fixture."""

import json
import tomllib
from pathlib import Path

from apitofsim.api import ureg
from apitofsim.config import import_raw_config
from apitofsim.workflow import SuperClusterDatabase, ingest_tree
from apitofsim.workflow.runners import DerivedDataPreparer


def prepare_test_database(dest, datasets):
    inputs = Path(__file__).parent / "cluster_data"
    quantities = json.loads((inputs / "quantities.json").read_text())
    for values in quantities.values():
        for key, unit in (
            ("rotational_temperatures", "K"),
            ("vibrational_temperatures", "K"),
            ("atomic_mass", "amu"),
            ("electronic_energy", "hartree"),
        ):
            values[key] = ureg.Quantity(values[key], unit)
    segment = dict(
        type="csv",
        clusters_path="clusters.csv",
        pathways_path="pathways.csv",
        metadata={"name": "Besel 2020"},
        clusters={
            "default_source": "map",
            "ase": "xyz",
            "sources": {"map": quantities, "xyz": {"append_to_common_prefix": ".xyz"}},
            "structures": {
                "annotations": "annotations.csv",
                "infer_geometry": True,
                "allow_proximity": True,
            },
        },
    )
    configs = tomllib.loads((datasets / "datasets_test.toml").read_text())
    with SuperClusterDatabase(dest, ase=True) as db:
        db.create_tables()
        ingest_tree(db, segment, inputs)
        clusters, names, pathways = db.get_all_lookups()
        for config in configs["densityandrate_configs"]:
            DerivedDataPreparer(db).run_densityandrate(
                import_raw_config(config),
                clusters,
                pathways,
                name_lookup=names,
                show_progress=False,
            )
