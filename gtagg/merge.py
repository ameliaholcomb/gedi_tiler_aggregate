"""Merge a finished run into one table, and for maps one GeoTIFF.

Square (EGI) grids are written as they are, one pixel per cell, in
EASE-Grid 2.0 (EPSG:6933). H3 hexagons are drawn on a lon/lat (EPSG:4326)
grid with pixels of the hexagons' mean edge length; each pixel takes
the value of the hexagon holding its centre. A time series gets one
GeoTIFF per period.
"""

import math
import os
import re
import shutil
import tempfile

import fsspec

import numpy as np
import rasterio
from rasterio.transform import from_origin
from rasterio.windows import Window

from gtagg import grids, store
from gtagg.spec import agg_columns

GTIFF = dict(driver="GTiff", dtype="float32", nodata=np.nan, tiled=True,
             blockxsize=256, blockysize=256, BIGTIFF="IF_SAFER", compress="LZW")


def finished_run(name, folder):
    """(settings, {partition: file}) of a run whose jobs have all finished;
    stops with what is missing otherwise."""
    files = store.run_files(name, folder)
    summaries = store.jobs(name, files)
    if not summaries:
        where = folder or "your DPS output"
        raise SystemExit(f"No finished jobs of a run named '{name}' in {where}.")
    spec = next(iter(summaries.values()))["spec"]
    store.check_same_run(name, summaries, spec)
    # The jobs of one submission: i of n, for every i.
    for n in sorted({n for _, n in summaries}):
        missing = [i for i in range(1, n + 1) if (i, n) not in summaries]
        if not missing:
            break
    else:
        raise SystemExit(
            f"The run '{name}' is not finished: job{'s' if len(missing) > 1 else ''} "
            f"{', '.join(map(str, missing))} of {n} did not finish. Run the command "
            "that submitted it again to resubmit them, then merge.")
    parts = store.parts(name, files)
    wanted = [p for i in range(1, n + 1) for p in summaries[i, n]["partitions"]]
    return spec, files, {p: parts[p] for p in wanted if p in parts}


def merged_table(name, to):
    """The finished table of a run, if it is there."""
    path = store.join(to, f"{name}.parquet")
    fs, p = store.fs_path(path)
    return path if fs.exists(p) else None


def merge(name, folder=None, to="."):
    """Write <name>.parquet, and for maps <name>.tif, of a finished run into
    the folder `to`; then remove the run's part files."""
    spec, files, parts = finished_run(name, folder)
    data = sorted(p for p in parts.values() if p.endswith(".parquet"))
    merged = [f for f in files if os.path.basename(f) == f"{name}.parquet"]
    if not parts and merged:
        # A run of one job, which merged its own results: fetch them.
        fs, there = store.fs_path(os.path.dirname(merged[-1]))
        for f in fs.glob(f"{there}/{name}.parquet") + fs.glob(f"{there}/{name}*.tif"):
            out = store.join(to, os.path.basename(f))
            with fs.open(f, "rb") as src, fsspec.open(out, "wb") as dst:
                shutil.copyfileobj(src, dst)
            print(f"Wrote {out}")
        return
    if not data:
        raise SystemExit(f"The run '{name}' found no GEDI shots: check its region, "
                         "dates and filter.")
    grid = grids.make_grid(spec["grid"], spec["level"])
    con = store.connect(h3=grid.kind == "h3")
    table = store.join(to, f"{name}.parquet")
    with tempfile.TemporaryDirectory() as tmp:
        print(f"Merging {len(data)} files into one table ...", flush=True)
        local = os.path.join(tmp, "table.parquet")
        con.sql(f"COPY (FROM read_parquet({data})) TO '{local}'")
        rows, = con.sql(f"SELECT count(*) FROM '{local}'").fetchone()
        expected, = con.sql(f"SELECT count(*) FROM read_parquet({data})").fetchone()
        if rows != expected:
            raise SystemExit(f"The merged table has {rows} rows, but the parts have "
                             f"{expected}. Nothing was removed; please report this.")
        tifs = geotiffs(con, grid, spec, data, tmp) if spec["tool"] == "aggregate" else {}
        store.put(local, table)
        print(f"Wrote {table} ({rows:,} rows)")
        for label, tif in tifs.items():
            out = store.join(to, f"{name}_{label}.tif" if label else f"{name}.tif")
            store.put(tif, out)
            print(f"Wrote {out}")
    # The merged files hold everything: remove the parts, and the job records
    # unless the merged files are left beside them, in a job's own folder.
    kinds = "part" if to == folder else "part|job"
    pattern = re.compile(re.escape(name) + rf"\.({kinds})-")
    old = [f for f in files if pattern.match(os.path.basename(f))]
    fs, _ = store.fs_path(old[0])
    fs.rm(old)


def _egi_unit(con, grid, part):
    df = con.sql(f"SELECT * EXCLUDE (geometry) FROM '{part}'").df()
    _, xo, yo, xi, yi = grids.egi_decode(df[grid.cell_col].values)
    df["col"] = xo.astype(np.int64) * grid.per_tile + xi.astype(np.int64)
    df["row"] = -(yo.astype(np.int64) * grid.per_tile + yi.astype(np.int64))  # north up
    return df


def _egi_transform(grid, col0, row0):
    # Pixels counted from the grid's south-west corner; row = -(row from south).
    return from_origin(grids.EGI_X0 + col0 * grid.res, grids.EGI_Y0 + (1 - row0) * grid.res,
                       grid.res, grid.res)


def _h3_unit(con, grid, parts, tile):
    west, south, east, north = grids.tile_box(tile)
    res = grid.res
    # The pixels whose centres are in the tile, so tiles never share pixels.
    c0, c1 = (math.ceil((v + 180) / res - 0.5) for v in (west, east))
    r0, r1 = (math.ceil((90 - v) / res - 0.5) for v in (north, south))
    return con.sql(f"""
        WITH px AS (
            SELECT r AS row, c AS col,
                   h3_latlng_to_cell(90 - (r + 0.5) * {res}, -180 + (c + 0.5) * {res},
                                     {grid.level})::BIGINT AS cell
            FROM range({r0}, {r1}) t1(r), range({c0}, {c1}) t2(c)
        )
        SELECT px.row, px.col, d.* EXCLUDE (geometry)
        FROM px JOIN read_parquet({parts}) d ON d.{grid.cell_col} = px.cell
    """).df()


def _h3_transform(grid, col0, row0):
    return from_origin(-180 + col0 * grid.res, 90 - row0 * grid.res, grid.res, grid.res)


def _h3_units(con, parts):
    """{tile: the parts with hexagons over it}, from each part's extent."""
    extents = con.sql(f"""
        SELECT filename, min(ST_XMin(geometry)), min(ST_YMin(geometry)),
               max(ST_XMax(geometry)), max(ST_YMax(geometry))
        FROM read_parquet({parts}, filename = true) GROUP BY filename
    """).fetchall()
    units = {}
    for part, west, south, east, north in extents:
        for lon in range(math.floor(west), math.floor(east) + 1):
            for lat in range(math.ceil(south), math.ceil(north) + 1):
                units.setdefault(grids.tile_id(lon, lat), []).append(part)
    return units


def _write(path, df, columns, crs, transform_of):
    """A GeoTIFF of the pixels in df (global `row`, `col`), cropped to them."""
    row0, col0 = df.row.min(), df.col.min()
    h, w = df.row.max() - row0 + 1, df.col.max() - col0 + 1
    r, c = (df.row - row0).values, (df.col - col0).values
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with rasterio.open(path, "w", width=w, height=h, count=len(columns), crs=crs,
                       transform=transform_of(col0, row0), **GTIFF) as dst:
        for i, col in enumerate(columns, start=1):
            band = np.full((h, w), np.nan, dtype="float32")
            band[r, c] = df[col].values
            dst.write(band, i)
            dst.set_band_description(i, col)


def mosaic(paths, out):
    """Merge rasters on one pixel grid (and not overlapping) into one file."""
    with rasterio.open(paths[0]) as src:
        profile, res = src.profile, src.res[0]
        descriptions = src.descriptions
    bounds = []
    for p in paths:
        with rasterio.open(p) as src:
            bounds.append(src.bounds)
    west = min(b.left for b in bounds)
    north = max(b.top for b in bounds)
    width = round((max(b.right for b in bounds) - west) / res)
    height = round((north - min(b.bottom for b in bounds)) / res)
    profile.update(width=width, height=height, transform=from_origin(west, north, res, res),
                   SPARSE_OK=True)
    with rasterio.open(out, "w", **profile) as dst:
        for i, d in enumerate(descriptions, start=1):
            dst.set_band_description(i, d)
        for p in paths:
            with rasterio.open(p) as src:
                window = Window(round((src.bounds.left - west) / res),
                                round((north - src.bounds.top) / res),
                                src.width, src.height)
                dst.write(src.read(), window=window)


def geotiffs(con, grid, spec, parts, tmp):
    """{time period, or None: GeoTIFF} of a run's parts, written in `tmp`.
    One band per statistic, and one of the number of shots."""
    columns = list(agg_columns(spec["variables"], spec["statistics"])) + ["shot_count"]
    if grid.kind == "egi":
        crs, transform_of = grids.EGI_CRS, lambda c, r: _egi_transform(grid, c, r)
        units = {i: [p] for i, p in enumerate(parts)}
    else:
        crs, transform_of = "EPSG:4326", lambda c, r: _h3_transform(grid, c, r)
        units = _h3_units(con, parts)
    labels = [w[0] for w in spec["windows"]] or [None]
    written = {label: [] for label in labels}
    print(f"Making the GeoTIFF from {len(units)} pieces ...", flush=True)
    for k, (unit, unit_parts) in enumerate(sorted(units.items()), start=1):
        if k % max(1, len(units) // 10) == 0:
            print(f"  {k}/{len(units)}", flush=True)
        df = _egi_unit(con, grid, unit_parts[0]) if grid.kind == "egi" \
            else _h3_unit(con, grid, unit_parts, unit)
        for label in labels:
            sub = df if label is None else df[df.time_window == label]
            if not sub.empty:
                path = os.path.join(tmp, "units", str(label), f"{unit}.tif")
                _write(path, sub, columns, crs, transform_of)
                written[label].append(path)
    out = {}
    for label, paths in written.items():
        if paths:
            out[label] = os.path.join(tmp, f"{label}.tif")
            mosaic(paths, out[label])
    return out
