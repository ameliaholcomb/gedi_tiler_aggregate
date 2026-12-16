#!/usr/bin/env -S bash --login
set -euo pipefail
# Called by DPS for each job, with the job form's inputs in the order of aggregate.yml.

# Credentials come from the worker's metadata service, asked again for each
# partition. boto3 tries it once, for 1 s, by default; a blip would fail the job.
export AWS_METADATA_SERVICE_TIMEOUT=5
export AWS_METADATA_SERVICE_NUM_ATTEMPTS=10

mkdir -p output  # what DPS keeps
conda run --live-stream -n gtagg gt_aggregate \
    --name="${1}" \
    --region="${2}" \
    --variables="${3}" \
    --statistics="${4}" \
    --grid="${5}" \
    --quality_filter="${6}" \
    --start_date="${7}" \
    --end_date="${8}" \
    --time_step="${9}" \
    --filter="${10}" \
    --part="${11}" \
    --output_folder="${12}"
