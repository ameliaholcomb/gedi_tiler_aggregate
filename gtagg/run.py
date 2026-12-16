"""Do the work of one job: compute its share of a run's partitions.

Every partition is one DuckDB query over only the database tiles it
touches, so memory stays at a few GB whatever the size of the region. A
job works out the run's partitions from the options alone, so jobs need
no shared files, and takes the partitions that fall to it (store.share).
"""

import os
import tempfile
import time

import rasterio
import shapely
from rasterio.warp import transform_bounds

from gtiler.database import ducky

from gtagg import grids, merge, options, plan, sample, spec as specs, store


def _region_clip(region, tiles):
    """The region's part in these tiles as WKT, or None when it covers them
    (or there is no region), so that no per-shot test is needed."""
    if region is None:
        return None
    box = grids.tiles_union(tiles)
    if region.covers(box):
        return None
    # At full precision: the default rounds to 6 decimals, ~0.1 m.
    return shapely.to_wkt(region.intersection(box), rounding_precision=-1)


def shots_sql(spec, grid, pid, tiles, columns, region_wkt, select):
    """SQL for the filtered shots of one partition, with `cell` (the target
    cell id), `time_window` (time series only) and the `select` expressions."""
    conds = specs.where_sql(spec, columns)
    tile_list = ", ".join(f"'{t}'" for t in tiles)
    conds.append(f"tile_id IN ({tile_list})")
    if region_wkt:
        conds.append(f"ST_Intersects(geometry, ST_GeomFromText('{region_wkt}'))")
    join = ""
    if spec["windows"]:
        join = (f"JOIN {specs.windows_sql(spec['windows'])} "
                "ON absolute_time >= w_start AND absolute_time < w_end")
        select = select + ["time_window"]
    return f"""
        SELECT * FROM (
            SELECT {grid.cell_sql()} AS cell, {", ".join(select)}
            FROM gedi_dl.data {join}
            WHERE {" AND ".join(conds)}
        )
        WHERE {grid.in_partition("cell", pid)}
    """


def cell_geometry_sql(grid):
    """SQL for the polygon of the cell `cell`, in lon/lat."""
    if grid.kind == "h3":
        return "ST_GeomFromText(h3_cell_to_boundary_wkt(cell))"
    # A box in EASE-Grid 2.0 is a box in lon/lat: the grid is cylindrical.
    x = (f"{grids.EGI_X0} + (cell % 1000000000000000000 // 1000000000000000) * {grids.EGI_OUTER}"
         f" + (cell % 1000000000000 // 1000000) * {grid.res}")
    y = (f"{grids.EGI_Y0} + (cell % 1000000000000000 // 1000000000000) * {grids.EGI_OUTER}"
         f" + (cell % 1000000) * {grid.res}")
    return (f"ST_Transform(ST_MakeEnvelope({x}, {y}, {x} + {grid.res}, {y} + {grid.res}), "
            f"'{grids.EGI_CRS}', 'OGC:CRS84', always_xy := true)")


def aggregate_partition(con, spec, grid, pid, tiles, columns, region_wkt, out, raster=None):
    names = list(spec["variables"])
    select = [f"{expr} AS {name}" for name, expr in spec["variables"].items()]
    aggs = specs.agg_columns({n: n for n in names}, spec["statistics"])
    by = "cell, time_window" if spec["windows"] else "cell"
    con.sql(f"""
        COPY (
            SELECT cell AS {grid.cell_col},
                   * EXCLUDE (cell),
                   {cell_geometry_sql(grid)} AS geometry
            FROM (
                SELECT {by},
                       {", ".join(f"{sql} AS {col}" for col, sql in aggs.items())},
                       count(*) AS shot_count
                FROM ({shots_sql(spec, grid, pid, tiles, columns, region_wkt, select)})
                GROUP BY {by}
            )
        ) TO '{out}'
    """)


def sample_partition(con, spec, grid, pid, tiles, columns, region_wkt, out, raster=None):
    select = ["shot_number", "lon_lowestmode", "lat_lowestmode"]
    select += [f"{expr} AS {name}" for name, expr in spec["variables"].items()]
    df = con.sql(shots_sql(spec, grid, pid, tiles, columns, region_wkt, select)).df()
    # Opened for each partition: the session's credentials expire.
    with sample.raster_env(), rasterio.open(raster) as src:
        bands = list(range(sample.band_count(src)))
        names = sample.band_names(spec["raster"]["path"], src, spec["raster"]["column_names"])
        windows = [{"band": b, **w} for b in bands for w in spec["raster"]["window"]]
        values = sample.sample(src, df.lon_lowestmode.values, df.lat_lowestmode.values,
                               bands, names, windows)
    for col, v in values.items():
        df[col] = v
    rel = con.from_df(df)
    con.sql(f"""
        COPY (
            SELECT shot_number, cell AS tile_id,
                   * EXCLUDE (shot_number, cell, lon_lowestmode, lat_lowestmode),
                   ST_Point(lon_lowestmode, lat_lowestmode) AS geometry
            FROM rel
        ) TO '{out}'
    """)


def raster_extent(raster):
    """'W,S,E,N' of a raster, in degrees."""
    with sample.raster_env(), rasterio.open(raster) as src:
        return ",".join(map(str, transform_bounds(src.crs, "EPSG:4326", *src.bounds)))


def prepare(spec, tmp):
    """Check a run's options against the database and its files, and plan it.
    Returns (connection, grid, database columns, region, plan, raster)."""
    grid = grids.make_grid(spec["grid"], spec["level"])
    con = store.connect(spec["database"], h3=grid.kind == "h3")
    columns = {r[0] for r in con.sql("DESCRIBE gedi_dl.data").fetchall()}
    options.check_columns(spec, columns)
    raster = None
    if spec["tool"] == "sample":
        raster = sample.open_path(spec["raster"]["path"], tmp)
    region = plan.read_region(spec["region"] or raster_extent(raster))
    return con, grid, columns, region, plan.make_plan(con, grid, region), raster


def job(spec, part=(1, 1), folder="output", threads=None):
    """Compute job `part` = (i, n) of a run, writing to `folder`. A run of a
    single job (1, 1) also merges its results into the finished files."""
    i, n = part
    name = spec["name"]
    compute = {"aggregate": aggregate_partition, "sample": sample_partition}[spec["tool"]]
    with tempfile.TemporaryDirectory() as tmp:
        con, grid, columns, region, partitions, raster = prepare(spec, tmp)
        if threads:
            con.sql(f"SET threads = {threads}")
        files = store.run_files(name, folder)
        store.check_same_run(name, store.jobs(name, files), spec)
        mine = [p for p in partitions if store.share(p, n) == i]
        done = store.parts(name, files)
        todo = [p for p in mine if p not in done]
        print(f"Job {i} of {n}: {len(mine)} of the run's {len(partitions)} partitions"
              + (f", {len(mine) - len(todo)} already finished" if len(todo) < len(mine) else ""),
              flush=True)
        for k, pid in enumerate(todo):
            t = time.time()
            ducky.refresh_credentials(con)  # MAAP credentials expire after ~1 hour
            tiles = partitions[pid]
            # Write here, then copy in one piece: a part is complete or absent.
            local = os.path.join(tmp, "part.parquet")
            compute(con, spec, grid, pid, tiles, columns, _region_clip(region, tiles),
                    local, raster)
            empty = con.sql(f"SELECT count(*) FROM '{local}'").fetchone()[0] == 0
            if empty:
                # Mark it done, but keep empty files (whose geometry column
                # has no type) out of the results.
                open(local, "w").close()
            store.put(local, store.join(folder, store.part_file(name, pid, empty)))
            print(f"{k + 1}/{len(todo)} partition {pid} ({len(tiles)} tiles) "
                  f"in {time.time() - t:.0f}s", flush=True)
        con.close()
    store.put_json({"id": spec["id"], "spec": spec, "partitions": mine},
                   store.join(folder, store.job_file(name, i, n)))
    if n == 1:
        merge.merge(name, folder, to=folder, remove_parts=True)
