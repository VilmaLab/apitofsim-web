#!/bin/bash
shopt -s globstar
set -euo pipefail
IFS=$'\n\t'

export RCLONE_S3_ENDPOINT=https://a3s.fi
for ds in alfaouri2022 atomprod besel2020 tunning; do
    rclone copyto --ignore-checksum ":s3,env_auth:apitofsim-data/$ds.zstd" "$ds.zstd"
    mkdir -p "$ds"
    zstd -dc "$ds.zstd" | tar -x -C "$ds"
done

(cd alfaouri2022 && apitofsim generate pathways --guess-prefix gaussian pathways.csv clusters.csv **/*.log)
(cd atomprod && apitofsim generate pathways --guess-prefix orca pathways.csv clusters.csv **/*.out)
(cd besel2020 && apitofsim generate pathways --guess-prefix xyz pathways.csv clusters.csv **/*.xyz)
(cd tunning && apitofsim generate pathways --guess-prefix gaussian pathways.csv clusters.csv **/*.log)

if [ -n "${USE_TURSO}" ]; then
    sbatch --wait prepare-turso.slurm
else
    bash ./prepare.sh
fi

if [ -n "${SKIP_UPLOAD}" ]; then
    rclone copy database.apitofsim.tar.zst :s3,env_auth:apitofsim-data
    rclone copy database_test.apitofsim.tar.zst :s3,env_auth:apitofsim-data-public
fi
