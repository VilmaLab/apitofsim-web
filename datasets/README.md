The datasets can be prepared and histograms precomputed into database form on Turso like so

 $ RCLONE_S3_ACCESS_KEY_ID=xxx \
   RCLONE_S3_SECRET_ACCESS_KEY=xxx \
   UV_PROJECT=/path/to/apitofsim \
   VCPKG_ROOT=/path/to/vcpkg
   ./ingest-turso.sh

Run `./ingest.sh` from this directory to fetch the sources, prepare the dataset
directories, and upload `database.apitofsim.tar.zst` and
`database_test.apitofsim.tar.zst` to Allas. Run `./fetch-dbs.sh` here to download
and unpack the main dataset locally. Point `DATABASE` at the extracted
`database.apitofsim` directory. Keep all `histograms_*.mmap` files in the
archive alongside `database.duckdb` and `ase.sqlite.db`.

During preparation, `python -m vms.cluster_structure` stores the display
constituents alongside the bond orders and formal charges on each ASE row.
The display composition follows the source dataset's formula convention, so
proton transfer in the optimized geometry can give a different set of bonded
fragments. For new structures the preparation command can use validated
fragmentation products as references for unresolved fragments.

To backfill an existing dataset, run
`uv run python -m vms.cluster_structure datasets/database.apitofsim` from the
repository root. The command validates existing bond and charge assignments
and checks the constituent atom counts and charge before saving metadata.

Before retrying a failed ingest, wait for its Slurm job to finish and run `./clean-ingest-turso.sh`. This removes the generated databases, their sidecar files, and the compressed database outputs so ingestion can recreate them.

Reminder, the keys are found using https://docs.csc.fi/support/faq/how-to-get-Allas-s3-credentials/
