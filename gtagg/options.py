"""The tools' options.

Every option is plain text, written the same way in the DPS job form, on
the command line and in a notebook. This module lists them (FIELDS), checks
them, and turns them into the settings of a run (a "spec").
"""

import datetime
import difflib
import hashlib
import json
import re

from gtagg import spec as specs

DATABASE = "s3://maap-ops-workspace/shared/ameliah/tiled_gedi_v3"

# Square cell sizes: GEDI-H3's EGI levels on EASE-Grid 2.0. "1km" is the
# GEDI L4B grid (cells of 1000.895 m); the others are in proportion.
GRID_SIZES = {"1m": 1, "5m": 2, "25m": 3, "100m": 4, "200m": 5, "1km": 6,
              "2km": 7, "10km": 8, "20km": 9, "40km": 10, "80km": 11, "160km": 12}
WINDOW_STATS = ("sum", "mean", "median", "mode", "std", "min", "max", "count", "range")

_SHOTS = [
    ("quality_filter", "yes", "yes or no: keep only good-quality shots"),
    ("start_date", "none", "use shots from this date on (YYYY-MM-DD), or none"),
    ("end_date", "none", "use shots before this date (YYYY-MM-DD), or none"),
]
_ENDING = [
    ("filter", "none", "an extra condition on the database's columns, e.g. "
                       "sensitivity_l2a > 0.98; or none"),
    ("part", "1/1", "which share of the work this job does: 1/1 is all of it, "
                    "3/20 is the third of 20 jobs"),
    ("output_folder", "dps", "dps (the job's own DPS output folder), or an s3:// "
                             "folder to write to"),
]
# (name, default, help), in the order of the DPS job forms. No default: required.
FIELDS = {
    "aggregate": [
        ("name", None, "a short name for this run; the output files are named after it"),
        ("region", None, "the area to map: W,S,E,N in degrees, or a vector file "
                         "(.gpkg, .geojson, .shp)"),
        ("variables", None, "what to map, separated by commas: rh98 (or any rhNN), "
                            "or database columns such as agbd_l4a"),
        ("statistics", "mean", "one or more of mean, median, std, min, max, sum, "
                               "count, p95 (any pNN), separated by commas"),
        ("grid", "1km", f"cell size: {', '.join(GRID_SIZES)} for squares, or "
                        "h3_6 (any h3_N) for H3 hexagons"),
        *_SHOTS,
        ("time_step", "none", "none for one map, or e.g. '1 year' or '6 months' for "
                              "a map of each period between start_date and end_date"),
        *_ENDING,
    ],
    "sample": [
        ("name", None, "a short name for this run; the output files are named after it"),
        ("raster", None, "the raster to read: a GeoTIFF, or a folder of GeoTIFF tiles"),
        ("region", "raster", "raster (everywhere the raster covers), or W,S,E,N in "
                             "degrees, or a vector file"),
        ("column_names", "none", "names for the raster's bands in the output table, "
                                 "separated by commas; none uses the raster's own"),
        ("window", "none", "none, or statistics of the pixels around each shot, e.g. "
                           "mode_3x3, mean_5x5"),
        ("variables", "none", "GEDI variables to add to the table, e.g. rh98, agbd_l4a; "
                              "or none"),
        *_SHOTS,
        *_ENDING,
    ],
}


def _none(text):
    text = (text or "").strip()
    return None if text.lower() in ("", "none") else text


def _list(text):
    return [t.strip() for t in (_none(text) or "").split(",") if t.strip()]


def variables(text):
    """{column name: SQL} of the variables. rhNN is the NNth relative height."""
    out = {}
    for item in _list(text):
        name, sep, expr = (s.strip() for s in item.partition("="))
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise SystemExit(f"'{item}' is not a variable name.")
        rh = re.fullmatch(r"rh(\d{1,3})", name)
        if not sep and rh and int(rh[1]) <= 100:
            expr = f"rh_l2a[{int(rh[1]) + 1}]"  # rh_l2a holds RH0 to RH100
        out[name] = expr if sep or rh else name
    return out


def statistics(text):
    stats = _list(text)
    for s in stats:
        try:
            specs.agg_sql(s, "x")
        except ValueError:
            raise SystemExit(f"'{s}' is not a statistic. Use mean, median, std, min, max, "
                             "sum, count, or a percentile like p95.")
    if not stats:
        raise SystemExit("Give at least one statistic, e.g. mean.")
    return stats


def grid(text):
    text = text.strip().lower().replace(" ", "")
    if text in GRID_SIZES:
        return "egi", GRID_SIZES[text]
    h3 = re.fullmatch(r"h3_(\d{1,2})", text)
    if h3 and int(h3[1]) <= 15:
        return "h3", int(h3[1])
    raise SystemExit(f"'{text}' is not a grid. Use a cell size ({', '.join(GRID_SIZES)}) "
                     "or an H3 level from h3_0 to h3_15.")


def yes_no(text):
    text = text.strip().lower()
    if text not in ("yes", "no"):
        raise SystemExit(f"quality_filter must be yes or no, not '{text}'.")
    return text == "yes"


def date(text, label):
    text = _none(text)
    if text is None:
        return None
    try:
        return str(datetime.date.fromisoformat(text))
    except ValueError:
        raise SystemExit(f"{label} must be a date like 2021-06-30, or none; not '{text}'.")


def time_windows(text, start, end):
    """[(label, start, end)] of a time series, or [] for a single map."""
    text = _none(text)
    if text is None:
        return []
    m = re.fullmatch(r"(\d+)\s*(year|month|week|day)s?", text.lower())
    if not m:
        raise SystemExit(f"time_step must be like '1 year' or '6 months', or none; not '{text}'.")
    if not (start and end):
        raise SystemExit("time_step needs both start_date and end_date.")
    return specs.time_windows(start, end, int(m[1]), m[2] + "s")


def window(text):
    """[{op, size}] from e.g. 'mode_3x3, mean_5x5'."""
    out = []
    for item in _list(text):
        m = re.fullmatch(r"([a-z]+)_(\d+)x(\d+)", item.lower())
        if not m or m[1] not in WINDOW_STATS or m[2] != m[3] or int(m[2]) % 2 == 0:
            raise SystemExit(
                f"'{item}' is not a window statistic. Write a statistic "
                f"({', '.join(WINDOW_STATS)}), then an odd window size: mode_3x3, mean_5x5.")
        out.append({"op": m[1], "size": int(m[2])})
    return out


def part(text):
    m = re.fullmatch(r"(\d+)/(\d+)", text.strip())
    if not m or not 1 <= int(m[1]) <= int(m[2]):
        raise SystemExit(f"part must be like 1/1 or 3/20, not '{text}'.")
    return int(m[1]), int(m[2])


def make_spec(tool, o):
    """The settings of a run, from its options as text ({field: text})."""
    name = o["name"].strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise SystemExit(f"The name '{name}' must be only letters, numbers, _ and -.")
    start, end = date(o["start_date"], "start_date"), date(o["end_date"], "end_date")
    spec = {
        "tool": tool,
        "name": name,
        "database": DATABASE,
        "region": _none(o["region"]),
        "quality": yes_no(o["quality_filter"]),
        "filter": _none(o["filter"]),
        "start_date": start,
        "end_date": end,
        "variables": variables(o["variables"]),
        "windows": [],
    }
    if tool == "aggregate":
        if not spec["variables"]:
            raise SystemExit("Give at least one variable, e.g. rh98.")
        spec["statistics"] = statistics(o["statistics"])
        spec["grid"], spec["level"] = grid(o["grid"])
        spec["windows"] = time_windows(o["time_step"], start, end)
    else:
        spec["grid"], spec["level"] = "tile", None
        if spec["region"] == "raster":
            spec["region"] = None
        spec["raster"] = {"path": o["raster"].strip().rstrip("/"),
                          "column_names": _list(o["column_names"]) or None,
                          "window": window(o["window"])}
    # What identifies the run: two jobs with the same id are parts of one run.
    spec["id"] = hashlib.sha1(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:12]
    return spec


def check_columns(spec, columns):
    """Stop, with suggestions, if a variable is not a column of the database."""
    for name, expr in spec["variables"].items():
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", expr) and expr not in columns:
            close = difflib.get_close_matches(expr, columns, n=5, cutoff=0.5)
            hint = f" Did you mean: {', '.join(close)}?" if close else ""
            raise SystemExit(f"The database has no column '{expr}'.{hint}")
