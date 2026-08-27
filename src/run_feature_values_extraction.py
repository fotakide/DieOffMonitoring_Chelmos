'''
######################################################################
## ARISTOTLE UNIVERSITY OF THESSALONIKI
## PERSLAB
## REMOTE SENSING AND EARTH OBSERVATION TEAM
##
## DATE:             Aug-2026
## SCRIPT:           run_feature_values_extraction.py
## AUTHOR:           Vangelis Fotakidis (fotakidis@topo.auth.gr)
##
## DESCRIPTION:      Script to extract z_normalized, tcd2023 and copdem values per water-stress
##                   pixel into a CSV/XLSX table >>> (venv) python run_feature_values_extraction.py
##
#######################################################################
'''

from utils.utils import setup_logger, mkdir

import datetime, pytz
import argparse, sys

import geopandas as gpd

from pathlib import Path

from feature_values_extraction import feature_values_extraction


SHAPEFILE = '../anciliary/drought_2025_merged_v3/drought_2025_merged_v3.shp'
CSV_PATH = '../anciliary/drought_2025_merged_v3/drought_2025_merged_v3_odc_extracted.csv'
XLSX_PATH = '../anciliary/drought_2025_merged_v3/drought_2025_merged_v3_odc_extracted.xlsx'
TILE_GEOJSON = '../anciliary/grid_20_v2_Chelmos.geojson'


def resolve_tile_id(shapefile: str, tile_geojson_filepath: str = TILE_GEOJSON) -> str:
    '''Name the log after the grid tile(s) the vector layer falls in, e.g. x09_y10.'''
    try:
        aoi = gpd.read_file(shapefile).to_crs('EPSG:3035')
        tiles = gpd.read_file(tile_geojson_filepath).to_crs('EPSG:3035')

        hit = tiles[tiles.intersects(aoi.union_all())]
        if len(hit):
            return '-'.join(sorted(str(t) for t in hit['tile_ids']))
    except Exception:
        pass

    return Path(shapefile).stem


if __name__ == "__main__":
    p = argparse.ArgumentParser(
        description="Extract z_normalized / tcd2023 / copdem values per rasterized polygon pixel."
    )
    p.add_argument("--shapefile", default=SHAPEFILE, help="Path to the polygon layer to rasterize")
    p.add_argument("--csv", default=CSV_PATH, help="Output CSV path")
    p.add_argument("--xlsx", default=XLSX_PATH, help="Output XLSX path")
    p.add_argument("--start-date", default='2023-04-01', help="Start of the monitoring period")
    p.add_argument("--end-date", default='2026-05-31', help="End of the monitoring period")
    p.add_argument("--tile-id", default=None, help="Tile id used in the log filename (default: auto)")
    p.add_argument("--no-all-touched", action="store_true",
                   help="Burn only pixels whose centre falls inside a polygon")
    args = p.parse_args()

    tile_id = args.tile_id or resolve_tile_id(args.shapefile)

    # Set up logger.
    mkdir("../logs/feature_extraction")
    log = setup_logger(
        logger_name='featextract_',
        logger_path=f'../logs/feature_extraction/feature_extraction_{tile_id}_{datetime.datetime.now(pytz.timezone("Europe/Athens")).strftime("%Y%m%dT%H%M%S")}.log',
        logger_format='%(asctime)s - %(levelname)s - %(filename)s:%(lineno)d - %(message)s',
    )

    log.info(f'[>] Feature value extraction | tile: {tile_id} | layer: {args.shapefile}')

    try:
        feature_values_extraction(
            shapefile=args.shapefile,
            csv_path=args.csv,
            xlsx_path=args.xlsx,
            start_date=args.start_date,
            end_date=args.end_date,
            all_touched=not args.no_all_touched,
        )
        log.info(f'✔ Processed {args.shapefile} -> {args.csv} | {args.xlsx}')
        sys.exit(0)
    except Exception:
        import logging
        logging.exception("Fatal error in feature_values_extraction.py")
        sys.exit(1)
