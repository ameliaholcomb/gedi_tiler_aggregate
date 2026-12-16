"""Plan a run: its partitions, and the database tiles each one reads."""

import os
import tempfile

import geopandas as gpd
import shapely

from gtiler.database import ducky

from gtagg import grids, store


def read_region(region):
    """One lon/lat shape from 'W,S,E,N' or a vector file, local or s3://."""
    numbers = region.split(",")
    if len(numbers) == 4:
        try:
            return shapely.box(*map(float, numbers))
        except ValueError:
            pass
    fs, path = store.fs_path(region)
    if not fs.exists(path):
        raise SystemExit(f"The region must be W,S,E,N (in degrees) or a vector file; "
                         f"there is no file {region}.")
    with tempfile.TemporaryDirectory() as tmp:
        # With the files beside it: a shapefile is several files.
        stem = os.path.splitext(path)[0]
        for f in fs.glob(stem + ".*"):
            fs.get_file(f, os.path.join(tmp, os.path.basename(f)))
        gdf = gpd.read_file(os.path.join(tmp, os.path.basename(path)))
    return gdf.to_crs("EPSG:4326").union_all()


def database_tiles(con):
    """Ids of the tiles that hold data."""
    return {r[0] for r in con.sql(r"""
        SELECT DISTINCT regexp_extract(data_file, 'tile_id=([NS]\d\d_[EW]\d\d\d)', 1)
        FROM ducklake_list_files('gedi_dl', 'data')
    """).fetchall()}


def partitions(grid, tile_ids):
    """{partition id: sorted tile ids whose shots may fall in it}."""
    if grid.kind == "tile":
        return {tile: [tile] for tile in sorted(tile_ids)}
    plan = {}
    for tile in tile_ids:
        for pid in grid.partitions_in_box(*grids.tile_box(tile)):
            plan.setdefault(str(pid), []).append(tile)
    return {pid: sorted(tiles) for pid, tiles in sorted(plan.items())}


def make_plan(con, grid, region):
    """The partitions of a run over a region (a lon/lat shape)."""
    covering = ducky.covering_tile_ids(gpd.GeoDataFrame(geometry=[region], crs="EPSG:4326"))
    return partitions(grid, database_tiles(con) & set(covering))
