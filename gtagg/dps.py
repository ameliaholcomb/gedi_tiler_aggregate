"""Submit a run as DPS jobs: job i of n does the i-th share of the work."""

import tempfile
import time

from gtiler.common.s3_utils import call_maap_api

from gtagg import options, run, store

ALGORITHMS = {"aggregate": "gedi-tiler-aggregate", "sample": "gedi-tiler-sample"}
CONSOLE = "https://console.maap-project.org/batches"


def submit(tool, opts, n_jobs, version, queue, burst=50, pause=180):
    """Submit the unfinished jobs of a run. `opts` are the tool's options as
    text; output_folder is 'dps' or an s3:// folder."""
    spec = options.make_spec(tool, opts)
    name = spec["name"]
    folder = None if opts["output_folder"] == "dps" else opts["output_folder"]
    merge_hint = f"gt_merge --name {name}" + (f" --output_folder {folder}" if folder else "")

    # Check the options here, where mistakes are quick to fix.
    with tempfile.TemporaryDirectory() as tmp:
        con, *_, partitions, _ = run.prepare(spec, tmp)
        con.close()
    if not partitions:
        raise SystemExit("The database has no GEDI shots in this region.")
    n = min(n_jobs, len(partitions))
    finished = store.jobs(name, store.run_files(name, folder))
    store.check_same_run(name, finished, spec)
    todo = [i for i in range(1, n + 1) if (i, n) not in finished]
    if not todo:
        print(f"All {n} jobs of '{name}' have finished. To get the results:\n  {merge_hint}")
        return
    if len(todo) < n:
        print(f"{n - len(todo)} of {n} jobs have finished; submitting the other {len(todo)}.")

    tag = f"{name}_{time.strftime('%Y%m%d-%H%M')}"
    maap = store.maap()
    for k, i in enumerate(todo):
        job = call_maap_api(
            maap.submitJob, identifier=tag, algo_id=ALGORITHMS[tool], version=version,
            queue=queue, **{**opts, "part": f"{i}/{n}"},
        )
        if job.status == "failed":
            raise SystemExit(f"Job {i} could not be submitted: {job.error_details}\n"
                             "Run the same command again to submit the rest.")
        # Bursts of submissions can overload the MAAP API.
        if (k + 1) % burst == 0 and k + 1 < len(todo):
            print(f"Submitted {k + 1}/{len(todo)}; pausing {pause} s")
            time.sleep(pause)
    print(f"Submitted {len(todo)} jobs for {len(partitions)} partitions.\n"
          f"Watch them at {CONSOLE}/{tag}\n"
          "When they have all ended, run this same command again: it resubmits any "
          f"job that failed. When it says all have finished:\n  {merge_hint}")
