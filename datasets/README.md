The datasets can be prepared and histograms precomputed into database form on Turso like so

 $ module load allas-cli-utils # Needed on Turso
 $ source allas_conf -m both --user robefran -p project_2013866 # Vary as needed
 $ UV_PROJECT=/path/to/apitofsim \
   VCPKG_ROOT=/path/to/vcpkg
   ./ingest-turso.sh

Run `./ingest.sh` from this directory to fetch the sources, prepare the dataset
directories, and upload `database.apitofsim.tar.zst` and
`database_test.apitofsim.tar.zst` to Allas. Run `./fetch-dbs.sh` here to download
and unpack the main dataset locally. Point `DATABASE` at the extracted
`database.apitofsim` directory. Keep all `histograms_*.mmap` files in the
archive alongside `database.duckdb` and `ase.sqlite.db`.

The importer reads apitofsim’s built-in molecule catalogue and the per-dataset annotation CSVs
during preparation. DuckDB holds declared compositions, variant metadata and
the graphs for constituent bonds and geometry-derived bonds. ASE holds the
cluster coordinates. Rebuild the database from its sources when adopting this schema.

Before retrying a failed ingest, wait for its Slurm job to finish and run `./clean-ingest-turso.sh`. This removes the generated databases, their sidecar files, and the compressed database outputs so ingestion can recreate them.

Reminder, the keys are found using https://docs.csc.fi/support/faq/how-to-get-Allas-s3-credentials/

While the dashboard is pinned to source branches, a fresh Python installation
requires the apitofsim native build prerequisites, including a bootstrapped
vcpkg checkout in `VCPKG_ROOT`. The standard dependency container assumes
release wheels. Switch its dependency pins back to published wheels before
building a deployment image with that recipe.
