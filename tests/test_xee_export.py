"""Tests for opening Earth Engine images with xee for COG exports.

xee 0.1 replaced ``scale`` and ``geometry`` with an explicit pixel grid
(``crs_transform`` and ``shape_2d``). xee 0.1 needs Python 3.11, so QGIS builds
on older Pythons still get xee 0.0.x and both call styles have to work.
"""

import math
import sys
import types

import pytest

from gee_data_catalogs.core import xee_utils

RECTANGLE = {
    "type": "Polygon",
    "coordinates": [[[-84, 35.9], [-83.9, 35.9], [-83.9, 36], [-84, 36], [-84, 35.9]]],
}


class FakeRegion:
    """Stand-in for an ``ee.Geometry``."""

    def getInfo(self):
        """Return the region as GeoJSON, as Earth Engine does."""
        return RECTANGLE


class NewBackend:
    """``open_dataset`` parameters of xee 0.1 and later."""

    def open_dataset(self, filename_or_obj, crs, crs_transform, shape_2d):
        """Accept the xee 0.1 grid arguments."""


class OldBackend:
    """``open_dataset`` parameters of xee 0.0.x."""

    def open_dataset(self, filename_or_obj, crs=None, scale=None, geometry=None):
        """Accept the xee 0.0.x grid arguments."""


@pytest.fixture
def open_with(monkeypatch):
    """Open a dataset against a fake backend and return what xarray received."""

    def _open(backend):
        calls = []
        xarray = types.ModuleType("xarray")
        xarray.open_dataset = lambda obj, engine, **kwargs: calls.append(
            (obj, engine, kwargs)
        )
        xee = types.ModuleType("xee")
        xee.EarthEngineBackendEntrypoint = backend
        monkeypatch.setitem(sys.modules, "xarray", xarray)
        monkeypatch.setitem(sys.modules, "xee", xee)
        monkeypatch.setattr(xee_utils, "scale_in_crs_units", lambda scale, crs: scale)
        monkeypatch.setattr(
            xee_utils,
            "pixel_grid",
            lambda geojson, crs, scale: ((scale, 0, 0, 0, -scale, 0), (4, 3)),
        )
        region = FakeRegion()
        xee_utils.open_image_dataset("image", region, "EPSG:3857", 30)
        ((obj, engine, kwargs),) = calls
        assert obj == "image"
        assert engine is backend
        return region, kwargs

    return _open


def test_new_xee_gets_a_pixel_grid(open_with):
    """xee 0.1 rejects ``scale`` and ``geometry``, so neither may be passed."""
    _, kwargs = open_with(NewBackend)
    assert kwargs == {
        "crs": "EPSG:3857",
        "crs_transform": (30, 0, 0, 0, -30, 0),
        "shape_2d": (4, 3),
    }


def test_old_xee_still_gets_scale_and_geometry(open_with):
    """xee 0.0.x has no pixel grid parameters."""
    region, kwargs = open_with(OldBackend)
    assert kwargs == {"crs": "EPSG:3857", "scale": 30, "geometry": region}


class FakeImage:
    """Stand-in for ``ee.Image``."""

    def __init__(self, image=None):
        """Accept the image to wrap."""

    def clip(self, region):
        """Return the image itself."""
        return self


class Opened(Exception):
    """Raised once the backend has accepted the arguments."""


@pytest.mark.parametrize("backend", [NewBackend, OldBackend])
@pytest.mark.parametrize("worker", ["single", "time_series"])
def test_export_workers_open_the_image(monkeypatch, backend, worker):
    """Both export threads pass arguments that the installed xee accepts (#78)."""
    from gee_data_catalogs.dialogs import catalog_dock

    def open_dataset(obj, engine, **kwargs):
        backend().open_dataset(obj, **kwargs)
        raise Opened

    ee = types.ModuleType("ee")
    ee.Image = FakeImage
    ee.ImageCollection = type("ImageCollection", (), {})
    xarray = types.ModuleType("xarray")
    xarray.open_dataset = open_dataset
    xee = types.ModuleType("xee")
    xee.EarthEngineBackendEntrypoint = backend
    for module in (ee, xarray, xee):
        monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(xee_utils, "scale_in_crs_units", lambda scale, crs: scale)
    monkeypatch.setattr(xee_utils, "pixel_grid", lambda *args: ((1, 0, 0), (4, 3)))

    options = {"region": FakeRegion(), "scale": 30, "crs": "EPSG:3857"}
    if worker == "single":
        thread = catalog_dock.ExportWorkerThread(
            "image", FakeImage(), output_path="out.tif", **options
        )
        export = thread._export_image
    else:
        thread = catalog_dock.TimeSeriesExportWorkerThread(
            [FakeImage()], ["2025"], output_folder="", base_name="ts", **options
        )

        def export():
            thread._export_single_image(FakeImage(), "out.tif")

    with pytest.raises(Opened):
        export()


def test_pixel_grid_covers_the_region():
    """The grid is north up, aligned to the scale and covers the region."""
    pytest.importorskip("pyproj")
    pytest.importorskip("shapely")
    transform, (width, height) = xee_utils.pixel_grid(RECTANGLE, "EPSG:3857", 30)
    x_scale, _, x_min, _, y_scale, y_max = transform
    assert (x_scale, y_scale) == (30, -30)
    # Web Mercator bounds of the rectangle.
    west, east = (6378137 * math.radians(lon) for lon in (-84, -83.9))
    south, north = (
        6378137 * math.log(math.tan(math.radians(45 + lat / 2))) for lat in (35.9, 36)
    )
    assert west - 30 < x_min <= west
    assert north <= y_max < north + 30
    assert east <= x_min + width * 30 < east + 30
    assert south - 30 < y_max - height * 30 <= south


def test_pixel_grid_covers_curved_edges():
    """A parallel bends in UTM, so the corners alone do not bound the region."""
    pyproj = pytest.importorskip("pyproj")
    pytest.importorskip("shapely")
    region = {
        "type": "Polygon",
        "coordinates": [[[-84, 50], [-78, 50], [-78, 51], [-84, 51], [-84, 50]]],
    }
    transform, (_, height) = xee_utils.pixel_grid(region, "EPSG:32617", 30)
    to_utm = pyproj.Transformer.from_crs("EPSG:4326", "EPSG:32617", always_xy=True)
    south = to_utm.transform(-81, 50)[1]
    assert transform[5] - height * 30 <= south


def test_pixel_grid_follows_long_curved_edges():
    """The grid still reaches the lowest point of an edge in a large region."""
    pyproj = pytest.importorskip("pyproj")
    pytest.importorskip("shapely")
    region = {
        "type": "Polygon",
        "coordinates": [
            [[-84.15, 40], [-54, 40], [-54, 70], [-84.15, 70], [-84.15, 40]]
        ],
    }
    transform, (_, height) = xee_utils.pixel_grid(region, "EPSG:32617", 1)
    to_utm = pyproj.Transformer.from_crs("EPSG:4326", "EPSG:32617", always_xy=True)
    south = to_utm.transform(-81, 40)[1]
    assert transform[5] - height <= south


@pytest.mark.parametrize("size", [0, 0.0001])
def test_pixel_grid_has_two_pixels_per_axis(size):
    """rioxarray reads the pixel size from the coordinates, so it needs two."""
    pytest.importorskip("pyproj")
    pytest.importorskip("shapely")
    region = {
        "type": "Polygon",
        "coordinates": [
            [
                [10, 20],
                [10 + size, 20],
                [10 + size, 20 + size],
                [10, 20 + size],
                [10, 20],
            ]
        ],
    }
    _, shape_2d = xee_utils.pixel_grid(region, "EPSG:3857", 1000)
    assert shape_2d == (2, 2)


def test_scale_is_converted_to_the_units_of_the_crs():
    """The dialog asks for meters, xee expects the units of the CRS."""
    pytest.importorskip("pyproj")
    assert xee_utils.scale_in_crs_units(30, "EPSG:3857") == pytest.approx(30)
    assert xee_utils.scale_in_crs_units(30, "EPSG:4326") == pytest.approx(
        30 / 111319.49, rel=1e-6
    )
    # US survey feet.
    assert xee_utils.scale_in_crs_units(30, "EPSG:2263") == pytest.approx(
        30 * 3937 / 1200
    )
