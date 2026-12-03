#!/bin/bash

set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

# Database creation and compression require fresh output paths.
rm -rf -- database{,_test}.apitofsim
rm -f -- database{,_test}.apitofsim.tar.zst
