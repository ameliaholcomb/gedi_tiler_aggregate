# gedi_tiler_aggregate

Two tools for GEDI data on MAAP. Both read the
[tiled GEDI database](https://github.com/ameliaholcomb/gedi_tiler), so there
are no granules to download.

| Tool | What it makes | Example |
|---|---|---|
| **gedi-tiler-aggregate** | A map: a statistic of a GEDI variable in every cell of a grid. You get a GeoTIFF and a table. | Mean canopy height (RH98) at 1 km over Gabon |
| **gedi-tiler-sample** | A table with one row per GEDI shot, holding the value of *your* raster at that shot. | The year of forest disturbance under every shot in the Congo basin |

Both are DPS algorithms, version `v1.0`. There are two ways to run them:

- **A small area: one job from the MAAP Jobs UI.** Nothing to install. See
  [One job](#one-job-from-the-jobs-ui).
- **A large area: many jobs at once, from a workspace.** One command splits the
  work over as many jobs as you ask for. See
  [Many jobs](#many-jobs-for-large-areas).

**How large is large?** One job takes roughly one minute for each 1°×1° square
of land. A 10°×10° region is about 100 squares, so about two hours as one job,
or ten minutes as 20 jobs.

## One job, from the Jobs UI

1. In the MAAP Jobs UI, choose the algorithm **gedi-tiler-aggregate** (or
   **gedi-tiler-sample**), version **v1.0**.
2. Fill in the form. Every field is explained below. Leave a field at its
   default if you don't need it.
3. Submit. When the job has finished, its output folder holds your results:
   `NAME.tif` and `NAME.parquet`, where NAME is the name you gave the run.

### The form: gedi-tiler-aggregate

| Field | What to write | Example |
|---|---|---|
| `name` | A short name for this run, made of letters, numbers, `_` and `-`. The output files are named after it. Use a new name for every new run. | `rh98_gabon` |
| `region` | The area to map. Either a box in degrees, as west,south,east,north, or the `s3://` address of a vector file (.gpkg, .geojson or .shp) of the area. | `8.5,-4,14.5,2.4` |
| `variables` | What to map. `rh98` is the 98th percentile of relative height (canopy height); any `rh0` to `rh100` works. Other variables are named as in the database, e.g. `agbd_l4a` (biomass), `cover_l2b`, `fhd_normal_l2b`. Separate several with commas. | `rh98, agbd_l4a` |
| `statistics` | What to calculate in each cell: `mean`, `median`, `std`, `min`, `max`, `sum`, `count`, or a percentile such as `p95`. Separate several with commas. | `mean, p95` |
| `grid` | The size of the cells: `1m`, `5m`, `25m`, `100m`, `200m`, `1km`, `2km`, `10km`, `20km`, `40km`, `80km` or `160km`. `1km` is the grid of the GEDI L4B product. For H3 hexagons instead of squares, write `h3_6` (levels `h3_0` to `h3_15`). | `1km` |
| `quality_filter` | `yes` to use only good-quality shots (recommended), `no` to use all. See [Quality filter](#quality-filter). | `yes` |
| `start_date` | Use shots from this date on, as YYYY-MM-DD. `none` for no limit. | `2020-01-01` |
| `end_date` | Use shots before this date. `none` for no limit. | `2023-01-01` |
| `time_step` | `none` makes one map. `1 year`, `6 months`, `1 month` and so on make one map for each period between `start_date` and `end_date`. | `1 year` |
| `filter` | `none`, or an extra condition on the database's columns. | `sensitivity_l2a > 0.98` |
| `part` | Leave at `1/1`. (It is how a large run is split: `3/20` is the third of 20 jobs.) | `1/1` |
| `output_folder` | Leave at `dps`. See [Where results go](#where-results-go). | `dps` |

### The form: gedi-tiler-sample

| Field | What to write | Example |
|---|---|---|
| `name` | A short name for this run, as above. | `jrc_congo` |
| `raster` | The `s3://` address of your raster: one GeoTIFF, or a folder of GeoTIFF tiles, which are read as one mosaic. Any projection works. | `s3://maap-ops-workspace/shared/USERNAME/jrc_tiles` |
| `region` | `raster` to use every shot the raster covers. Or a box or vector file, as above, to use only part of it. | `raster` |
| `column_names` | Names for the raster's bands in the table, one per band, separated by commas. `none` uses the names stored in the raster. | `disturbance_year` |
| `window` | `none`, or statistics of the pixels *around* each shot: a statistic (`sum`, `mean`, `median`, `mode`, `std`, `min`, `max`, `count`, `range`), then an odd window size. `mode_3x3` is the most common value in the 3×3 pixels centred on the shot. | `mode_3x3, mean_5x5` |
| `variables` | GEDI variables to add to the table, written as for gedi-tiler-aggregate. `none` for just the raster values. | `rh98, agbd_l4a` |
| `quality_filter`, `start_date`, `end_date`, `filter`, `part`, `output_folder` | As for gedi-tiler-aggregate. | |

**Where do I put my files?** A job can only read files that are on S3. Copy
your raster or region file into the `my-public-bucket` folder of your
workspace. A file at `my-public-bucket/jrc_tiles/` has the address
`s3://maap-ops-workspace/shared/USERNAME/jrc_tiles/`, with your MAAP username.

## Many jobs, for large areas

This needs a workspace, and a one-time installation in a terminal:

```bash
git clone https://github.com/ameliaholcomb/gedi_tiler_aggregate.git
cd gedi_tiler_aggregate
conda env create -f environment.yml
conda activate gtagg
pip install -e .
```

The commands `gt_aggregate` and `gt_sample` take the same options as the
forms above, plus `--jobs`, the number of jobs to split the work over.
(`notebooks/quickstart.ipynb` has these steps as a notebook.)

**1. Submit.** Mean RH98 at 1 km over a region file, as 20 jobs:

```bash
gt_aggregate --name rh98_conus --region ~/my-public-bucket/conus.gpkg \
    --variables rh98 --statistics mean --grid 1km --jobs 20
```

It checks your options, submits the jobs, and prints a link to watch them on
the MAAP console.

**2. When the jobs have ended, run the very same command again.** It
resubmits any job that failed, and nothing else. Repeat until it says that
all jobs have finished.

**3. Merge** the jobs' results into one map and one table:

```bash
gt_merge --name rh98_conus
```

This writes `rh98_conus.tif` and `rh98_conus.parquet` to the folder you are in.

Sampling a raster works the same way:

```bash
gt_sample --name jrc_congo --raster ~/my-public-bucket/jrc_tiles \
    --column_names disturbance_year --window mode_3x3 --variables rh98 --jobs 10
gt_merge --name jrc_congo
```

Without `--jobs`, both commands do the work in your workspace instead, and
write the results to a new folder named after the run. That is handy for
trying your options on a small area first.

### Where results go

With `--jobs`, you choose between two places. The default is `dps`.

| | `--output_folder dps` (default) | `--output_folder ~/my-public-bucket/my_run` |
|---|---|---|
| Where the files are | In each job's own DPS output folder, like any other DPS job | All together in the folder you name |
| The Jobs UI shows each job's output | Yes | No |
| If a job fails | The job is redone from its start | The job carries on from where it stopped |
| Merging | `gt_merge --name NAME` | `gt_merge --name NAME --output_folder ~/my-public-bucket/my_run` |

Choose a folder of your own for very large runs, where redoing a whole job
would cost hours. The folder must be in `my-public-bucket` or
`my-private-bucket`. Otherwise the default is simplest.

A run submitted from the Jobs UI as a single job needs no merging: the job
writes the finished `NAME.tif` and `NAME.parquet` itself.

## What you get

**gedi-tiler-aggregate**

- `NAME.tif`: a GeoTIFF with one band per statistic, for example `rh98_mean`,
  and a last band, `shot_count`, of the number of shots in each cell. Cells
  with no shots are empty (NoData). With a `time_step` there is one file per
  period, such as `NAME_2020-01-01-to-2021-01-01.tif`.
  Square grids are in the EASE-Grid 2.0 projection (EPSG:6933), the same grid
  as GEDI L4B. Hexagons are drawn on a latitude/longitude grid (EPSG:4326).
- `NAME.parquet`: a GeoParquet table with one row per cell: the cell's id
  (`egi06` for a 1 km grid, `h3_06` for `h3_6`), the statistics, `shot_count`,
  the period (`time_window`) if there is a `time_step`, and the cell's outline
  (`geometry`). It opens in QGIS, in R with `sfarrow::st_read_parquet()`, and
  in Python with `geopandas.read_parquet()`.

**gedi-tiler-sample**

- `NAME.parquet`: a GeoParquet table with one row per shot: `shot_number`,
  `tile_id` (the shot's tile in the database), any GEDI variables you asked
  for, one column per raster band, one per window statistic (such as
  `disturbance_year_mode_3x3`), and the shot's location (`geometry`).
  A shot on a NoData pixel, or off the raster, has an empty value.

## Good to know

### Quality filter

`quality_filter: yes` keeps shots that pass the recommended quality flags of
GEDI release 3. Which flags depends on the variables you use:

| If you use variables from | Shots must have |
|---|---|
| Any product | `l2a_quality_flag_rel3 = 1` and `degrade_flag = 0` |
| L2B (names ending `_l2b`) | also `l2b_quality_flag_rel3 = 1` |
| L4A (ending `_l4a`) | also `l4a_quality_flag_rel3 = 1`, `degrade_include_flag = 1`, `elev_highestreturn_outlier_flag = 0` |
| L4C (ending `_l4c`) | also `l4c_quality_flag_rel3 = 1` |

So a map of `rh98, agbd_l4a` together uses slightly fewer shots than a map of
`rh98` alone: only the shots that are good for both.

### Other notes

- **Names.** A run is found by its name, so use each name once. Starting a
  different run under a used name stops with a message.
- **Dates.** `end_date` itself is not included: `2023-01-01` means up to the
  end of 2022.
- **Window statistics** use only the valid pixels in the window, and are empty
  when there are none.
- **Mosaics.** Where raster tiles overlap, the last one by file name is used.
- **Memory.** The database is stored as 1°×1° tiles. A map is worked out in
  blocks of about 160 km (or large hexagons, for H3 grids), each reading the
  few tiles it touches, so memory use stays small however large the region is.

## For developers

- **Advanced use.** If you need something these tools don't do, query the
  [tiled GEDI database](https://github.com/ameliaholcomb/gedi_tiler) directly.
- **Tests:** `pytest tests`.
- **How the code is organised:** `gtagg/options.py` lists every option once;
  the DPS forms (`dps/*.yml`), the scripts DPS runs (`dps/*.sh`) and the
  commands are checked against it by the tests. `gtagg/grids.py` explains how
  the work is split.
- **Releasing a new version.** After changing the code: set `VERSION` in
  `gtagg/__init__.py` and `algorithm_version` in both `dps/*.yml` files,
  commit, then register each algorithm, for example with
  `commit_and_run.py dps/aggregate.yml --version v1.1`.
- **Relation to GEDI-H3.** The tools follow
  [GEDI-H3](https://github.com/tiagodc/GEDI-H3)'s `gh3_aggregate` and
  `gh3_from_img`: the square grids are its EGI grids with the same cell ids,
  and the quality filter is its release 3 filter. Unlike GEDI-H3, window
  statistics skip NoData pixels, and H3 maps use pixels of one hexagon edge
  length, so that no hexagon is left out.
