"""Raster sampling, against values computed directly from the pixel arrays."""

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from gtagg import sample

RES = 0.01


def write(path, data, west, north=0.0, nodata=None):
    with rasterio.open(path, "w", driver="GTiff", height=data.shape[0], width=data.shape[1],
                       count=1, dtype=data.dtype, crs="EPSG:4326", nodata=nodata,
                       transform=from_origin(west, north, RES, RES)) as dst:
        dst.write(data, 1)
    return str(path)


def centres(cols, rows, west, north=0.0):
    return west + (np.asarray(cols) + 0.5) * RES, north - (np.asarray(rows) + 0.5) * RES


@pytest.fixture
def tiles(tmp_path):
    """Two 10 x 10 tiles with a 5-column gap between them, and no NoData value."""
    rng = np.random.default_rng(0)
    a, b = rng.integers(1, 100, (2, 10, 10)).astype("uint16")
    d = tmp_path / "tiles"
    d.mkdir()
    write(d / "a.tif", a, 10.0)
    write(d / "b.tif", b, 10.15)
    return d, a, b


def read(path, cols, rows, windows=(), bands=(0,), west=10.0):
    with rasterio.open(path) as src:
        names = sample.band_names(path, src, list(bands))
        lon, lat = centres(cols, rows, west)
        return sample.sample(src, lon, lat, list(bands), names,
                             sample.parse_window_specs(windows))


def test_mosaic(tiles, tmp_path):
    d, a, b = tiles
    vrt = str(tmp_path / "image.vrt")
    sample.build_mosaic(sample.find_images([str(d)]), vrt)
    # in a; in the gap; in b; off the mosaic
    out = read(vrt, [9, 12, 15, 25], [4, 4, 4, 4], ["031", "037"])
    np.testing.assert_array_equal(out["image_b0"], [a[4, 9], np.nan, b[4, 0], np.nan])
    np.testing.assert_allclose(out["image_b0_mean_3x3"][[0, 2]],
                               [a[3:6, 8:10].mean(), b[3:6, 0:2].mean()])
    np.testing.assert_array_equal(out["image_b0_count_3x3"][:3], [6, 0, 6])


def test_window_across_tiles(tmp_path):
    a, b = np.arange(1, 201, dtype="uint16").reshape(2, 10, 10)
    images = [write(tmp_path / "a.tif", a, 10.0), write(tmp_path / "b.tif", b, 10.1)]
    vrt = str(tmp_path / "image.vrt")
    sample.build_mosaic(images, vrt)
    both = np.hstack([a, b])
    out = read(vrt, [9, 10], [5, 5], ["031"])
    np.testing.assert_allclose(out["image_b0_mean_3x3"],
                               [both[4:7, 8:11].mean(), both[4:7, 9:12].mean()])


def test_nodata_and_raster_edge(tmp_path):
    a = np.arange(1, 101, dtype="int16").reshape(10, 10)
    a[0, 1] = -1
    out = read(write(tmp_path / "a.tif", a, 10.0, nodata=-1), [0, 1], [0, 0], ["030", "037"])
    np.testing.assert_array_equal(out["a_b0"], [1, np.nan])
    np.testing.assert_array_equal(out["a_b0_count_3x3"], [3, 5])
    np.testing.assert_array_equal(out["a_b0_sum_3x3"], [1 + 11 + 12, 1 + 3 + 11 + 12 + 13])


def test_find_images(tiles):
    d, _, _ = tiles
    both = [str(d / "a.tif"), str(d / "b.tif")]
    assert sample.find_images([str(d)]) == both
    assert sample.find_images([str(d / "*.tif")]) == both
    assert sample.find_images(both) == both
    assert sample.find_images(both[:1]) == both[:1]
    with pytest.raises(SystemExit):
        sample.find_images([str(d / "*.vrt")])


def test_blocks(tmp_path, monkeypatch):
    # The same values whether the raster is read whole or in small blocks.
    a = np.random.default_rng(1).integers(1, 9, (40, 40)).astype("uint8")
    path = write(tmp_path / "a.tif", a, 10.0, nodata=3)
    pts = np.random.default_rng(2).integers(0, 40, (2, 500))
    whole = read(path, *pts, ["031", "053", "037"])
    monkeypatch.setattr(sample, "BLOCK", 7)
    for name, values in read(path, *pts, ["031", "053", "037"]).items():
        np.testing.assert_array_equal(values, whole[name])
    want = np.where(a == 3, np.nan, a)[pts[1], pts[0]]
    np.testing.assert_array_equal(whole["a_b0"], want)
