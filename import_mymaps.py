import os
import json
import requests
import zipfile
import io
import xml.etree.ElementTree as ET
import psycopg2
from dotenv import load_dotenv

# Load sensitive environment variables
load_dotenv()

MID = os.getenv('GOOGLE_MYMAPS_MID', '1cO41Yt3s5DGm9iT8UCFyNPPawDAb-Y0')
LOCAL_DB_FILE = 'local_coverage_areas.json'

POSTGRES_CONFIG_BAGUNDAL = {
    'host': os.getenv('PG_HOST', 'localhost'),
    'user': os.getenv('PG_USER', 'bagundal'),
    'password': os.getenv('PG_PASSWORD', 'BagundalAjo'),
    'dbname': os.getenv('PG_DB', 'coverage_system'),
    'port': int(os.getenv('PG_PORT', 5432))
}

def get_postgres_connection():
    return psycopg2.connect(**POSTGRES_CONFIG_BAGUNDAL)

def main():
    print(f"Downloading Google My Maps KMZ for mid: {MID}...")
    url = f"https://www.google.com/maps/d/kml?mid={MID}"
    r = requests.get(url, timeout=30)
    if r.status_code != 200:
        print(f"Error: Failed to fetch My Maps (HTTP {r.status_code})")
        return
        
    kml_content = None
    try:
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            kml_names = [name for name in z.namelist() if name.endswith('.kml')]
            if kml_names:
                kml_content = z.read(kml_names[0])
    except zipfile.BadZipFile:
        kml_content = r.content
        
    if not kml_content:
        print("Error: Could not retrieve KML content.")
        return
        
    print("Parsing KML boundaries...")
    namespaces = {'kml': 'http://www.opengis.net/kml/2.2'}
    root = ET.fromstring(kml_content)
    
    # Try PostgreSQL connection
    conn = None
    cursor = None
    postgis_active = False
    try:
        conn = get_postgres_connection()
        cursor = conn.cursor()
        print("Connected to PostgreSQL successfully.")
        
        # Check PostGIS
        try:
            cursor.execute("SELECT postgis_version();")
            if cursor.fetchone():
                postgis_active = True
                print("PostGIS is active in PostgreSQL.")
        except Exception as pg_err:
            conn.rollback()
            print("PostGIS not available in PostgreSQL, using Text Fallback.")
            
        # Create table if not exists
        if postgis_active:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS coverage_areas (
                    id SERIAL PRIMARY KEY,
                    name VARCHAR(255) UNIQUE NOT NULL,
                    area GEOMETRY(Polygon, 4326) NOT NULL
                );
            """)
            cursor.execute("""
                CREATE INDEX IF NOT EXISTS coverage_areas_area_idx ON coverage_areas USING GIST(area);
            """)
        else:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS coverage_areas (
                    id SERIAL PRIMARY KEY,
                    name VARCHAR(255) UNIQUE NOT NULL,
                    area TEXT NOT NULL
                );
            """)
        conn.commit()
    except Exception as e:
        print(f"Could not connect to PostgreSQL: {e}. Saving only to local JSON backup.")
        conn = None
        cursor = None

    # Load local json fallback
    local_areas = {}
    if os.path.exists(LOCAL_DB_FILE):
        try:
            with open(LOCAL_DB_FILE, 'r') as f:
                local_areas = json.load(f)
        except:
            pass

    imported_count = 0
    for placemark in root.findall('.//kml:Placemark', namespaces):
        name_elem = placemark.find('kml:name', namespaces)
        if name_elem is None or not name_elem.text:
            continue
        name = name_elem.text.strip()
        
        poly_elem = placemark.find('.//kml:Polygon', namespaces)
        if poly_elem is None:
            continue
            
        coord_elem = poly_elem.find('.//kml:coordinates', namespaces)
        if coord_elem is None or not coord_elem.text:
            continue
            
        coord_str = coord_elem.text.strip()
        coords = []
        for point_str in coord_str.split():
            parts = point_str.split(',')
            if len(parts) >= 2:
                try:
                    lng = float(parts[0])
                    lat = float(parts[1])
                    coords.append([lng, lat])
                except ValueError:
                    pass
                    
        if coords:
            # Ensure the polygon ring is closed (first and last coordinate must be equal)
            if coords[0] != coords[-1]:
                coords.append(coords[0])
                
            geojson = {
                'type': 'Polygon',
                'coordinates': [coords]
            }
            geojson_str = json.dumps(geojson)
            
            # Save to PostgreSQL
            if conn and cursor:
                try:
                    if postgis_active:
                        cursor.execute("""
                            INSERT INTO coverage_areas (name, area)
                            VALUES (%s, ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326))
                            ON CONFLICT (name) 
                            DO UPDATE SET area = EXCLUDED.area;
                        """, (name, geojson_str))
                    else:
                        cursor.execute("""
                            INSERT INTO coverage_areas (name, area)
                            VALUES (%s, %s)
                            ON CONFLICT (name) 
                            DO UPDATE SET area = EXCLUDED.area;
                        """, (name, geojson_str))
                    imported_count += 1
                except Exception as ex:
                    conn.rollback()
                    print(f"Failed to import '{name}' to PostgreSQL: {ex}")
            else:
                imported_count += 1
                
            # Always save to local JSON file
            local_areas[name] = geojson_str

    if conn and cursor:
        conn.commit()
        cursor.close()
        conn.close()
        print("PostgreSQL imports committed successfully.")
        
    with open(LOCAL_DB_FILE, 'w') as f:
        json.dump(local_areas, f, indent=4)
    print(f"Local JSON file updated successfully.")
    
    print(f"\nImport Completed! Successfully imported {imported_count} polygons from Google My Maps.")

if __name__ == '__main__':
    main()
