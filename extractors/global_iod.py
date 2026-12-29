import pandas as pd
import requests as rq
import ssl
import sys
import urllib3
import warnings
import logging
from datetime import datetime, timedelta
from pathlib import Path
from urllib3.util.ssl_ import create_urllib3_context
from typing import Dict, Any
from import_utils import save_dataset, ensure_datasets_dir
import os

# Offline compatibility.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from offline_io import track_run, record_series  # noqa: E402
OFFLINE_ENABLED = True

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Suppress warnings
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
warnings.simplefilter(action='ignore', category=FutureWarning)
warnings.filterwarnings("ignore")

# ensure_datasets_dir is now imported from import_utils

def ensure_updates_dir() -> Path:
    """Ensure the updates directory exists and return its path"""
    from dotenv import load_dotenv
    from import_utils import get_datasets_dir
    load_dotenv(__import__('pathlib').Path(__file__).resolve().parents[1] / '.env')
    assets_dir = os.getenv('ASSETS_DIR')
    if not assets_dir:
        # Default to datasets_dir/../assets if not set
        datasets_dir = get_datasets_dir()
        assets_dir = str(datasets_dir.parent / 'assets')
    updates_dir = Path(assets_dir)
    updates_dir.mkdir(parents=True, exist_ok=True)
    return updates_dir

class TLSAdapter(rq.adapters.HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        ctx = create_urllib3_context()
        ctx.check_hostname=True
        ctx.verify_mode = ssl.CERT_REQUIRED
        kwargs['ssl_context'] = ctx
        return super(TLSAdapter, self).init_poolmanager(*args, **kwargs)

def year_decimal_to_date(year_decimal: float) -> str:
    """Convert decimal year to date string"""
    year = int(year_decimal)
    days_in_year = (datetime(year+1,1,1)-datetime(year,1,1)).days
    days_passed = round((year_decimal - year) * days_in_year)
    date = datetime(year,1,1) + timedelta(days=days_passed)
    return date.strftime('%Y-%m-%d')

class GlobalIODExtractor:
    def __init__(self):
        self.url = 'https://sealevel.jpl.nasa.gov/api/v1/chartable_values/?category=254&per_page=-1&order=x+ascc'
        self.filename = 'GLOBAL_CLIMATE_IOD_HISTORICAL'
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/89.0.4389.82 Safari/537.36"
        }
        
        # Setup session with TLS adapter
        self.session = rq.session()
        self.session.mount('https://', TLSAdapter())
    
    def _fetch_data(self) -> str:
        """Fetch data from the URL"""
        try:
            response = self.session.get(self.url, headers=self.headers, verify=True)
            response.raise_for_status()
            return response.text
        except rq.exceptions.RequestException as e:
            logger.error(f"Error fetching data from URL: {str(e)}")
            raise
    
    def _process_data(self, raw_data: str) -> pd.DataFrame:
        """Process the raw data into a DataFrame"""
        try:
            # Read JSON data
            df = pd.read_json(raw_data)
            df = pd.DataFrame(list(df['items']))
            
            # Filter and rename columns
            df = df.filter(['x','y'], axis=1)
            df.columns = ['Date', 'IOD']
            
            # Convert date from decimal year to datetime
            df['Date'] = df['Date'].apply(pd.to_numeric)
            df['Date'] = df['Date'].apply(year_decimal_to_date)
            df['Date'] = pd.to_datetime(df['Date'])
            
            return df
            
        except Exception as e:
            logger.error(f"Error processing data: {str(e)}")
            raise
    
    def _update_metadata(self, max_date: pd.Timestamp) -> None:
        """Update the metadata file with the latest data information"""
        try:
            updates_path = ensure_updates_dir() / 'updates.xlsx'
            
            if updates_path.exists():
                updates = pd.read_excel(updates_path)
                updates_f = updates[updates.filename == self.filename]
                
                if not updates_f.empty:
                    ind_num = updates_f.index.tolist()
                    if max_date > updates.max_date[ind_num].iloc[0]:
                        updates.at[ind_num[0], 'Change'] = 'YES'
                        updates.at[ind_num[0], 'max_date'] = max_date
                        updates.to_excel(updates_path, index=False)
                        logger.info(f"Updated metadata with new max date: {max_date}")
                    else:
                        logger.info("No updates needed in metadata")
                else:
                    logger.warning(f"No entry found for {self.filename} in updates.xlsx")
            else:
                logger.warning("updates.xlsx not found")
                
        except Exception as e:
            logger.error(f"Error updating metadata: {str(e)}")
            raise
    
    def _save_data(self, df: pd.DataFrame) -> None:
        """Save the DataFrame to a CSV file"""
        try:
            output_dir = ensure_datasets_dir()
            output_path = output_dir / f"{self.filename}.csv"
            save_dataset(df, output_path, index=False)
            logger.info(f"Data saved to {output_path}")
        except Exception as e:
            logger.error(f"Error saving data: {str(e)}")
            raise
    
    def extract(self) -> pd.DataFrame:
        """Main method to extract and process data"""
        try:
            logger.info("Starting Global IOD data extraction")
            
            # Fetch data
            raw_data = self._fetch_data()
            
            # Process data
            df = self._process_data(raw_data)
            
            # Update metadata
            max_date = df.Date.max()
            self._update_metadata(max_date)
            
            # Save data
            self._save_data(df)
            
            logger.info(f"Successfully extracted data up to {max_date}")
            return df
            
        except Exception as e:
            logger.error(f"Failed to extract Global IOD data: {str(e)}")
            raise

def run():
    """Entry point for the extractor"""
    with track_run("global_iod") as stats:
        try:
            extractor = GlobalIODExtractor()
            df = extractor.extract()

            df_db = (
                df.assign(date=pd.to_datetime(df["Date"]).dt.date)
                  .rename(columns={"IOD": "value"})
                  .dropna(subset=["value"])
                  [["date", "value"]]
                  .drop_duplicates(subset=["date"], keep="last")
            )
            result = record_series(df_db, series_id="GLOBAL_CLIMATE_IOD_HISTORICAL",
                                   run_id=stats["run_id"])
            stats["rows_written"] += result.rows_written
            stats["rows_added"]   += result.rows_added
            stats["rows_revised"] += result.rows_revised

            max_date = df.Date.max()
            logger.info(f"Latest data point: {max_date}")
            return df

        except Exception as e:
            logger.error(f"Error running Global IOD extractor: {str(e)}")
            raise

if __name__ == "__main__":
    run()