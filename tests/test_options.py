"""The options, as text, to a run's settings; and the DPS job forms."""

import os

import pytest
import yaml

from gtagg import options, store
from gtagg.cli import _args

AGG = {"name": "x", "region": "-85,44,-84,45", "variables": "rh98, agbd_l4a",
       "statistics": "mean, p95", "grid": "1km", "quality_filter": "yes",
       "start_date": "none", "end_date": "none", "time_step": "none", "filter": "none"}


def test_aggregate_spec():
    s = options.make_spec("aggregate", AGG)
    assert s["variables"] == {"rh98": "rh_l2a[99]", "agbd_l4a": "agbd_l4a"}
    assert s["statistics"] == ["mean", "p95"]
    assert (s["grid"], s["level"]) == ("egi", 6)
    assert s["quality"] and s["filter"] is None and s["windows"] == []
    assert options.make_spec("aggregate", {**AGG, "grid": "h3_6"})["level"] == 6
    assert s["id"] == options.make_spec("aggregate", dict(AGG))["id"]
    assert s["id"] != options.make_spec("aggregate", {**AGG, "grid": "2km"})["id"]


def test_time_series():
    s = options.make_spec("aggregate", {**AGG, "start_date": "2020-01-01",
                                         "end_date": "2022-01-01", "time_step": "1 year"})
    assert [w[0] for w in s["windows"]] == ["2020-01-01-to-2021-01-01",
                                            "2021-01-01-to-2022-01-01"]


@pytest.mark.parametrize("change", [
    {"grid": "3km"}, {"statistics": "average"}, {"quality_filter": "maybe"},
    {"start_date": "01/02/2020"}, {"time_step": "1 year"}, {"name": "my run"},
    {"variables": "none"},
])
def test_mistakes_stop_with_a_message(change):
    with pytest.raises(SystemExit) as e:
        options.make_spec("aggregate", {**AGG, **change})
    assert isinstance(e.value.code, str)


def test_sample_spec():
    s = options.make_spec("sample", {
        "name": "x", "raster": "s3://b/tiles/", "region": "raster", "column_names": "year",
        "window": "mode_3x3, mean_5x5", "variables": "none", "quality_filter": "no",
        "start_date": "none", "end_date": "none", "filter": "sensitivity_l2a > 0.98"})
    assert s["region"] is None and s["grid"] == "tile" and s["variables"] == {}
    assert s["raster"] == {"path": "s3://b/tiles", "column_names": ["year"],
                           "window": [{"op": "mode", "size": 3}, {"op": "mean", "size": 5}]}
    for bad in ("mode_4x4", "mode_3x5", "mode3", "fancy_3x3"):
        with pytest.raises(SystemExit):
            options.window(bad)


def test_unknown_column_suggests():
    s = options.make_spec("aggregate", {**AGG, "variables": "agbd"})
    with pytest.raises(SystemExit, match="agbd_l4a"):
        options.check_columns(s, {"agbd_l4a", "agbd_se_l4a", "rh_l2a"})


def test_part_and_share():
    assert options.part("3/20") == (3, 20)
    with pytest.raises(SystemExit):
        options.part("21/20")
    pids = [str(p) for p in range(1000)]
    shares = [store.share(p, 7) for p in pids]
    assert set(shares) == set(range(1, 8))
    assert shares == [store.share(p, 7) for p in pids]


def test_job_size():
    from gtagg import dps
    plan = {str(p): ["t"] * 4 for p in range(414)}  # CONUS at 2 km
    assert dps.n_jobs("aggregate", plan) == 23
    assert dps.n_jobs("aggregate", {"1": ["t"]}) == 1
    assert dps.n_jobs("sample", {str(p): ["t"] for p in range(20000)}) == dps.MAX_JOBS


def test_negative_values():
    assert _args("--region -85,44,-84,45 --name x") == ["--region=-85,44,-84,45", "--name", "x"]


@pytest.mark.parametrize("tool", ["aggregate", "sample"])
def test_dps_form_matches_options(tool):
    # The job form, the script that receives it and the command agree.
    dps = os.path.join(os.path.dirname(__file__), "..", "dps")
    form = yaml.safe_load(open(os.path.join(dps, f"{tool}.yml")))["inputs"]["positional"]
    fields = options.FIELDS[tool]
    assert [i["name"] for i in form] == [name for name, _, _ in fields]
    assert [i["default"] for i in form] == [default or "" for _, default, _ in fields]
    script = open(os.path.join(dps, f"{tool}.sh")).read()
    for i, (name, _, _) in enumerate(fields, start=1):
        assert f'--{name}="${{{i}}}"' in script
