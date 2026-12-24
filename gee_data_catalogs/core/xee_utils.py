"""
xee helpers for GEE Data Catalogs

This module opens Earth Engine images as xarray datasets for the COG exports.
"""

import inspect
import math


def scale_in_crs_units(scale, crs):
    """Convert a resolution in meters to the units of a CRS.

    Args:
        scale: Resolution in meters.
        crs: Coordinate reference system string.

    Returns:
        The resolution in the units of the CRS, such as degrees for EPSG:4326.
    """
    from pyproj import CRS

    crs = CRS.from_user_input(crs)
    # Meters per unit, or radians per unit for a geographic CRS.
    factor = crs.axis_info[0].unit_conversion_factor
    if crs.is_geographic:
        factor *= crs.ellipsoid.semi_major_metre
    return scale / factor


def pixel_grid(geojson, crs, scale):
    """Return the north-up pixel grid that covers a region.

    Args:
        geojson: Region as a GeoJSON geometry in longitude and latitude.
        crs: Coordinate reference system string of the grid.
        scale: Pixel size in the units of the CRS.

    Returns:
        A tuple of the affine transform (6 values) and the (width, height).
    """
    import shapely
    from pyproj import Transformer
    from shapely.geometry import shape

    geometry = shape(geojson)
    west, south, east, north = geometry.bounds
    # Straight edges can bend when projected, so project points along them too.
    step = min(max(east - west, north - south) / 100, 0.01)
    if step > 0:
        geometry = shapely.segmentize(geometry, step)

    lon, lat = shapely.get_coordinates(geometry).T
    transformer = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    x, y = transformer.transform(lon, lat)

    # rioxarray takes the pixel size from the coordinates when it writes the
    # GeoTIFF, so it needs at least two pixels in each direction.
    left = math.floor(x.min() / scale)
    right = max(math.ceil(x.max() / scale), left + 2)
    bottom = math.floor(y.min() / scale)
    top = max(math.ceil(y.max() / scale), bottom + 2)
    transform = (scale, 0.0, left * scale, 0.0, -scale, top * scale)
    return transform, (right - left, top - bottom)


def open_image_dataset(image, region, crs, scale):
    """Open an ee.Image as an xarray dataset.

    Args:
        image: The ee.Image to open.
        region: ee.Geometry that the dataset has to cover.
        crs: Coordinate reference system string.
        scale: Resolution in meters.

    Returns:
        The xarray.Dataset that reads the image.
    """
    import xarray as xr
    import xee

    engine = xee.EarthEngineBackendEntrypoint
    scale = scale_in_crs_units(scale, crs)

    # xee 0.1 replaced scale and geometry with an explicit pixel grid. It needs
    # Python 3.11, so QGIS on an older Python still has xee 0.0.x.
    if "crs_transform" in inspect.signature(engine.open_dataset).parameters:
        crs_transform, shape_2d = pixel_grid(region.getInfo(), crs, scale)
        grid = {"crs_transform": crs_transform, "shape_2d": shape_2d}
    else:
        grid = {"scale": scale, "geometry": region}

    return xr.open_dataset(image, engine=engine, crs=crs, **grid)
