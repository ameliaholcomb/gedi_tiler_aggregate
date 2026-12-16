"""Where a run's files go, and how they are named.

A run writes, to one folder:
    <name>.part-<partition>.parquet   the results of one partition of the work
    <name>.part-<partition>.empty     instead, for a partition with no shots
    <name>.job-<i>-of-<n>.json        written by job i of n when it has finished
and, once merged:
    <name>.parquet, <name>.tif        the finished table and map

The folder is either one the user names, or each job's own DPS output
folder: <user>/dps_output/<algorithm>/<version>/<date and time>/. In DPS
output, a run's files are spread over its jobs' folders, and found by name.
"""

import json
import os
import re
import zlib

import fsspec

from gtiler.common.s3_utils import call_maap_api
from gtiler.database import ducky

BUCKET = "s3://maap-ops-workspace"
MAAP_HOST = "api.maap-project.org"


def maap():
    from maap.maap import MAAP
    return call_maap_api(MAAP, maap_host=MAAP_HOST)


def username():
    return call_maap_api(maap().profile.account_info)["username"]


def to_s3(path, for_jobs=True):
    """The s3:// address of a path in the workspace's bucket folders. Other
    local paths stop with a message if DPS jobs need them, else stay as they are."""
    if path.startswith("s3://"):
        return path
    full = os.path.abspath(os.path.expanduser(path))
    home = os.path.expanduser("~")
    for mount, prefix in (("my-public-bucket", "shared/{}"), ("my-private-bucket", "{}")):
        mount = os.path.join(home, mount)
        if full == mount or full.startswith(mount + "/"):
            return f"{BUCKET}/{prefix.format(username())}{full[len(mount):]}"
    if not for_jobs:
        return path
    raise SystemExit(f"DPS jobs can't read {path}: it is on this workspace's own disk. "
                     "Copy it into my-public-bucket and give that path.")


def fs_path(path):
    return fsspec.core.url_to_fs(path)


def join(*parts):
    return "/".join(p.rstrip("/") for p in parts)


def read_json(path):
    with fsspec.open(path) as f:
        return json.load(f)


def put(local, path):
    fs, p = fs_path(path)
    fs.makedirs(os.path.dirname(p), exist_ok=True)
    fs.put_file(local, p)


def put_json(obj, path):
    fs, p = fs_path(path)
    fs.makedirs(os.path.dirname(p), exist_ok=True)
    with fs.open(p, "w") as f:
        json.dump(obj, f, indent=1)


def part_file(name, pid, empty=False):
    return f"{name}.part-{pid}.{'empty' if empty else 'parquet'}"


def job_file(name, i, n):
    return f"{name}.job-{i}-of-{n}.json"


def share(pid, n):
    """Which of n jobs (1..n) computes partition pid. From the partition's
    id alone, so every job agrees without a shared list."""
    return zlib.crc32(str(pid).encode()) % n + 1


def run_files(name, folder=None):
    """Every file of the run `name`, oldest first: in `folder`, or in all of
    the user's DPS output folders of these tools."""
    if folder is None:
        fs, root = fs_path(f"{BUCKET}/{username()}/dps_output")
        pattern = f"{root}/gedi-tiler-*/**/{name}.*"
    else:
        fs, root = fs_path(folder)
        pattern = f"{root}/{name}.*"
    fs.invalidate_cache()
    return sorted(fs.unstrip_protocol(f).removeprefix("file://") for f in fs.glob(pattern))


def parts(name, files):
    """{partition id: path} of the finished partitions among a run's files
    (the newest file of each)."""
    pattern = re.compile(re.escape(name) + r"\.part-(.+)\.(parquet|empty)$")
    found = {}
    for f in files:
        m = pattern.search(os.path.basename(f))
        if m:
            found[m[1]] = f
    return found


def jobs(name, files):
    """{(i, n): summary} of the finished jobs among a run's files."""
    pattern = re.compile(re.escape(name) + r"\.job-(\d+)-of-(\d+)\.json$")
    found = {}
    for f in files:
        m = pattern.search(os.path.basename(f))
        if m:
            found[int(m[1]), int(m[2])] = read_json(f)
    return found


def check_same_run(name, summaries, spec):
    """Stop if the name was already used for a run with other options."""
    if any(s["id"] != spec["id"] for s in summaries.values()):
        raise SystemExit(
            f"The name '{name}' was already used for a run with different options. "
            "Choose a new name.")


def connect(database=None, memory_limit="6GB", threads=None, h3=False):
    """DuckDB, with the tiled GEDI database attached as `gedi_dl` if given,
    and the H3 extension if asked for."""
    con = ducky.init_duckdb(temp_dir="/tmp/duckdb")
    con.sql("SET enable_progress_bar = false")
    con.sql(f"SET memory_limit = '{memory_limit}'")
    if threads:
        con.sql(f"SET threads = {threads}")
    if h3:
        con.install_extension("h3", repository="community")
        con.load_extension("h3")
    if database:
        bucket, prefix = database.removeprefix("s3://").split("/", 1)
        ducky.attach_ducklake(con, bucket, prefix.rstrip("/"), name="gedi_dl")
    return con
