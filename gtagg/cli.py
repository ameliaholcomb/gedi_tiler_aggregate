"""The commands.

    gt_aggregate  map statistics of GEDI variables on a grid
    gt_sample     read a raster's values at every GEDI shot
    gt_merge      turn a finished run of several DPS jobs into one table and map

gt_aggregate and gt_sample take the same options as the DPS job forms
(gtagg.options.FIELDS). Without --jobs they do the work here; with
--jobs N they submit it as N DPS jobs.
"""

import argparse
import re
import shlex
import sys

import gtagg
from gtagg import options


def _args(argv):
    """The arguments as a list, with values that start with a minus sign
    (--region -85,44,-84,45) joined to their option so argparse takes them."""
    if isinstance(argv, str):
        argv = shlex.split(argv)
    argv = list(sys.argv[1:] if argv is None else argv)
    out = []
    for arg in argv:
        if out and re.fullmatch(r"--[a-z_]+", out[-1]) and re.match(r"-\d", arg):
            out[-1] += "=" + arg
        else:
            out.append(arg)
    return out


def _tool(tool, doc, argv):
    p = argparse.ArgumentParser(prog=f"gt_{tool}", description=doc)
    for name, default, text in options.FIELDS[tool]:
        if name in ("part", "output_folder"):
            continue
        p.add_argument(f"--{name}", required=default is None, default=default,
                       help=text + ("" if default is None else f" [{default}]"))
    p.add_argument("--output_folder",
                   help="where to write. Here: a folder [a new folder called NAME]. "
                        "With --jobs: dps, for each job's own DPS output folder, or a "
                        "folder in my-public-bucket or my-private-bucket [dps]")
    p.add_argument("--jobs", type=int, metavar="N",
                   help="submit the work as N DPS jobs, instead of doing it here")
    p.add_argument("--queue", default="maap-dps-worker-8gb", help="DPS queue [%(default)s]")
    p.add_argument("--version", default=gtagg.VERSION,
                   help="version of the DPS algorithm [%(default)s]")
    p.add_argument("--part", default="1/1", help=argparse.SUPPRESS)  # set by DPS jobs
    args = p.parse_args(_args(argv))

    opts = {name: getattr(args, name) for name, _, _ in options.FIELDS[tool]}
    if args.jobs:
        from gtagg import dps, store

        # DPS jobs read from S3: name the workspace's bucket folders that way.
        for key in ("region", "raster", "output_folder"):
            value = opts.get(key)
            if value and value not in ("dps", "raster") and len(value.split(",")) != 4:
                opts[key] = store.to_s3(value)
        opts["output_folder"] = opts["output_folder"] or "dps"
        dps.submit(tool, opts, args.jobs, args.version, args.queue)
    else:
        from gtagg import run

        spec = options.make_spec(tool, opts)
        folder = args.output_folder or spec["name"]
        if folder == "dps":
            folder = "output"  # in a DPS job: the folder that DPS keeps
        run.job(spec, options.part(args.part), folder)


def gt_aggregate(argv=None):
    """Map statistics of GEDI variables on a grid of squares or H3 hexagons."""
    _tool("aggregate", gt_aggregate.__doc__, argv)


def gt_sample(argv=None):
    """Read a raster's values at every GEDI shot."""
    _tool("sample", gt_sample.__doc__, argv)


def gt_merge(argv=None):
    """Turn a finished run of several DPS jobs into one table (NAME.parquet)
    and, for maps, one GeoTIFF (NAME.tif)."""
    from gtagg import merge, store

    p = argparse.ArgumentParser(prog="gt_merge", description=gt_merge.__doc__)
    p.add_argument("--name", required=True, help="the name of the run")
    p.add_argument("--output_folder",
                   help="the run's output folder, if it was given one [its DPS output folders]")
    p.add_argument("--to", help="folder to write the merged files to [the run's output "
                                "folder, or here for a run in DPS output]")
    args = p.parse_args(_args(argv))
    folder = store.to_s3(args.output_folder, for_jobs=False) if args.output_folder else None
    merge.merge(args.name, folder, to=args.to or folder or ".")
