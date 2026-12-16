"""Run a tool as DPS jobs: submit them, resubmit any that failed, and when
all have finished merge their results."""

import collections
import math
import tempfile

from gtiler.common.s3_utils import call_maap_api

from gtagg import merge, options, run, store

ALGORITHMS = {"aggregate": "gedi-tiler-aggregate", "sample": "gedi-tiler-sample"}
CONSOLE = "https://console.maap-project.org/batches"

# The work is split into jobs of about JOB_MINUTES, but no more than MAX_JOBS
# of them. Minutes for each database tile a partition reads, as measured on
# the 8 GB queue (maps: CONUS at 2 km; samples: two 30 m tiles in the Congo).
JOB_MINUTES = 30
MAX_JOBS = 100
MINUTES_PER_TILE = {"aggregate": 0.4, "sample": 0.75}


def n_jobs(tool, partitions):
    minutes = sum(len(tiles) for tiles in partitions.values()) * MINUTES_PER_TILE[tool]
    return max(1, min(MAX_JOBS, len(partitions), math.ceil(minutes / JOB_MINUTES)))


def submissions(maap, name):
    """(number of submissions of this run so far, how many of their jobs are
    still waiting or running)."""
    k, active = 0, 0
    while True:
        found = call_maap_api(maap.listJobs, tag=f"{name}_{k + 1}",
                              page_size=MAX_JOBS).json().get("jobs", [])
        if not found:
            return k, active
        status = collections.Counter(next(iter(j.values())).get("status") for j in found)
        active += status["job-queued"] + status["job-started"]
        k += 1


def run_on_dps(tool, opts, to, version, queue, jobs=None):
    """One step of a run on DPS: submit its jobs, or resubmit those that
    failed, or, when all have finished, merge their results into `to`."""
    spec = options.make_spec(tool, opts)
    name = spec["name"]
    # Check the options here, where mistakes are quick to fix.
    with tempfile.TemporaryDirectory() as tmp:
        con, *_, partitions, _ = run.prepare(spec, tmp)
        con.close()
    if not partitions:
        raise SystemExit("The database has no GEDI shots in this region.")

    finished = store.jobs(name, store.run_files(name))
    store.check_same_run(name, finished, spec)
    # Split as the run's earlier jobs were, if there are any.
    n = next(iter(finished))[1] if finished else min(jobs or n_jobs(tool, partitions),
                                                     len(partitions))
    todo = [i for i in range(1, n + 1) if (i, n) not in finished]
    if not todo:
        print(f"All {n} jobs of '{name}' have finished.")
        merge.merge(name, to=to)
        return

    maap = store.maap()
    generation, active = submissions(maap, name)
    tag = f"{name}_{generation}"
    if active:
        print(f"{n - len(todo)} of {n} jobs of '{name}' have finished, and {active} are "
              f"still waiting or running.\nWatch them at {CONSOLE}/{tag}\n"
              "Run this same command again when they have ended.")
        return
    if generation:
        print(f"{len(todo)} of {n} jobs of '{name}' did not finish; submitting them again.")
    tag = f"{name}_{generation + 1}"
    for k, i in enumerate(todo, start=1):
        job = call_maap_api(
            maap.submitJob, identifier=tag, algo_id=ALGORITHMS[tool], version=version,
            queue=queue, **{**opts, "part": f"{i}/{n}"},
        )
        if job.status == "failed":
            raise SystemExit(f"Job {i} could not be submitted: {job.error_details}\n"
                             "Run the same command again to submit the rest.")
        if k % 10 == 0 and k < len(todo):
            print(f"Submitted {k} of {len(todo)} jobs ...", flush=True)
    where = "this folder" if to == "." else to
    print(f"Submitted {len(todo)} jobs for {len(partitions)} partitions of work.\n"
          f"Watch them at {CONSOLE}/{tag}\n"
          "When they have ended, run this same command again. It resubmits any job that "
          f"failed; when all have finished, it merges their results into {where}.")
