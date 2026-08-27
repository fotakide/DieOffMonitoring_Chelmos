'''
######################################################################
## ARISTOTLE UNIVERSITY OF THESSALONIKI
## PERSLAB
## REMOTE SENSING AND EARTH OBSERVATION TEAM
##
## DATE:             Aug-2026
## SCRIPT:           feature_values_extraction.py
## AUTHOR:           Vangelis Fotakidis (fotakidis@topo.auth.gr)
##
## DESCRIPTION:      Rasterize a water-stress polygon layer onto the native z_normalized grid
##                   (EPSG:3035 | 10m) and extract per-pixel NDVI_z/EVI_z/PSRI2_z time series
##                   plus tcd2023 and copdem ancillary values into a CSV/XLSX table
##
#######################################################################
'''

import datacube

import numpy as np
import pandas as pd
import xarray as xr
import geopandas as gpd

import odc.geo
import odc.geo.xr
from odc.geo import CRS

from rasterio.enums import MergeAlg
from dea_tools.spatial import xr_rasterize

import time
from pathlib import Path

from utils.utils import mkdir
from utils.utils import nas_patch

import warnings
import logging
import gc
warnings.filterwarnings('ignore')
logging.getLogger("distributed.worker.memory").setLevel(logging.ERROR)


# Measurements of z_normalized, lowercased into the time-series column prefixes.
ZNORM_MEASUREMENTS = ['NDVI_z', 'EVI_z', 'PSRI2_z']

# Hard limits of the .xlsx format (one row/column is reserved for the header).
XLSX_MAX_ROWS = 1_048_575
XLSX_MAX_COLS = 16_384


def _load_vectors(shapefile: str) -> gpd.GeoDataFrame:
    '''Read the polygon layer and reproject it to the analysis CRS (EPSG:3035).'''
    gdf = gpd.read_file(shapefile)
    logging.info(f'Read {len(gdf)} features from {shapefile} | native CRS: {gdf.crs}')

    if gdf.crs is None:
        msg = f'✖✖✖ FAILED : {shapefile} carries no CRS, cannot reproject to EPSG:3035'
        logging.error(msg)
        raise RuntimeError(msg)

    gdf = gdf.to_crs('EPSG:3035')
    logging.info(f'Reprojected vectors to {gdf.crs}')

    # The shapefile's own OBJECTID_1 is constant (0) and unusable as a key, so burn our own.
    gdf['poly_id'] = np.arange(1, len(gdf) + 1, dtype='uint32')

    return gdf


def _assert_native_grid(ds: xr.Dataset):
    '''Guard the EPSG:3035 / 10m native grid contract of the z_normalized product.'''
    geobox = ds.odc.geobox
    resolution = geobox.resolution

    logging.info(f'Loaded grid | shape: {geobox.shape} | crs: {geobox.crs} | resolution: {resolution}')
    logging.info(f'Loaded grid | transform: {tuple(geobox.transform)[:6]}')

    if geobox.crs != CRS('EPSG:3035'):
        msg = f'✖✖✖ FAILED : expected EPSG:3035 but z_normalized loaded as {geobox.crs}'
        logging.error(msg)
        raise RuntimeError(msg)

    if abs(resolution.x) != 10 or abs(resolution.y) != 10:
        msg = f'✖✖✖ FAILED : expected native 10m resolution but z_normalized loaded at {resolution}'
        logging.error(msg)
        raise RuntimeError(msg)


def feature_values_extraction(
    shapefile: str,
    csv_path: str,
    xlsx_path: str,
    start_date: str = '2023-04-01',
    end_date: str = '2026-05-31',
    all_touched: bool = True,
):
    logging.info('#######################################################################')

    start_time = time.time()
    logging.info(f'Starting feature value extraction | {start_date} -> {end_date}')

    dc = datacube.Datacube(app='featextract', env='droughtchelmos')

    logging.info('Read vector layer and reproject to EPSG:3035')
    gdf = _load_vectors(shapefile)
    minx, miny, maxx, maxy = gdf.total_bounds
    logging.info(f'Vector bounds (EPSG:3035) | x: {minx:.2f} - {maxx:.2f} | y: {miny:.2f} - {maxy:.2f}')

    logging.info('Load z_normalized over the vector extent')
    query = dict(
        x=(minx, maxx),
        y=(miny, maxy),
        crs='EPSG:3035',
        output_crs='EPSG:3035',
        resolution=odc.geo.resyx_(-10, 10),
        align=(0, 0),
    )
    ds_z = dc.load(
        product='z_normalized',
        measurements=ZNORM_MEASUREMENTS,
        time=(start_date, end_date),
        patch_url=nas_patch,
        **query
    )

    if ds_z.sizes.get('time', 0) == 0:
        msg = f'✖✖✖ FAILED : no z_normalized datasets found for {start_date} -> {end_date}'
        logging.error(msg)
        raise RuntimeError(msg)

    _assert_native_grid(ds_z)
    logging.info(f'Loaded z_normalized | {ds_z.sizes["time"]} time steps | {list(ds_z.data_vars)}')

    # Single source of grid truth for every subsequent load and for the rasterization.
    template = ds_z.isel(time=0, drop=True)

    logging.info('Load tcd2023 on the z_normalized grid')
    ds_tcd = dc.load(
        product='tcd2023',
        measurements=['tcd'],
        like=template,
        patch_url=nas_patch
    ).isel(time=0, drop=True)
    # tcd is a 0-100 percentage stored as uint8 with 255 as nodata.
    tcd = ds_tcd['tcd'].where(ds_tcd['tcd'] != 255).astype('float32')
    logging.info(f'Loaded tcd2023 | valid pixels: {int(np.isfinite(tcd.values).sum())}')

    logging.info('Load copdem on the z_normalized grid')
    ds_dem = dc.load(
        product='copdem',
        measurements=['elevation', 'aspect'],
        like=template,
        patch_url=nas_patch
    ).isel(time=0, drop=True)
    elevation = ds_dem['elevation'].astype('float32')
    aspect = ds_dem['aspect'].astype('float32')
    logging.info(f'Loaded copdem | elevation & aspect on {ds_dem.odc.geobox.shape}')

    logging.info(f'Rasterize vectors onto the z_normalized grid | all_touched={all_touched}')
    poly_id_grid = xr_rasterize(
        gdf, template, attribute_col='poly_id',
        all_touched=all_touched, dtype='uint32', verbose=False
    ).values

    # Second pass with the strict centre-in-polygon rule, kept as a filterable flag.
    poly_id_centre = xr_rasterize(
        gdf, template, attribute_col='poly_id',
        all_touched=False, dtype='uint32', verbose=False
    ).values

    # Third pass summing a constant 1 per feature, so a pixel knows how many polygons hit it.
    gdf_count = gdf.copy()
    gdf_count['burn_one'] = np.uint32(1)
    n_polys_grid = xr_rasterize(
        gdf_count, template, attribute_col='burn_one',
        all_touched=all_touched, dtype='uint32', merge_alg=MergeAlg.add, verbose=False
    ).values
    del gdf_count
    gc.collect()

    mask = poly_id_grid > 0
    n_pixels = int(mask.sum())
    n_features_burned = int(np.unique(poly_id_grid[mask]).size)
    logging.info(f'Rasterized | {n_pixels} pixels | {n_features_burned} of {len(gdf)} features carry a pixel')
    if n_features_burned < len(gdf):
        logging.info(
            f'{len(gdf) - n_features_burned} sub-pixel features share a pixel with a neighbour and were '
            f'overwritten by the burn; the n_polys column preserves how many polygons hit each pixel'
        )
    logging.info(f'Pixels whose centre also falls inside a polygon: {int((poly_id_centre > 0).sum())}')

    if n_pixels == 0:
        msg = '✖✖✖ FAILED : rasterization produced no pixels, vectors do not overlap the z_normalized grid'
        logging.error(msg)
        raise RuntimeError(msg)

    logging.info('Build the per-pixel dataframe')
    # Pixel-centre coordinates, broadcast to the full grid then masked down to the burned pixels.
    xx, yy = np.meshgrid(template['x'].values, template['y'].values)

    data = {
        'poly_id': poly_id_grid[mask],
        'x': xx[mask],
        'y': yy[mask],
        'centre_in_poly': poly_id_centre[mask] > 0,
        'n_polys': n_polys_grid[mask],
    }
    del xx, yy
    gc.collect()

    # Carry the only vector attribute that actually varies across the layer.
    if 'layer' in gdf.columns:
        layer_lookup = pd.Series(gdf['layer'].values, index=gdf['poly_id'].values)
        data['layer'] = layer_lookup.reindex(data['poly_id']).values

    data['tcd'] = tcd.values[mask]
    data['elevation'] = elevation.values[mask]
    data['aspect'] = aspect.values[mask]

    # Time series, grouped by variable and ordered by date: ndvi_z_202304 ... psri2_z_202605
    times = pd.to_datetime(ds_z['time'].values)
    for measurement in ZNORM_MEASUREMENTS:
        values = ds_z[measurement].values
        for i, timestamp in enumerate(times):
            column = f'{measurement.lower()}_{timestamp.strftime("%Y%m")}'
            data[column] = values[i][mask]
        logging.info(f'Extracted {len(times)} monthly columns | {measurement.lower()}_*')
        del values
        gc.collect()

    df = pd.DataFrame(data)
    del data
    gc.collect()

    logging.info(f'Dataframe built | {df.shape[0]} rows x {df.shape[1]} columns')
    for column in ['tcd', 'elevation', 'aspect']:
        logging.info(f'Non-null values | {column}: {int(df[column].notna().sum())} / {len(df)}')

    logging.info(f'Write CSV -> {csv_path}')
    mkdir(str(Path(csv_path).parent))
    df.to_csv(csv_path, index=False)

    if df.shape[0] > XLSX_MAX_ROWS or df.shape[1] > XLSX_MAX_COLS:
        logging.error(
            f'✖ Skipping XLSX: {df.shape[0]} rows x {df.shape[1]} columns exceeds the Excel limit of '
            f'{XLSX_MAX_ROWS} x {XLSX_MAX_COLS}. The CSV at {csv_path} holds the full table.'
        )
    else:
        logging.info(f'Write XLSX -> {xlsx_path}')
        mkdir(str(Path(xlsx_path).parent))
        df.to_excel(xlsx_path, index=False, engine='openpyxl')

    logging.info(f'')
    logging.info(f'             ✔✔✔ COMPLETED: {df.shape[0]} pixels x {df.shape[1]} columns | In {round((time.time() - start_time)/60, 2)} minutes')
    logging.info(f'')
    logging.info('#######################################################################')

    return df
