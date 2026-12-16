"""Read raster values at GEDI shots.

Each shot takes the value of the pixel it falls in. Window statistics
(e.g. mode_3x3) summarise the pixels around that pixel, skipping NoData
pixels and pixels off the raster's edge.
"""

import os
import re
import subprocess
import warnings

import boto3
import fsspec
import numpy as np
import rasterio
from rasterio.enums import ColorInterp
from rasterio.session import AWSSession
from rasterio.windows import Window
from pyproj import Transformer

BLOCK = 2048  # pixels: the raster is read in blocks of this size
def raster_env():
    """GDAL settings to read rasters on S3 with this session's credentials."""
    return rasterio.Env(session=AWSSession(boto3.Session()), GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR")


def open_path(raster, tmp):
    """What to open for the `raster` option: the raster itself, or, for a
    folder or wildcard of tiles, a mosaic of them written to `tmp`."""
    images = find_images([raster])
    if len(images) == 1:
        return images[0]
    vrt = os.path.join(tmp, "mosaic.vrt")
    build_mosaic(images, vrt)
    return vrt


def find_images(args):
    """The rasters that -i names: files, 'wildcards*.tif', or directories of .tif files."""
    if len(args) == 1 and "*" not in args[0] and not _is_dir(args[0]):
        return args  # anything GDAL opens
    out = []
    for arg in args:
        fs, p = fsspec.core.url_to_fs(arg)
        found = fs.glob(p.rstrip("/") + "/*.tif") if _is_dir(arg) else fs.glob(p)
        if not found:
            raise SystemExit(f"No rasters match {arg}")
        out += [fs.unstrip_protocol(f).removeprefix("file://") for f in found]
    return sorted(set(out))


def _is_dir(path):
    fs, p = fsspec.core.url_to_fs(path)
    return fs.isdir(p)


def build_mosaic(images, vrt):
    """Write a VRT mosaicking the images, which must share a CRS and bands.

    Gaps between images are NoData: where the images declare no NoData value
    of their own, GDAL would read gaps as 0, so an alpha band marks them.
    """
    with raster_env(), rasterio.open(images[0]) as src:
        alpha = [] if src.nodata is not None else ["-addalpha"]
    creds = AWSSession(boto3.Session()).get_credential_options()
    subprocess.run(
        ["gdalbuildvrt", "-q", "-strict", *alpha, vrt,
         *(i.replace("s3://", "/vsis3/", 1) for i in images)],
        check=True, env={**os.environ, **creds},
    )


def band_count(src):
    """The raster's number of bands, not counting alpha (a mask, not data)."""
    return sum(c != ColorInterp.alpha for c in src.colorinterp)


def band_names(raster, src, names=None):
    """Column names of the raster's bands: `names` if given, else the band
    descriptions stored in the raster, else {raster name}_b1, _b2, ..."""
    n = band_count(src)
    if names:
        if len(names) != n:
            raise SystemExit(f"column_names has {len(names)} names, but the raster "
                             f"has {n} band{'s' if n > 1 else ''}.")
        return names
    if all(src.descriptions[:n]):
        return list(src.descriptions[:n])
    prefix = re.sub(r"\W+", "_", os.path.splitext(os.path.basename(raster.rstrip("/")))[0])
    return [f"{prefix.strip('_')}_b{i + 1}" for i in range(n)]


def _mode(w):
    """Most common non-NaN value of each row (the smallest, on ties)."""
    s = np.sort(w, axis=1)  # NaNs sort last
    run = np.ones(s.shape, dtype=np.int16)
    for j in range(1, s.shape[1]):
        run[:, j] = np.where(s[:, j] == s[:, j - 1], run[:, j - 1] + 1, 1)
    run[np.isnan(s)] = 0
    out = s[np.arange(len(s)), run.argmax(axis=1)]
    out[run.max(axis=1) == 0] = np.nan
    return out


def _window_stat(w, op):
    # Windows of only NoData give NaN; numpy warns about each of them.
    with np.errstate(all="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        valid = np.isfinite(w)
        n = valid.sum(axis=1)
        if op == "count":
            return n.astype(float)
        if op == "mode":
            return _mode(w)
        stat = {
            "sum": np.nansum, "mean": np.nanmean, "median": np.nanmedian,
            "min": np.nanmin, "max": np.nanmax,
            "std": lambda a, axis: np.nanstd(a, axis=axis, ddof=0),
            "range": lambda a, axis: np.nanmax(a, axis=axis) - np.nanmin(a, axis=axis),
        }[op]
        out = stat(w, axis=1)
        out[n == 0] = np.nan  # nansum of nothing is 0, not missing
        return out


def sample(src, lon, lat, bands, names, window_ops, fillna=None, chunk=200_000):
    """{column: values} of the raster at the points.

    bands: 0-based indices of the raster bands to output.
    names: column names of all the raster's bands (see band_names).
    """
    to_ras = Transformer.from_crs("OGC:CRS84", src.crs, always_xy=True)
    x, y = to_ras.transform(lon, lat)
    inv = ~src.transform
    col, row = inv * (np.asarray(x), np.asarray(y))
    col, row = np.floor(col).astype(np.int64), np.floor(row).astype(np.int64)
    inside = (col >= 0) & (col < src.width) & (row >= 0) & (row < src.height)

    out = {names[b]: np.full(len(lon), np.nan) for b in bands}
    win_names = [f"{names[w['band']]}_{w['op']}_{w['size']}x{w['size']}" for w in window_ops]
    out.update({n: np.full(len(lon), np.nan) for n in win_names})
    if not inside.any():
        return out

    # Read the raster a block at a time, so memory doesn't grow with the
    # raster's resolution: only the blocks with points, padded for the windows.
    pad = max([w["size"] // 2 for w in window_ops], default=0)
    needed = sorted(set(bands) | {w["band"] for w in window_ops})
    inside = np.flatnonzero(inside)
    block = (row[inside] // BLOCK) * (src.width // BLOCK + 1) + col[inside] // BLOCK
    for b in np.unique(block):
        idx = inside[block == b]
        r0, r1 = row[idx].min() - pad, row[idx].max() + pad + 1
        c0, c1 = col[idx].min() - pad, col[idx].max() + pad + 1
        # The part of that on the raster; the rest stays NaN.
        top, bottom = max(r0, 0), min(r1, src.height)
        left, right = max(c0, 0), min(c1, src.width)
        data = np.full((len(needed), r1 - r0, c1 - c0), np.nan)
        data[:, top - r0:bottom - r0, left - c0:right - c0] = src.read(
            [b + 1 for b in needed],
            window=Window(left, top, right - left, bottom - top),
            masked=True, out_dtype="float64",
        ).filled(np.nan)
        if fillna is not None:
            data[np.isnan(data)] = fillna
        layer = dict(zip(needed, data))

        rr, cc = row[idx] - r0, col[idx] - c0
        for band in bands:
            out[names[band]][idx] = layer[band][rr, cc]
        for w, n in zip(window_ops, win_names):
            h = w["size"] // 2
            offsets = np.arange(-h, h + 1)
            for s in range(0, len(idx), chunk):
                r = rr[s:s + chunk, None, None] + offsets[None, :, None]
                c = cc[s:s + chunk, None, None] + offsets[None, None, :]
                vals = layer[w["band"]][r, c].reshape(len(r), -1)
                out[n][idx[s:s + chunk]] = _window_stat(vals, w["op"])
    return out
