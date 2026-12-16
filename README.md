# gedi_tiler_aggregate

[GEDI-H3](https://github.com/tiagodc/GEDI-H3)'s `gh3_aggregate`,
`gh3_rasterize` and `gh3_from_img`, reimplemented in DuckDB over the
[tiled GEDI database](https://github.com/ameliaholcomb/gedi_tiler) on MAAP,
and run either in your workspace or as DPS jobs.

There is no Dask and no granule download: each unit of work is one DuckDB
query over the few 1°×1° database tiles it needs, so memory stays at a few
GB for any region size, and work splits cleanly across DPS jobs.

## Install

```bash
git clone https://github.com/ameliaholcomb/gedi_tiler_aggregate.git
cd gedi_tiler_aggregate
conda env create -f environment.yml   # env "gtagg"
conda activate gtagg
pip install -e .
```

Install rasterio from conda-forge (environment.yml does): the pip wheel
bundles its own GDAL/PROJ, which clash with DuckDB's spatial extension.

## Running on DPS

You plan and submit from a MAAP workspace (ADE) terminal or notebook; the jobs
run the registered algorithm `gedi-tiler-aggregate`, so you don't need to
register or build anything yourself.

**1. Submit.** Add `--dps N` to `gt_aggregate` or `gt_from_img`, and write to a
directory on S3. This makes mean and 95th percentile RH98 on the 1 km EGI grid
(the GEDI L4B grid), quality filtered, as 20 jobs:

```bash
gt_aggregate -o s3://maap-ops-workspace/USERNAME/rh98_conus \
    -egi 6 -l rh98=rh_l2a[99] -a "['mean','p95']" -y -r conus.gpkg --dps 20
```

`s3://maap-ops-workspace/USERNAME/` is the `my-private-bucket` folder of your
workspace, and `s3://maap-ops-workspace/shared/USERNAME/` is `my-public-bucket`.
The region file can be local: it is copied into the dataset.

**2. Follow the batch** on the MAAP console, at the link the command prints:
`https://console.maap-project.org/batches/gt_rh98_conus_1`.

**3. When the batch ends, run the same command again.** If any partitions are
unfinished, because a job failed or was cancelled, it submits only those, as
batch `gt_rh98_conus_2`. Otherwise it says that all are finished. Wait for the
batch to end first: partitions still running count as unfinished.

**4. Use the results.** `<dataset>/parts/*.parquet` is readable as it is, with
DuckDB, geopandas or QGIS. Optionally, in your workspace:

```bash
gt_rasterize s3://maap-ops-workspace/USERNAME/rh98_conus -o rh98_tifs/ --merge  # GeoTIFF
gt_merge s3://maap-ops-workspace/USERNAME/rh98_conus -o rh98.parquet            # one file
```

**Sampling a raster** works the same way. The raster must be on S3 too, and
can be several tiles: a directory, a quoted wildcard, or a list of files.

```bash
# Year of forest degradation (JRC TMF), and its 3x3 pixel mode, at every quality shot
gt_from_img -o s3://maap-ops-workspace/USERNAME/jrc_congo \
    -i s3://maap-ops-workspace/shared/USERNAME/jrc_tiles/ \
    -b degradation_year -B 0 -w 033 -y -g --dps 10
```

**How many jobs?** Choose for wall time, not memory. Each job computes one
partition (a 1° tile, or a ~160 km square or hexagon) at a time, in a few GB, so the default 8 GB queue is enough
for any region. `--plan_only` prints the number of partitions without running
anything. For scale: CONUS mean RH98 at 2 km (EGI level 7, quality filtered) is
414 partitions and 1.2 billion shots, and took 46 minutes as 20 jobs.

| DPS option | |
|---|---|
| `--dps N` | Number of jobs |
| `--batch NAME` | Batch name, instead of `gt_<dataset directory>`; a generation number is always added |
| `--queue` | DPS queue [`maap-dps-worker-8gb`] |
| `--algo_version` | Registered algorithm version [the latest tested one] |

**If jobs fail**, open one from the batch page to read its log, or compute the
unfinished partitions in your workspace, where errors print directly:
`gt_run s3://maap-ops-workspace/USERNAME/rh98_conus`.

## Running in your workspace

Leave out `--dps`, and the same commands compute everything where you are,
which is fine for regions up to a few hundred 1° tiles. `-o` can then be a local
directory. `notebooks/quickstart.ipynb` goes through all the tools, and
`<command> -h` lists every option.

| Command | GEDI-H3 | What it does |
|---|---|---|
| `gt_aggregate` | `gh3_aggregate` | Aggregate shots to EGI squares (`-egi LEVEL`) or H3 hexagons (`-h3 LEVEL`), optionally per time window (`-ti/-tu`) |
| `gt_from_img` | `gh3_from_img` | Sample raster values (and window statistics, `-w`) at each shot |
| `gt_rasterize` | `gh3_rasterize` | GeoTIFFs of a `gt_aggregate` dataset, per partition or merged (`-m`) |
| `gt_merge` | `-m` | All of a dataset's partitions in one GeoParquet file |
| `gt_run` | | Compute a dataset's unfinished partitions here (what each DPS job runs) |

## How it works

`gt_aggregate` and `gt_from_img` first **plan** a dataset directory (local or
`s3://`): `_spec.json` (the options), `_plan.json` (each partition and
the database tiles it reads) and `_region.parquet`.

- `gt_from_img` has one **partition** per 1°×1° database tile, which reads just
  that tile.
- `gt_aggregate` needs partitions that hold whole output cells, and cells
  straddle tiles, so its partitions are coarse cells of the output grid: EGI
  level 12 (~160 km), or H3 level 2 (~87,000 km²) for `-h3`. Each reads the
  tiles it touches, so a tile is read about 3 times in all. Every output cell lies in exactly one partition, so medians
  and percentiles are exact, without any merge between jobs.

With `-h3`, a shot counts towards the hexagon it falls in, at the level asked for.

Each partition is then written to `parts/<id>.parquet` (or
`parts/<id>.empty` when it has no shots). Rerunning the same command skips
finished partitions, so it resumes a run that stopped, locally or on DPS.
With `--dps N`, the partitions not yet finished (on the first run, all of
them) are split across N jobs.

The finished dataset is already usable: a directory of GeoParquet files
that DuckDB, geopandas or QGIS read directly. After it, optionally:
`gt_rasterize` for GeoTIFFs, or `gt_merge` for a single GeoParquet file.

## Options

- **Variables (`-l`)** are database columns or `name=SQL`, e.g.
  `rh98=rh_l2a[99]` (SQL lists are 1-indexed) or `agbd_l4a`. The database's
  columns carry a product suffix (`_l2a`, `_l4a`, ...).
- **Aggregations (`-a`)**: `mean median std var min max sum count nunique
  first last pNN`, as one function, a list, a `{variable: function(s)}`
  dict, or a .json/.txt file. Columns are named `{variable}_{function}`
  (`pNN` → `{variable}_percentile_NN`); every dataset also gets `shot_count`.
- **Quality (`-y`)**: GEDI-H3's release 3 filters for every product the
  variables and query use, plus L2A's (L2A: `l2a_quality_flag_rel3 = 1`,
  `degrade_flag = 0`; L2B: `l2b_quality_flag_rel3 = 1`; L4A:
  `l4a_quality_flag_rel3 = 1`, `degrade_include_flag = 1`,
  `elev_highestreturn_outlier_flag = 0`; L4C: `l4c_quality_flag_rel3 = 1`).
- **Query (`-q`)** is a SQL condition, e.g. `-q "sensitivity_l2a > 0.98"`.
- **Region (`-r`)**: a vector file in any CRS, or a box `-r=W,S,E,N` (with
  `=`, since the box starts with a minus sign).
- **Image (`-i`, `gt_from_img`)**: one raster in any CRS, or tiles to mosaic,
  which must share a CRS. Their mosaic is saved as `<dataset>/image.vrt`, so
  keep the tiles where they are until the dataset is finished. Where tiles
  overlap, the last one by name wins; shots in gaps between tiles get NaN.
- **Time**: `-t0`/`-t1` as in GEDI-H3 (from the start of `-t0` to the first
  instant of `-t1`); time series with `-ti 1 -tu years`.

## Outputs

- **gt_aggregate**: per cell, `egiNN` (GEDI-H3's EGI hash) or `h3_NN` (H3
  index), the partition id (`egi12` / `h3_02`), `time_window` for a time
  series, the aggregates, `shot_count`, and the cell polygon as `geometry`
  (GeoParquet, lon/lat).
- **gt_rasterize**: float32 GeoTIFFs, one band per column. EGI is native in
  EPSG:6933 (level 6 is the GEDI L4B grid). H3 is drawn on a global
  EPSG:4326 grid, with pixels twice the hexagons' mean edge length, each
  taking the hexagon at its centre. Per partition (EGI) or tile (H3), or one
  mosaic per time window with `--merge`.
- **gt_from_img**: per shot, `shot_number`, `tile_id`, one column per band, one
  per window op (`{band}_{op}_{Z}x{Z}`), and with `-g` its `geometry`.

## Differences from GEDI-H3

- **Window ops ignore NoData.** GEDI-H3 runs scipy filters over the whole
  raster, where NoData pixels (and `mode='nearest'` edge padding) leak into
  neighbouring windows. Here each statistic uses only the valid pixels in
  the window, and is NaN when there are none. Mode ties go to the smallest value.
- **Queries are SQL, not pandas** (`-q "a > 1 AND b = 0"`), and variables
  can be SQL expressions, so profile elements like `rh_l2a[99]` need no
  flattened `rh_098` column.
- **Partitions follow this database, not GEDI-H3's.** GEDI-H3 stores shots
  by H3 level 3 cell; this database stores them by 1° tile. So `gt_from_img`
  works tile by tile, `-h3` aggregates use level 2 partitions (and `h3_02`
  where GEDI-H3 has `h3_03`), and H3 is not used at all unless you ask for
  `-h3`.
- **Partitions are derived from the output cell**, so a cell carried
  across a 160 km EGI tile edge (GEDI-H3's float carry) never splits
  between two partitions.
- **One file layout for all outputs**: a dataset directory of per-partition
  GeoParquet files, plus GeoTIFFs only from `gt_rasterize`. There is no
  `aggregate -R`; run `gt_rasterize` afterwards (H3 rasters need neighbouring
  partitions, which a single job doesn't have).
- **`shot_count` is always added**, and H3 rasters are sampled at pixel
  centres rather than interpolated (no geocube/UTM round trip).
- Rasterized GeoTIFFs are tiled GeoTIFFs, not COGs; ISO3 country codes as
  regions, `gh3_extract`, `gh3_from_polygon`, and custom Python aggregation
  functions are not supported.

## Registering a new DPS version

Only needed after changing this package's code. The algorithm
(`dps/algorithm_config.yml`) takes a dataset, a batch tag and a job index; each
submission's split is saved to `<dataset>/_jobs/<tag>.json`. The build installs
`environment.yml`, this package, and DuckDB's h3 extension.

Commit, register the new version with MAAP (e.g. `commit_and_run.py
dps/algorithm_config.yml`), test it with `--algo_version NEW_VERSION`, then make
it the default in `gtagg/cli.py` and `dps/algorithm_config.yml`.

## Tests

```bash
pytest tests
```
`tests/test_grids.py` checks the SQL EGI hashes against a numpy port of
GEDI-H3's algorithm, including points on pixel and tile edges.
`tests/test_sample.py` checks raster sampling, including mosaics of tiles.
