"""The commands.

    gt_aggregate  map statistics of GEDI variables on a grid
    gt_sample     read a raster's values at every GEDI shot
    gt_merge      merge the results of DPS jobs that were not submitted with --dps

gt_aggregate and gt_sample take the same options as the DPS job forms
(gtagg.options.FIELDS). They do the work here, or with --dps as DPS jobs.
"""

import argparse
import re
import shlex
import sys
import tempfile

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
        if name != "part":
            p.add_argument(f"--{name}", required=default is None, default=default,
                           help=text + ("" if default is None else f" [{default}]"))
    p.add_argument("--output_folder", default=".",
                   help="folder for the finished NAME.parquet and NAME.tif [this one]")
    p.add_argument("--dps", action="store_true",
                   help="do the work as DPS jobs instead of here. Run the same command "
                        "again when the jobs have ended, to get the results")
    p.add_argument("--jobs", type=int, metavar="N",
                   help="with --dps: the number of jobs [chosen for you: about "
                        "30 minutes each, at most 100]")
    p.add_argument("--queue", default="maap-dps-worker-8gb", help="DPS queue [%(default)s]")
    p.add_argument("--version", default=gtagg.VERSION,
                   help="version of the DPS algorithm [%(default)s]")
    p.add_argument("--part", help=argparse.SUPPRESS)  # set by DPS jobs
    args = p.parse_args(_args(argv))
    opts = {name: getattr(args, name) for name, _, _ in options.FIELDS[tool] if name != "part"}

    if args.part:
        # In a DPS job, which keeps what is written to the folder "output".
        from gtagg import run

        run.job(options.make_spec(tool, opts), options.part(args.part), "output")
        return

    from gtagg import merge, store

    done = merge.merged_table(opts["name"].strip(), args.output_folder)
    if done:
        print(f"This run is already finished: {done}\nUse a new name for a new run.")
        return
    if args.dps:
        from gtagg import dps

        # DPS jobs read from S3: name the workspace's bucket folders that way.
        for key in ("region", "raster"):
            value = opts.get(key)
            if value and value != "raster" and len(value.split(",")) != 4:
                opts[key] = store.to_s3(value)
        dps.run_on_dps(tool, opts, args.output_folder, args.version, args.queue, args.jobs)
    else:
        from gtagg import run

        with tempfile.TemporaryDirectory() as tmp:
            run.job(options.make_spec(tool, opts), (1, 1), tmp, to=args.output_folder)


def gt_aggregate(argv=None):
    """Map statistics of GEDI variables on a grid of squares or H3 hexagons."""
    _tool("aggregate", gt_aggregate.__doc__, argv)


def gt_sample(argv=None):
    """Read a raster's values at every GEDI shot."""
    _tool("sample", gt_sample.__doc__, argv)


def gt_merge(argv=None):
    """Merge the finished DPS jobs of a run into one table (NAME.parquet) and,
    for maps, one GeoTIFF (NAME.tif). Only needed for jobs submitted by hand
    as parts (1/3, 2/3, 3/3): with --dps, running the command again does this."""
    from gtagg import merge

    p = argparse.ArgumentParser(prog="gt_merge", description=gt_merge.__doc__)
    p.add_argument("--name", required=True, help="the name of the run")
    p.add_argument("--output_folder", default=".", help="folder for the merged files [this one]")
    args = p.parse_args(_args(argv))
    merge.merge(args.name, to=args.output_folder)
