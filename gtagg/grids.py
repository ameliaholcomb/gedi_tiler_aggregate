"""How work is split into partitions, and the EGI and H3 output grids.

The database is stored as 1 x 1 degree tiles, and a job can only read
whole tiles cheaply: each tile has a few large row groups per year, so
reading a strip of a tile costs as much as reading all of it.

Per-shot outputs (gt_from_img) are therefore partitioned by those tiles:
one partition per tile, each tile read once.

Aggregates need partitions that hold whole output cells, and cells straddle
tiles, so a partition is a coarse cell of the output grid itself, reading
every tile it touches:
  - EGI: a level 12 cell (~160 km). EGI is GEDI-H3's square grid on
    EASE-Grid 2.0 (EPSG:6933, which the database stores for each shot):
    levels 1-12, from ~1 m to ~160 km, level 6 being the GEDI L4B 1 km
    grid. Cell ids are GEDI-H3's uint64 hashes (column `egiNN`). Squares
    nest exactly, and a tile is a box in EASE-Grid 2.0, so the tiles a
    partition touches are exact too.
  - H3: the level 2 ancestor (~87,000 km^2) of the hexagon a shot falls in
    (column `h3_NN`), or the hexagon itself when coarser. Every hexagon has
    exactly one ancestor, but does not lie exactly inside it, so the plan
    reads a margin of tiles around each partition (see H3.partitions_in_box).
    Level 2, not GEDI-H3's 3, as larger partitions share fewer tiles: each
    tile is read ~3 times, as with EGI, rather than ~5.

A grid gives, as DuckDB SQL over the database:
  - `cell_sql()`: the id of the cell a shot falls in, and
  - `in_partition(cell, pid)`: whether that cell is in partition `pid`.
"""

import math

import h3
import numpy as np
import shapely
from pyproj import Transformer

# --- EGI, as defined by GEDI-H3 (gedih3/egi/config.py) ----------------------

EGI_CRS = "EPSG:6933"
EGI_RES6 = 1000.89502334956
EGI_RES = {
    1: round(EGI_RES6 / 1000, 6),
    2: round(EGI_RES6 / 200, 6),
    3: round(EGI_RES6 / 40, 6),
    4: round(EGI_RES6 / 10, 6),
    5: round(EGI_RES6 / 5, 6),
    6: round(EGI_RES6, 6),
    7: round(EGI_RES6 * 2, 6),
    8: round(EGI_RES6 * 10, 6),
    9: round(EGI_RES6 * 20, 6),
    10: round(EGI_RES6 * 40, 6),
    11: round(EGI_RES6 * 80, 6),
    12: round(EGI_RES6 * 160, 6),
}
EGI_OUTER = EGI_RES[12]
EGI_X0 = -17_367_530.445161499083042  # west edge of the grid, metres
EGI_Y0 = -7_314_540.830638599582016  # south edge of the grid, metres


def _floordiv(a, b):
    # Python and numpy's float floor division, which GEDI-H3 uses: it is
    # not floor(a / b) when a / b rounds up to an integer. DuckDB's `%` on
    # doubles is C's fmod; its fmod() function is not exact.
    return f"round((({a}) - (({a}) % {b})) / {b})"


def _egi_parts(level, x="ST_X(geometry_6933)", y="ST_Y(geometry_6933)"):
    """SQL for the outer (level 12) tile and inner pixel indices."""
    scale = EGI_RES[level]
    per_tile = round(EGI_OUTER / scale)
    parts = {}
    for axis, coord, origin in (("x", x, EGI_X0), ("y", y, EGI_Y0)):
        offset = f"(({coord}) - ({origin}))"
        outer = _floordiv(offset, EGI_OUTER)
        inner = _floordiv(f"({offset} % {EGI_OUTER})", scale)
        # At a tile edge, float error can put the pixel one past the tile's
        # last pixel: carry it into the next tile, as GEDI-H3 does.
        parts[f"{axis}_outer"] = f"({outer} + ({inner} >= {per_tile})::INT)"
        parts[f"{axis}_inner"] = f"(CASE WHEN {inner} >= {per_tile} THEN 0 ELSE {inner} END)"
    return parts


def egi_hash_sql(level):
    p = _egi_parts(level)
    return (
        f"({level}::UBIGINT * 1000000000000000000::UBIGINT"
        f" + {p['x_outer']}::UBIGINT * 1000000000000000::UBIGINT"
        f" + {p['y_outer']}::UBIGINT * 1000000000000::UBIGINT"
        f" + {p['x_inner']}::UBIGINT * 1000000::UBIGINT"
        f" + {p['y_inner']}::UBIGINT)"
    )


def egi_decode(ids):
    """(level, x_outer, y_outer, x_inner, y_inner) arrays from EGI hashes."""
    ids = np.asarray(ids, dtype=np.uint64)
    return (
        ids // np.uint64(10**18),
        ids % np.uint64(10**18) // np.uint64(10**15),
        ids % np.uint64(10**15) // np.uint64(10**12),
        ids % np.uint64(10**12) // np.uint64(10**6),
        ids % np.uint64(10**6),
    )


def egi_partition_id(x_outer, y_outer):
    return 12 * 10**18 + x_outer * 10**15 + y_outer * 10**12


_TO_EGI = Transformer.from_crs("OGC:CRS84", EGI_CRS, always_xy=True)


class EGI:
    kind = "egi"

    def __init__(self, level):
        if level not in EGI_RES:
            raise ValueError(f"EGI level must be 1-12, got {level}")
        self.level = level
        self.res = EGI_RES[level]
        self.per_tile = round(EGI_OUTER / self.res)
        self.cell_col = f"egi{level:02d}"

    def cell_sql(self):
        return egi_hash_sql(self.level)

    def in_partition(self, cell, pid):
        """SQL: is the cell `cell` in partition `pid` (GEDI-H3's to_parent)?
        Taken from the cell, not the shot, as at a tile edge a cell can be
        carried into the next tile. Compares only the tile digits: DuckDB
        1.5 fails on some UBIGINT arithmetic compared with a constant."""
        tile = int(pid) % 10**18 // 10**12
        return f"({cell}) % 1000000000000000000 // 1000000000000 = {tile}"

    def partitions_in_box(self, west, south, east, north):
        """Ids of the partitions overlapping a lon/lat box."""
        # EASE-Grid 2.0 is cylindrical, so a lon/lat box is a box in metres.
        # Pad it 1 km for cells carried across a partition edge.
        (x0, x1), (y0, y1) = _TO_EGI.transform([west, east], [south, north])
        x0, x1, y0, y1 = x0 - 1000, x1 + 1000, y0 - 1000, y1 + 1000
        xs = range(max(0, int((x0 - EGI_X0) // EGI_OUTER)), int((x1 - EGI_X0) // EGI_OUTER) + 1)
        ys = range(max(0, int((y0 - EGI_Y0) // EGI_OUTER)), int((y1 - EGI_Y0) // EGI_OUTER) + 1)
        return {egi_partition_id(x, y) for x in xs for y in ys}

    def raster_unit(self, partition_id):
        """Raster window of one partition: (crs, x0, y_top, res, width, height)."""
        _, xo, yo, _, _ = egi_decode([partition_id])
        x0 = EGI_X0 + int(xo[0]) * EGI_OUTER
        y_top = EGI_Y0 + (int(yo[0]) + 1) * EGI_OUTER
        return EGI_CRS, x0, y_top, self.res, self.per_tile, self.per_tile

    def pixel_index(self, cell_ids):
        """Global (col from west, row from north) of cells on this level's grid."""
        _, xo, yo, xi, yi = egi_decode(cell_ids)
        col = xo.astype(np.int64) * self.per_tile + xi.astype(np.int64)
        row_from_south = yo.astype(np.int64) * self.per_tile + yi.astype(np.int64)
        n_rows = round((-2 * EGI_Y0) / self.res)
        return col, n_rows - 1 - row_from_south

    def global_grid(self):
        """(crs, x0, y_top, res) of this level's grid over the whole globe.
        Pixel edges drift from GEDI-H3's by under 1 mm per 160 km tile."""
        return EGI_CRS, EGI_X0, -EGI_Y0, self.res


# --- H3 -----------------------------------------------------------------------

PARTITION_H3 = 2


class H3:
    kind = "h3"

    def __init__(self, level):
        if not 0 <= level <= 15:
            raise ValueError(f"H3 level must be 0-15, got {level}")
        self.level = level
        self.partition_level = min(level, PARTITION_H3)
        self.cell_col = f"h3_{level:02d}"
        # Raster pixels of the mean edge length, in degrees at the equator,
        # on a global EPSG:4326 grid: small enough that every hexagon holds
        # a pixel centre. (GEDI-H3's are twice that, and skip some hexagons.)
        self.res = h3.average_hexagon_edge_length(level, "m") / 111_320

    def cell_sql(self):
        # The hexagon the shot is in. (Not an ancestor of its h3_12 cell,
        # which for ~7% of shots is a neighbouring hexagon.)
        stored = {3: "h3_03", 12: "h3_12"}  # the database has these two
        if self.level in stored:
            return f"{stored[self.level]}::BIGINT"
        return f"h3_latlng_to_cell(lat_lowestmode, lon_lowestmode, {self.level})::BIGINT"

    def in_partition(self, cell, pid):
        """SQL: is the cell `cell` in partition `pid`?"""
        if self.level == self.partition_level:
            return f"{cell} = {pid}"
        return f"h3_cell_to_parent({cell}, {self.partition_level}) = {pid}"

    def partitions_in_box(self, west, south, east, north):
        """Ids of the partitions that may hold shots from a lon/lat box."""
        # H3 cells don't nest exactly: a partition's hexagons stick out of
        # its own by up to 16% of its edge length (measured on 600,000
        # points, at levels 4-12). So take the partitions found on a grid
        # of points 5% of an edge apart, over the box padded by 30%: any
        # hexagon within 16% of the box holds one of those points.
        # (H3's own polygon search misses cells that cross 180 degrees.)
        edge = h3.average_hexagon_edge_length(self.partition_level, "m") / 111_320
        edge_lon = edge / math.cos(math.radians(max(abs(south), abs(north))))
        lats = np.arange(south - 0.3 * edge, north + 0.35 * edge, 0.05 * edge)
        lons = np.arange(west - 0.3 * edge_lon, east + 0.35 * edge_lon, 0.05 * edge_lon)
        return {h3.str_to_int(h3.latlng_to_cell(lat, lon, self.partition_level))
                for lat in lats for lon in lons}

    def global_grid(self):
        return "EPSG:4326", -180.0, 90.0, self.res


# --- The database's 1 x 1 degree tiles ----------------------------------------

class Tile:
    """Partitions for per-shot outputs: the database's tiles themselves."""
    kind = "tile"

    def cell_sql(self):
        return "tile_id"

    def in_partition(self, cell, pid):
        return f"{cell} = '{pid}'"


def make_grid(kind, level):
    return Tile() if kind == "tile" else {"egi": EGI, "h3": H3}[kind](level)


# --- 1 x 1 degree database tiles ---------------------------------------------

def tile_id(lon, lat):
    """The id of the tile whose west edge is `lon` and north edge `lat`."""
    return f"{'N' if lat >= 0 else 'S'}{abs(lat):02d}_{'E' if lon >= 0 else 'W'}{abs(lon):03d}"


def tile_box(tile_id):
    """(west, south, east, north) of a tile id like N07_W063 (its top left corner)."""
    lat = int(tile_id[1:3]) * (1 if tile_id[0] == "N" else -1)
    lon = int(tile_id[5:8]) * (1 if tile_id[4] == "E" else -1)
    return lon, lat - 1, lon + 1, lat


def tiles_union(tile_ids):
    return shapely.union_all([shapely.box(*tile_box(t)) for t in tile_ids])


def raster_pixels_in_box(grid, west, south, east, north):
    """Global pixel (col, row) ranges of an EPSG:4326 grid inside a lon/lat box."""
    _, x0, y_top, res = grid.global_grid()
    c0, c1 = math.floor((west - x0) / res), math.ceil((east - x0) / res)
    r0, r1 = math.floor((y_top - north) / res), math.ceil((y_top - south) / res)
    return c0, c1, r0, r1
