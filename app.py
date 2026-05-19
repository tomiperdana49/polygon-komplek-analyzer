import os
import json
import traceback
import mysql.connector
import psycopg2
from psycopg2 import sql
from flask import Flask, jsonify, request, render_template_string
from flask_cors import CORS
from dotenv import load_dotenv

# Load sensitive environment variables from .env
load_dotenv()

app = Flask(__name__)
CORS(app)

# Default Google My Maps MID
DEFAULT_MID = os.getenv('GOOGLE_MYMAPS_MID', '1cO41Yt3s5DGm9iT8UCFyNPPawDAb-Y0')

# Database configuration loaded dynamically from .env
MYSQL_CONFIG = {
    'host': os.getenv('MYSQL_HOST', 'db.mdn.nusa.net.id'),
    'user': os.getenv('MYSQL_USER', 'ro_cdr'),
    'password': os.getenv('MYSQL_PASSWORD', 'dXF2tm5dcbGUfkNKme9tWcYsELXP5Od2EGYEvt57'),
    'database': os.getenv('MYSQL_DB', 'Nusanet'),
    'port': int(os.getenv('MYSQL_PORT', 3306))
}

POSTGRES_CONFIG_BAGUNDAL = {
    'host': os.getenv('PG_HOST', 'localhost'),
    'user': os.getenv('PG_USER', 'bagundal'),
    'password': os.getenv('PG_PASSWORD', 'BagundalAjo'),
    'dbname': os.getenv('PG_DB', 'coverage_system'),
    'port': int(os.getenv('PG_PORT', 5432))
}

POSTGRES_CONFIG_TOMI = {
    'host': os.getenv('PG_HOST', 'localhost'),
    'user': 'tomi',
    'password': '',
    'dbname': os.getenv('PG_DB', 'coverage_system'),
    'port': int(os.getenv('PG_PORT', 5432))
}

# Global database status
postgres_status = {
    'connected': False,
    'postgis_active': False,
    'user_used': None,
    'error': None
}

def get_mysql_connection():
    return mysql.connector.connect(**MYSQL_CONFIG)

def get_postgres_connection():
    global postgres_status
    # Try with bagundal user first
    try:
        conn = psycopg2.connect(**POSTGRES_CONFIG_BAGUNDAL)
        postgres_status['connected'] = True
        postgres_status['user_used'] = 'bagundal'
        postgres_status['error'] = None
        return conn
    except Exception as e:
        # Try with tomi user
        try:
            conn = psycopg2.connect(**POSTGRES_CONFIG_TOMI)
            postgres_status['connected'] = True
            postgres_status['user_used'] = 'tomi'
            postgres_status['error'] = None
            return conn
        except Exception as e2:
            postgres_status['connected'] = False
            postgres_status['user_used'] = None
            postgres_status['error'] = f"Bagundal error: {str(e)}. Tomi error: {str(e2)}"
            raise Exception("Could not connect to PostgreSQL with bagundal or tomi user.")

def init_postgres_db():
    global postgres_status
    try:
        conn = get_postgres_connection()
        cursor = conn.cursor()
        
        # Test if PostGIS is installed/creatable
        postgis_available = False
        try:
            cursor.execute("CREATE EXTENSION IF NOT EXISTS postgis;")
            conn.commit()
            cursor.execute("SELECT postgis_version();")
            version = cursor.fetchone()
            if version:
                postgis_available = True
                postgres_status['postgis_active'] = True
                print(f"PostGIS is active: {version[0]}")
        except Exception as pg_err:
            conn.rollback()
            postgres_status['postgis_active'] = False
            print("PostGIS not available, falling back to python geometry calculations:", str(pg_err))

        # Create table based on PostGIS availability
        if postgis_available:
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
            # Fallback table where geometry is stored as a GeoJSON text string
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS coverage_areas (
                    id SERIAL PRIMARY KEY,
                    name VARCHAR(255) UNIQUE NOT NULL,
                    area TEXT NOT NULL
                );
            """)
        conn.commit()
        cursor.close()
        conn.close()
    except Exception as e:
        print("Error initializing PostgreSQL database:", str(e))
        # Create a local fallback JSON file database if Postgres isn't working at all
        postgres_status['connected'] = False
        postgres_status['error'] = str(e)

# Python Ray-Casting algorithm for fallback geometry checking (supports holes!)
def is_point_in_polygon(lat, lon, polygon_coordinates):
    """
    Checks if a point (lat, lon) is inside a GeoJSON polygon coordinate list.
    polygon_coordinates is a list of rings: [[[lng, lat], [lng, lat], ...], [hole1...]]
    """
    if not polygon_coordinates:
        return False
    
    def ray_cast(x, y, ring):
        inside = False
        n = len(ring)
        if n < 3:
            return False
        p1x, p1y = ring[0]
        for i in range(n + 1):
            p2x, p2y = ring[i % n]
            if y > min(p1y, p2y):
                if y <= max(p1y, p2y):
                    if x <= max(p1x, p2x):
                        if p1y != p2y:
                            xinters = (y - p1y) * (p2x - p1x) / (p2y - p1y) + p1x
                        if p1x == p2x or x <= xinters:
                            inside = not inside
            p1x, p1y = p2x, p2y
        return inside

    # Check exterior ring (first ring)
    exterior = polygon_coordinates[0]
    if not ray_cast(lon, lat, exterior):
        return False
        
    # Check interior rings (holes)
    for hole in polygon_coordinates[1:]:
        if ray_cast(lon, lat, hole):
            return False # Point inside a hole is outside the polygon
            
    return True

# Local fallback file-based database for polygons if PostgreSQL is entirely broken
LOCAL_DB_FILE = 'local_coverage_areas.json'

def get_local_coverage_areas():
    if not os.path.exists(LOCAL_DB_FILE):
        with open(LOCAL_DB_FILE, 'w') as f:
            json.dump({}, f)
        return {}
    try:
        with open(LOCAL_DB_FILE, 'r') as f:
            return json.load(f)
    except:
        return {}

def save_local_coverage_area(name, geojson_str):
    areas = get_local_coverage_areas()
    areas[name] = geojson_str
    with open(LOCAL_DB_FILE, 'w') as f:
        json.dump(areas, f, indent=4)

def delete_local_coverage_area(name):
    areas = get_local_coverage_areas()
    if name in areas:
        del areas[name]
        with open(LOCAL_DB_FILE, 'w') as f:
            json.dump(areas, f, indent=4)
        return True
    return False

# Database Initialization
init_postgres_db()

@app.route('/')
def index():
    # We serve a stunning high-quality front-end directly from Python
    # This keeps it in a single file and ensures it runs seamlessly
    return render_template_string(HTML_TEMPLATE, default_mid=DEFAULT_MID)

@app.route('/api/status')
def get_db_status():
    global postgres_status
    # Re-verify PostgreSQL connection status on demand
    try:
        conn = get_postgres_connection()
        postgres_status['connected'] = True
        postgres_status['error'] = None
        
        cursor = conn.cursor()
        try:
            cursor.execute("SELECT postgis_version();")
            postgres_status['postgis_active'] = True
        except:
            conn.rollback()
            postgres_status['postgis_active'] = False
        cursor.close()
        conn.close()
    except Exception as e:
        postgres_status['connected'] = False
        postgres_status['error'] = str(e)
        postgres_status['postgis_active'] = False
        
    return jsonify(postgres_status)

@app.route('/api/kompleks')
def get_kompleks():
    try:
        conn = get_mysql_connection()
        cursor = conn.cursor()
        # Query distinct complexes that have coordinates and valid status
        query = """
            SELECT DISTINCT k.name 
            FROM CustomerServices cs 
            INNER JOIN GoogleMap gm 
                ON gm.`type` = 'cs' AND gm.`typeId` = cs.CustServId 
            LEFT JOIN Services s on cs.ServiceId = s.ServiceId
            LEFT JOIN ServiceGroup sg on s.ServiceGroup = sg.ServiceGroup
            LEFT JOIN komplek k ON cs.komplek_id = k.id 
            WHERE cs.CustStatus != 'NA' 
            AND sg.ServiceGroupTypeId = 1
            AND gm.latitude IS NOT NULL 
            AND gm.longitude IS NOT NULL
            AND k.name IS NOT NULL 
            AND k.name != ''
            ORDER BY k.name;
        """
        cursor.execute(query)
        rows = cursor.fetchall()
        kompleks = [row[0] for row in rows]
        cursor.close()
        conn.close()
        return jsonify(kompleks)
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/coverage-areas')
def get_coverage_areas():
    areas = []
    # Try PostgreSQL first
    if postgres_status['connected']:
        try:
            conn = get_postgres_connection()
            cursor = conn.cursor()
            if postgres_status['postgis_active']:
                cursor.execute("SELECT name, ST_AsGeoJSON(area) FROM coverage_areas ORDER BY name;")
            else:
                cursor.execute("SELECT name, area FROM coverage_areas ORDER BY name;")
            rows = cursor.fetchall()
            for row in rows:
                try:
                    areas.append({
                        'name': row[0],
                        'geometry': json.loads(row[1])
                    })
                except:
                    pass
            cursor.close()
            conn.close()
            return jsonify(areas)
        except Exception as e:
            print("Postgres fetch failed, falling back to local JSON database:", str(e))
    
    # Fallback to local JSON
    local_areas = get_local_coverage_areas()
    for name, geojson_str in local_areas.items():
        try:
            areas.append({
                'name': name,
                'geometry': json.loads(geojson_str)
            })
        except:
            pass
    return jsonify(areas)

@app.route('/api/coverage-areas/<name>')
def get_coverage_area_by_name(name):
    # Try PostgreSQL first
    if postgres_status['connected']:
        try:
            conn = get_postgres_connection()
            cursor = conn.cursor()
            if postgres_status['postgis_active']:
                cursor.execute("SELECT ST_AsGeoJSON(area) FROM coverage_areas WHERE name = %s;", (name,))
            else:
                cursor.execute("SELECT area FROM coverage_areas WHERE name = %s;", (name,))
            row = cursor.fetchone()
            cursor.close()
            conn.close()
            if row:
                return jsonify(json.loads(row[0]))
        except Exception as e:
            print(f"Postgres fetch for {name} failed:", str(e))
            
    # Local fallback
    local_areas = get_local_coverage_areas()
    if name in local_areas:
        try:
            return jsonify(json.loads(local_areas[name]))
        except:
            pass
            
    return jsonify(None)

@app.route('/api/coverage-areas/save', methods=['POST'])
def save_coverage_area():
    data = request.json
    name = data.get('name')
    geojson = data.get('geometry')
    
    if not name or not geojson:
        return jsonify({'error': 'Name and Geometry are required'}), 400
        
    geojson_str = json.dumps(geojson)
    success = False
    engine_used = "Local File"

    # Try PostgreSQL
    if postgres_status['connected']:
        try:
            conn = get_postgres_connection()
            cursor = conn.cursor()
            if postgres_status['postgis_active']:
                # Save geometry using ST_GeomFromGeoJSON
                cursor.execute("""
                    INSERT INTO coverage_areas (name, area)
                    VALUES (%s, ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326))
                    ON CONFLICT (name) 
                    DO UPDATE SET area = EXCLUDED.area;
                """, (name, geojson_str))
                engine_used = "PostgreSQL (PostGIS)"
            else:
                # Save as text fallback
                cursor.execute("""
                    INSERT INTO coverage_areas (name, area)
                    VALUES (%s, %s)
                    ON CONFLICT (name) 
                    DO UPDATE SET area = EXCLUDED.area;
                """, (name, geojson_str))
                engine_used = "PostgreSQL (Text Fallback)"
            conn.commit()
            cursor.close()
            conn.close()
            success = True
        except Exception as e:
            print("Failed to save to PostgreSQL, using local file backup:", str(e))
            
    if not success:
        # Fallback to local json
        save_local_coverage_area(name, geojson_str)
        engine_used = "Local JSON File"
        
    return jsonify({
        'success': True,
        'message': f"Coverage area '{name}' saved successfully.",
        'engine': engine_used
    })

@app.route('/api/coverage-areas/delete', methods=['POST'])
def delete_coverage_area():
    data = request.json
    name = data.get('name')
    if not name:
        return jsonify({'error': 'Name is required'}), 400
        
    success = False
    
    # Try PostgreSQL
    if postgres_status['connected']:
        try:
            conn = get_postgres_connection()
            cursor = conn.cursor()
            cursor.execute("DELETE FROM coverage_areas WHERE name = %s;", (name,))
            conn.commit()
            cursor.close()
            conn.close()
            success = True
        except Exception as e:
            print("Failed to delete from PostgreSQL:", str(e))
            
    # Try local fallback too
    deleted_local = delete_local_coverage_area(name)
    if deleted_local:
        success = True
        
    if success:
        return jsonify({'success': True, 'message': f"Deleted coverage area '{name}'"})
    return jsonify({'success': False, 'error': 'Coverage area not found'}), 404

@app.route('/api/check-coverage')
def check_coverage():
    komplek_arg = request.args.get('komplek', '')
    status_filter = request.args.get('status', 'all')  # inside, outside, all
    
    if not komplek_arg:
        return jsonify({'error': 'Parameter "komplek" is required'}), 400
        
    try:
        # 1. Fetch data from MySQL
        # Clean complex name for PG checking
        clean_komplek_name = komplek_arg[1:] if komplek_arg.startswith('!') else komplek_arg
        
        # Connect to MySQL and get customer coordinates
        mysql_conn = get_mysql_connection()
        cursor = mysql_conn.cursor()
        
        if komplek_arg.startswith('!'):
            query = """
                SELECT cs.CustServId, k.name, gm.latitude, gm.longitude, cs.installation_address 
                FROM GoogleMap gm 
                INNER JOIN CustomerServices cs 
                    ON gm.`type` = 'cs' AND gm.`typeId` = cs.CustServId 
                LEFT JOIN Services s on cs.ServiceId = s.ServiceId
                LEFT JOIN ServiceGroup sg on s.ServiceGroup = sg.ServiceGroup
                LEFT JOIN komplek k ON cs.komplek_id = k.id 
                WHERE cs.CustStatus != 'NA' 
                AND sg.ServiceGroupTypeId = 1
                AND gm.latitude IS NOT NULL 
                AND gm.longitude IS NOT NULL
                AND (k.name != %s OR k.name IS NULL)
            """
            cursor.execute(query, (clean_komplek_name,))
        else:
            query = """
                SELECT cs.CustServId, k.name, gm.latitude, gm.longitude, cs.installation_address
                FROM GoogleMap gm 
                INNER JOIN CustomerServices cs 
                    ON gm.`type` = 'cs' AND gm.`typeId` = cs.CustServId 
                LEFT JOIN Services s on cs.ServiceId = s.ServiceId
                LEFT JOIN ServiceGroup sg on s.ServiceGroup = sg.ServiceGroup
                LEFT JOIN komplek k ON cs.komplek_id = k.id 
                WHERE cs.CustStatus != 'NA' 
                AND sg.ServiceGroupTypeId = 1
                AND gm.latitude IS NOT NULL 
                AND gm.longitude IS NOT NULL
                AND k.name = %s;
            """
            cursor.execute(query, (clean_komplek_name,))
            
        customer_data = cursor.fetchall()
        cursor.close()
        mysql_conn.close()
        
        # 2. Get the Coverage Area polygon geometry
        polygon_geom = None
        db_engine = "Pure Python"
        
        # Try fetching from PostgreSQL
        if postgres_status['connected']:
            try:
                conn = get_postgres_connection()
                pg_cursor = conn.cursor()
                if postgres_status['postgis_active']:
                    pg_cursor.execute("SELECT ST_AsGeoJSON(area) FROM coverage_areas WHERE name = %s;", (clean_komplek_name,))
                    db_engine = "PostgreSQL (PostGIS)"
                else:
                    pg_cursor.execute("SELECT area FROM coverage_areas WHERE name = %s;", (clean_komplek_name,))
                    db_engine = "PostgreSQL (Text Fallback)"
                row = pg_cursor.fetchone()
                pg_cursor.close()
                conn.close()
                if row:
                    polygon_geom = json.loads(row[0])
            except Exception as pg_err:
                print("Failed to fetch polygon from PostgreSQL in check_coverage:", str(pg_err))
                
        # If not found in PG, try local JSON
        if not polygon_geom:
            local_areas = get_local_coverage_areas()
            if clean_komplek_name in local_areas:
                try:
                    polygon_geom = json.loads(local_areas[clean_komplek_name])
                    db_engine = "Local File"
                except:
                    pass

        results = []
        inside_count = 0
        outside_count = 0
        
        # 3. Perform spatial checks for each customer coordinate
        if polygon_geom and polygon_geom.get('type') == 'Polygon':
            poly_coords = polygon_geom.get('coordinates', [])
            
            for cust_serv_id, name, latitude, longitude, installation_address in customer_data:
                # Spatial check
                is_inside = False
                
                # If PostGIS is active, we could do it in DB, but doing it in python using our fast raycast 
                # avoids running hundreds of individual PostgreSQL network requests, making the endpoint extremely fast!
                try:
                    lat_f = float(latitude)
                    lon_f = float(longitude)
                    is_inside = is_point_in_polygon(lat_f, lon_f, poly_coords)
                except Exception as ex:
                    print("Error parsing coordinates:", ex)
                    
                status_str = 'inside' if is_inside else 'outside'
                
                if is_inside:
                    inside_count += 1
                else:
                    outside_count += 1
                    
                # Filter results based on parameter
                if status_filter == 'all' or status_str == status_filter:
                    results.append({
                        'CustServId': cust_serv_id,
                        'komplek': name,
                        'latitude': float(latitude),
                        'longitude': float(longitude),
                        'installation_address': installation_address,
                        'status': status_str
                    })
        else:
            # No polygon coverage area exists for this complex yet
            for cust_serv_id, name, latitude, longitude, installation_address in customer_data:
                results.append({
                    'CustServId': cust_serv_id,
                    'komplek': name,
                    'latitude': float(latitude),
                    'longitude': float(longitude),
                    'installation_address': installation_address,
                    'status': 'unknown'
                })
            
        total_customers = len(customer_data)
        
        return jsonify({
            'komplek_arg': komplek_arg,
            'clean_komplek_name': clean_komplek_name,
            'status_filter': status_filter,
            'engine': db_engine,
            'has_polygon': polygon_geom is not None,
            'polygon_geometry': polygon_geom,
            'total_customers': total_customers,
            'inside_count': inside_count,
            'outside_count': outside_count,
            'coverage_percentage': round((inside_count / total_customers * 100), 2) if total_customers > 0 else 0.0,
            'customers': results
        })
        
    except Exception as e:
        traceback.print_exc()
        return jsonify({'error': str(e), 'trace': traceback.format_exc()}), 500

@app.route('/api/mymaps/sync', methods=['POST'])
def sync_google_mymaps():
    data = request.json or {}
    mid = data.get('mid', DEFAULT_MID)
    
    try:
        url = f"https://www.google.com/maps/d/kml?mid={mid}"
        import requests
        import zipfile
        import io
        import xml.etree.ElementTree as ET
        
        r = requests.get(url, timeout=30)
        if r.status_code != 200:
            return jsonify({'error': f'Failed to download Google Map: HTTP {r.status_code}'}), 400
            
        kml_content = None
        try:
            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                kml_names = [name for name in z.namelist() if name.endswith('.kml')]
                if kml_names:
                    kml_content = z.read(kml_names[0])
        except zipfile.BadZipFile:
            kml_content = r.content
            
        if not kml_content:
            return jsonify({'error': 'No KML content found in downloaded file.'}), 400
            
        namespaces = {'kml': 'http://www.opengis.net/kml/2.2'}
        root = ET.fromstring(kml_content)
        
        imported_count = 0
        
        conn = None
        cursor = None
        has_postgis = postgres_status['connected'] and postgres_status['postgis_active']
        
        if postgres_status['connected']:
            try:
                conn = get_postgres_connection()
                cursor = conn.cursor()
            except:
                pass
                
        local_areas = get_local_coverage_areas()
        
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
                        if has_postgis:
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
                    except Exception as e:
                        conn.rollback()
                        print(f"Failed PG save for {name}: {e}")
                        
                local_areas[name] = geojson_str
                imported_count += 1
                
        if conn and cursor:
            try:
                conn.commit()
                cursor.close()
                conn.close()
            except:
                pass
                
        with open(LOCAL_DB_FILE, 'w') as f:
            json.dump(local_areas, f, indent=4)
            
        return jsonify({
            'success': True,
            'message': f"Successfully synchronized {imported_count} complexes boundaries from Google My Maps!",
            'count': imported_count
        })
        
    except Exception as ex:
        traceback.print_exc()
        return jsonify({'error': str(ex), 'trace': traceback.format_exc()}), 500

# Embedded Premium Web UI HTML / CSS / JavaScript template
HTML_TEMPLATE = r"""
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Polygon Coverage Analyzer</title>
    
    <!-- Google Fonts -->
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
    <link href="https://fonts.googleapis.com/css2?family=Outfit:wght@300;400;500;600;700;800&family=Plus+Jakarta+Sans:wght@300;400;500;600;700&display=swap" rel="stylesheet">
    
    <!-- Leaflet Map CSS & JS -->
    <link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" integrity="sha256-p4NxAoJBhIIN+hmNHrzRCf9tD/miZyoHS5obTRR9BMY=" crossorigin="" />
    <script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js" integrity="sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo=" crossorigin=""></script>
    
    <!-- Leaflet Draw CSS & JS -->
    <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/leaflet.draw/1.0.4/leaflet.draw.css" />
    <script src="https://cdnjs.cloudflare.com/ajax/libs/leaflet.draw/1.0.4/leaflet.draw.js"></script>

    <!-- FontAwesome Icons -->
    <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css" />

    <style>
        :root {
            --bg-color: #0b0f19;
            --surface-color: rgba(17, 24, 39, 0.7);
            --border-color: rgba(255, 255, 255, 0.08);
            --primary-color: #6366f1;
            --primary-hover: #4f46e5;
            --primary-glow: rgba(99, 102, 241, 0.2);
            --text-main: #f3f4f6;
            --text-secondary: #9ca3af;
            --success-color: #10b981;
            --success-glow: rgba(16, 185, 129, 0.15);
            --danger-color: #ef4444;
            --danger-glow: rgba(239, 68, 68, 0.15);
            --warning-color: #f59e0b;
            --glass-blur: blur(12px);
            --font-main: 'Outfit', sans-serif;
            --font-sub: 'Plus Jakarta Sans', sans-serif;
        }

        * {
            box-sizing: border-box;
            margin: 0;
            padding: 0;
            user-select: none;
        }

        body {
            font-family: var(--font-main);
            background-color: var(--bg-color);
            color: var(--text-main);
            height: 100vh;
            overflow: hidden;
            background-image: 
                radial-gradient(at 10% 20%, rgba(99, 102, 241, 0.1) 0px, transparent 50%),
                radial-gradient(at 90% 80%, rgba(16, 185, 129, 0.06) 0px, transparent 50%);
            display: flex;
            flex-direction: column;
        }

        header {
            display: flex;
            justify-content: space-between;
            align-items: center;
            padding: 1rem 2rem;
            background: rgba(10, 15, 30, 0.6);
            backdrop-filter: var(--glass-blur);
            border-bottom: 1px solid var(--border-color);
            z-index: 1000;
        }

        .logo-section {
            display: flex;
            align-items: center;
            gap: 0.75rem;
        }

        .logo-icon {
            background: linear-gradient(135deg, var(--primary-color), #3b82f6);
            width: 38px;
            height: 38px;
            border-radius: 10px;
            display: flex;
            align-items: center;
            justify-content: center;
            font-size: 1.25rem;
            color: white;
            box-shadow: 0 0 15px var(--primary-glow);
        }

        .logo-title h1 {
            font-size: 1.25rem;
            font-weight: 800;
            letter-spacing: -0.5px;
            background: linear-gradient(to right, #ffffff, #a5b4fc);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
        }

        .logo-title p {
            font-size: 0.75rem;
            color: var(--text-secondary);
            font-family: var(--font-sub);
        }

        .database-badges {
            display: flex;
            gap: 0.75rem;
        }

        .badge {
            background: rgba(255, 255, 255, 0.04);
            border: 1px solid var(--border-color);
            padding: 0.4rem 0.8rem;
            border-radius: 8px;
            font-size: 0.75rem;
            display: flex;
            align-items: center;
            gap: 0.5rem;
            font-family: var(--font-sub);
            font-weight: 500;
        }

        .badge.postgres-active {
            border-color: rgba(16, 185, 129, 0.3);
            background: rgba(16, 185, 129, 0.05);
            color: #a7f3d0;
        }

        .badge.postgres-fallback {
            border-color: rgba(245, 158, 11, 0.3);
            background: rgba(245, 158, 11, 0.05);
            color: #fde68a;
        }

        .badge .dot {
            width: 6px;
            height: 6px;
            border-radius: 50%;
            background-color: var(--text-secondary);
        }

        .badge.postgres-active .dot {
            background-color: var(--success-color);
            box-shadow: 0 0 8px var(--success-color);
        }

        .badge.postgres-fallback .dot {
            background-color: var(--warning-color);
            box-shadow: 0 0 8px var(--warning-color);
        }

        /* Dashboard Layout */
        .dashboard-container {
            display: flex;
            flex: 1;
            height: calc(100vh - 71px);
            position: relative;
        }

        /* Sidebar Styling */
        .sidebar {
            width: 440px;
            background: var(--surface-color);
            backdrop-filter: var(--glass-blur);
            border-right: 1px solid var(--border-color);
            display: flex;
            flex-direction: column;
            padding: 1.5rem;
            gap: 1.5rem;
            z-index: 999;
            overflow-y: auto;
            flex-shrink: 0;
        }

        /* Custom Scrollbar for Sidebar */
        .sidebar::-webkit-scrollbar {
            width: 6px;
        }
        .sidebar::-webkit-scrollbar-track {
            background: transparent;
        }
        .sidebar::-webkit-scrollbar-thumb {
            background: rgba(255, 255, 255, 0.1);
            border-radius: 3px;
        }
        .sidebar::-webkit-scrollbar-thumb:hover {
            background: rgba(255, 255, 255, 0.2);
        }

        .control-panel {
            background: rgba(255, 255, 255, 0.02);
            border: 1px solid var(--border-color);
            border-radius: 12px;
            padding: 1.25rem;
            display: flex;
            flex-direction: column;
            gap: 1rem;
        }

        .form-group {
            display: flex;
            flex-direction: column;
            gap: 0.5rem;
            position: relative;
        }

        .form-group label {
            font-size: 0.75rem;
            font-weight: 600;
            color: var(--text-secondary);
            text-transform: uppercase;
            letter-spacing: 0.5px;
        }

        .search-select-wrapper {
            position: relative;
        }

        .input-control {
            width: 100%;
            background: rgba(10, 15, 26, 0.8);
            border: 1px solid var(--border-color);
            border-radius: 10px;
            padding: 0.75rem 1rem;
            color: var(--text-main);
            font-family: var(--font-main);
            font-size: 0.9rem;
            outline: none;
            transition: all 0.2s ease;
        }

        .input-control:focus {
            border-color: var(--primary-color);
            box-shadow: 0 0 10px var(--primary-glow);
        }

        /* Autocomplete dropdown styling */
        .autocomplete-list {
            position: absolute;
            top: 100%;
            left: 0;
            right: 0;
            background: #0f1624;
            border: 1px solid rgba(255, 255, 255, 0.12);
            border-radius: 10px;
            max-height: 220px;
            overflow-y: auto;
            z-index: 10000;
            margin-top: 5px;
            box-shadow: 0 10px 25px rgba(0,0,0,0.5);
            display: none;
        }

        .autocomplete-item {
            padding: 0.7rem 1rem;
            cursor: pointer;
            font-size: 0.85rem;
            transition: background 0.15s ease;
            display: flex;
            justify-content: space-between;
            align-items: center;
        }

        .autocomplete-item:hover {
            background: rgba(99, 102, 241, 0.15);
            color: white;
        }

        .autocomplete-item .badge-count {
            background: rgba(255, 255, 255, 0.06);
            font-size: 0.7rem;
            padding: 0.1rem 0.4rem;
            border-radius: 4px;
            color: var(--text-secondary);
        }

        .not-operator-tip {
            font-size: 0.7rem;
            color: var(--text-secondary);
            font-style: italic;
            margin-top: 0.25rem;
        }

        .filter-toggle-container {
            display: grid;
            grid-template-columns: repeat(3, 1fr);
            gap: 0.5rem;
            background: rgba(0, 0, 0, 0.2);
            padding: 0.25rem;
            border-radius: 8px;
            border: 1px solid var(--border-color);
        }

        .filter-btn {
            background: transparent;
            border: none;
            color: var(--text-secondary);
            padding: 0.5rem;
            font-family: var(--font-main);
            font-size: 0.75rem;
            font-weight: 600;
            border-radius: 6px;
            cursor: pointer;
            transition: all 0.2s ease;
            text-align: center;
        }

        .filter-btn.active {
            background: var(--primary-color);
            color: white;
            box-shadow: 0 2px 8px var(--primary-glow);
        }

        .filter-btn.active.inside {
            background: var(--success-color);
            box-shadow: 0 2px 8px var(--success-glow);
        }

        .filter-btn.active.outside {
            background: var(--danger-color);
            box-shadow: 0 2px 8px var(--danger-glow);
        }

        .btn-submit {
            background: linear-gradient(135deg, var(--primary-color), #4f46e5);
            color: white;
            border: none;
            padding: 0.8rem;
            border-radius: 10px;
            font-family: var(--font-main);
            font-weight: 700;
            font-size: 0.9rem;
            cursor: pointer;
            transition: all 0.2s ease;
            display: flex;
            align-items: center;
            justify-content: center;
            gap: 0.5rem;
            box-shadow: 0 4px 15px var(--primary-glow);
        }

        .btn-submit:hover {
            transform: translateY(-1px);
            box-shadow: 0 6px 20px rgba(99, 102, 241, 0.4);
        }

        .btn-submit:active {
            transform: translateY(0);
        }

        /* Stats Cards */
        .stats-grid {
            display: grid;
            grid-template-columns: repeat(2, 1fr);
            gap: 0.75rem;
        }

        .stat-card {
            background: rgba(255, 255, 255, 0.02);
            border: 1px solid var(--border-color);
            border-radius: 12px;
            padding: 1rem;
            display: flex;
            flex-direction: column;
            position: relative;
            overflow: hidden;
        }

        .stat-card.full-width {
            grid-column: span 2;
        }

        .stat-card::before {
            content: '';
            position: absolute;
            top: 0;
            left: 0;
            width: 4px;
            height: 100%;
            background-color: var(--primary-color);
        }

        .stat-card.inside::before { background-color: var(--success-color); }
        .stat-card.outside::before { background-color: var(--danger-color); }
        .stat-card.coverage::before { background: linear-gradient(to bottom, var(--primary-color), var(--success-color)); }

        .stat-label {
            font-size: 0.7rem;
            font-family: var(--font-sub);
            font-weight: 600;
            color: var(--text-secondary);
            text-transform: uppercase;
        }

        .stat-value {
            font-size: 1.5rem;
            font-weight: 800;
            margin-top: 0.25rem;
        }

        .stat-card.coverage .stat-value {
            background: linear-gradient(to right, #ffffff, #a7f3d0);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
        }

        /* Results List Section */
        .results-section {
            flex: 1;
            display: flex;
            flex-direction: column;
            gap: 0.75rem;
            min-height: 0; /* Important for flex child scrolling */
        }

        .results-header {
            display: flex;
            justify-content: space-between;
            align-items: center;
        }

        .results-title {
            font-size: 0.85rem;
            font-weight: 600;
            color: var(--text-secondary);
            text-transform: uppercase;
        }

        .btn-export {
            background: rgba(255, 255, 255, 0.05);
            border: 1px solid var(--border-color);
            color: var(--text-main);
            padding: 0.35rem 0.75rem;
            border-radius: 6px;
            font-size: 0.75rem;
            font-family: var(--font-main);
            font-weight: 600;
            cursor: pointer;
            display: flex;
            align-items: center;
            gap: 0.35rem;
            transition: background 0.2s ease;
        }

        .btn-export:hover {
            background: rgba(255, 255, 255, 0.1);
        }

        .customer-search-box {
            position: relative;
            margin-bottom: 0.5rem;
        }

        .customer-search-box input {
            width: 100%;
            background: rgba(255, 255, 255, 0.03);
            border: 1px solid var(--border-color);
            border-radius: 8px;
            padding: 0.5rem 0.75rem 0.5rem 2rem;
            color: var(--text-main);
            font-family: var(--font-main);
            font-size: 0.8rem;
            outline: none;
        }

        .customer-search-box i {
            position: absolute;
            left: 0.75rem;
            top: 50%;
            transform: translateY(-50%);
            color: var(--text-secondary);
            font-size: 0.8rem;
        }

        .customers-list {
            flex: 1;
            overflow-y: auto;
            display: flex;
            flex-direction: column;
            gap: 0.5rem;
            padding-right: 2px;
        }

        .customers-list::-webkit-scrollbar {
            width: 4px;
        }
        .customers-list::-webkit-scrollbar-thumb {
            background: rgba(255, 255, 255, 0.08);
            border-radius: 2px;
        }

        .customer-card {
            background: rgba(255, 255, 255, 0.01);
            border: 1px solid var(--border-color);
            border-radius: 8px;
            padding: 0.75rem;
            display: flex;
            flex-direction: column;
            gap: 0.35rem;
            cursor: pointer;
            transition: all 0.2s ease;
        }

        .customer-card:hover {
            background: rgba(255, 255, 255, 0.03);
            border-color: rgba(255, 255, 255, 0.15);
            transform: translateX(2px);
        }

        .customer-card-header {
            display: flex;
            justify-content: space-between;
            align-items: center;
        }

        .cust-serv-id {
            font-family: var(--font-sub);
            font-size: 0.8rem;
            font-weight: 700;
            color: #a5b4fc;
        }

        .status-pill {
            font-size: 0.65rem;
            font-weight: 700;
            text-transform: uppercase;
            padding: 0.15rem 0.5rem;
            border-radius: 4px;
            font-family: var(--font-sub);
        }

        .status-pill.inside {
            background: rgba(16, 185, 129, 0.1);
            color: #34d399;
            border: 1px solid rgba(16, 185, 129, 0.2);
        }

        .status-pill.outside {
            background: rgba(239, 68, 68, 0.1);
            color: #f87171;
            border: 1px solid rgba(239, 68, 68, 0.2);
        }

        .status-pill.unknown {
            background: rgba(245, 158, 11, 0.1);
            color: #fbbf24;
            border: 1px solid rgba(245, 158, 11, 0.2);
        }

        .customer-address {
            font-size: 0.75rem;
            color: var(--text-secondary);
            font-family: var(--font-sub);
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
        }

        .customer-meta {
            display: flex;
            justify-content: space-between;
            font-size: 0.65rem;
            color: rgba(255, 255, 255, 0.3);
        }

        .no-data-alert {
            display: flex;
            flex-direction: column;
            align-items: center;
            justify-content: center;
            gap: 0.75rem;
            padding: 3rem 1.5rem;
            text-align: center;
            color: var(--text-secondary);
            background: rgba(255,255,255,0.01);
            border: 1px dashed var(--border-color);
            border-radius: 12px;
        }

        .no-data-alert i {
            font-size: 2rem;
            color: rgba(99, 102, 241, 0.3);
        }

        /* Map Container Pane */
        .map-pane {
            flex: 1;
            position: relative;
            height: 100%;
        }

        #map {
            width: 100%;
            height: 100%;
            z-index: 1;
            background-color: #111827;
        }

        /* Floating Draw Controls & Overlay on Map */
        .map-editor-overlay {
            position: absolute;
            top: 10px;
            right: 10px;
            z-index: 999;
            background: rgba(15, 22, 36, 0.95);
            backdrop-filter: var(--glass-blur);
            border: 1px solid var(--border-color);
            border-radius: 12px;
            padding: 1rem;
            width: 280px;
            box-shadow: 0 10px 30px rgba(0, 0, 0, 0.5);
            display: flex;
            flex-direction: column;
            gap: 0.75rem;
        }

        .editor-header {
            display: flex;
            justify-content: space-between;
            align-items: center;
            border-bottom: 1px solid var(--border-color);
            padding-bottom: 0.5rem;
        }

        .editor-title {
            font-size: 0.75rem;
            font-weight: 700;
            color: var(--text-main);
            text-transform: uppercase;
            letter-spacing: 0.5px;
            display: flex;
            align-items: center;
            gap: 0.5rem;
        }

        .editor-title i {
            color: var(--primary-color);
        }

        .editor-btn {
            background: rgba(255, 255, 255, 0.05);
            border: 1px solid var(--border-color);
            color: white;
            padding: 0.4rem 0.6rem;
            border-radius: 6px;
            font-size: 0.75rem;
            font-family: var(--font-main);
            cursor: pointer;
            display: flex;
            align-items: center;
            justify-content: center;
            gap: 0.35rem;
            width: 100%;
            transition: all 0.2s ease;
        }

        .editor-btn:hover {
            background: rgba(99, 102, 241, 0.15);
            border-color: var(--primary-color);
        }

        .editor-btn.save {
            background: var(--success-color);
            border-color: var(--success-color);
        }

        .editor-btn.save:hover {
            background: #059669;
            box-shadow: 0 0 10px var(--success-glow);
        }

        .editor-btn.delete {
            background: var(--danger-color);
            border-color: var(--danger-color);
        }

        .editor-btn.delete:hover {
            background: #dc2626;
            box-shadow: 0 0 10px var(--danger-glow);
        }

        .editor-desc {
            font-size: 0.7rem;
            color: var(--text-secondary);
            line-height: 1.35;
        }

        /* Glassmorphic Map Popup Customization */
        .leaflet-popup-content-wrapper {
            background: rgba(15, 23, 42, 0.95) !important;
            backdrop-filter: blur(8px) !important;
            border: 1px solid rgba(255, 255, 255, 0.1) !important;
            color: white !important;
            border-radius: 12px !important;
            box-shadow: 0 10px 25px rgba(0, 0, 0, 0.5) !important;
            padding: 2px !important;
        }

        .leaflet-popup-tip {
            background: rgba(15, 23, 42, 0.95) !important;
            border: 1px solid rgba(255, 255, 255, 0.1) !important;
        }

        .popup-title {
            font-family: var(--font-main);
            font-weight: 700;
            color: #a5b4fc;
            font-size: 0.85rem;
            border-bottom: 1px solid rgba(255,255,255,0.08);
            padding-bottom: 0.25rem;
            margin-bottom: 0.4rem;
            display: flex;
            justify-content: space-between;
            align-items: center;
        }

        .popup-row {
            font-family: var(--font-sub);
            font-size: 0.72rem;
            margin-bottom: 0.25rem;
            color: var(--text-secondary);
            line-height: 1.3;
        }

        .popup-rowstrong {
            color: var(--text-main);
            font-weight: 500;
        }

        /* Custom Map Zoom Controls styling */
        .leaflet-bar {
            border: 1px solid var(--border-color) !important;
            box-shadow: 0 4px 10px rgba(0,0,0,0.3) !important;
        }
        .leaflet-bar a {
            background-color: rgba(15, 22, 36, 0.95) !important;
            color: var(--text-main) !important;
            border-bottom: 1px solid var(--border-color) !important;
            transition: all 0.2s ease;
        }
        .leaflet-bar a:hover {
            background-color: var(--primary-color) !important;
            color: white !important;
        }

        /* Spinner */
        .spinner {
            border: 2px solid rgba(255, 255, 255, 0.1);
            width: 18px;
            height: 18px;
            border-radius: 50%;
            border-left-color: white;
            animation: spin 1s linear infinite;
            display: inline-block;
        }

        @keyframes spin {
            0% { transform: rotate(0deg); }
            100% { transform: rotate(360deg); }
        }

        /* Custom Premium Modal Styles */
        .custom-modal-overlay {
            position: fixed;
            top: 0;
            left: 0;
            right: 0;
            bottom: 0;
            background: rgba(15, 23, 42, 0.75);
            backdrop-filter: blur(8px);
            -webkit-backdrop-filter: blur(8px);
            z-index: 20000;
            display: flex;
            align-items: center;
            justify-content: center;
            animation: fadeIn 0.2s ease-out;
        }

        .custom-modal-card {
            background: rgba(30, 41, 59, 0.9);
            border: 1px solid rgba(255, 255, 255, 0.1);
            border-radius: 12px;
            box-shadow: 0 25px 50px -12px rgba(0, 0, 0, 0.6);
            width: 90%;
            max-width: 420px;
            padding: 1.5rem;
            animation: slideUp 0.3s cubic-bezier(0.16, 1, 0.3, 1);
        }

        .custom-modal-header {
            display: flex;
            align-items: center;
            gap: 0.6rem;
            margin-bottom: 0.8rem;
            border-bottom: 1px solid rgba(255, 255, 255, 0.08);
            padding-bottom: 0.6rem;
        }

        @keyframes fadeIn {
            from { opacity: 0; }
            to { opacity: 1; }
        }

        @keyframes slideUp {
            from { transform: translateY(20px); opacity: 0; }
            to { transform: translateY(0); opacity: 1; }
        }

        .loading-overlay {
            position: absolute;
            top: 0;
            left: 0;
            right: 0;
            bottom: 0;
            background: rgba(11, 15, 25, 0.7);
            backdrop-filter: blur(4px);
            z-index: 10000;
            display: flex;
            flex-direction: column;
            align-items: center;
            justify-content: center;
            gap: 1rem;
            border-radius: 12px;
        }

        .loading-overlay p {
            font-size: 0.9rem;
            font-weight: 500;
            color: var(--text-main);
        }

        .pulse-spinner {
            width: 40px;
            height: 40px;
            background: var(--primary-color);
            border-radius: 50%;
            animation: pulse 1.2s infinite ease-in-out;
            box-shadow: 0 0 15px var(--primary-glow);
        }

        @keyframes pulse {
            0% { transform: scale(0); opacity: 1; }
            100% { transform: scale(1); opacity: 0; }
        }
    </style>
</head>
<body>

    <header>
        <div class="logo-section">
            <div class="logo-icon">
                <i class="fa-solid fa-draw-polygon"></i>
            </div>
            <div class="logo-title">
                <h1>Polygon Komplek Analyzer</h1>
                <p>Nusanet Coverage & Customer Services Checking System</p>
            </div>
        </div>
        <div class="database-badges">
            <div id="mysql-badge" class="badge postgres-active">
                <div class="dot"></div>
                <span>MySQL: db.mdn.nusa.net.id</span>
            </div>
            <div id="postgres-badge" class="badge">
                <div class="dot"></div>
                <span id="postgres-badge-text">PostgreSQL: Connecting...</span>
            </div>
        </div>
    </header>

    <div class="dashboard-container">
        <!-- Sidebar controls and details -->
        <aside class="sidebar">
            <div class="control-panel">
                <div class="form-group">
                    <label for="komplek-search">Nama Komplek</label>
                    <div class="search-select-wrapper">
                        <input type="text" id="komplek-search" class="input-control" placeholder="Cari Komplek..." autocomplete="off">
                        <div id="autocomplete-list" class="autocomplete-list">
                            <!-- Populated dynamically -->
                        </div>
                    </div>
                    <div class="not-operator-tip">Gunakan awalan '!' untuk negasi (misal: !Multatuli)</div>
                </div>

                <div class="form-group">
                    <label>Status Filter</label>
                    <div class="filter-toggle-container">
                        <button type="button" class="filter-btn active" data-filter="all">Semua</button>
                        <button type="button" class="filter-btn inside" data-filter="inside">Inside</button>
                        <button type="button" class="filter-btn outside" data-filter="outside">Outside</button>
                    </div>
                </div>

                <button id="btn-submit" class="btn-submit">
                    <i class="fa-solid fa-magnifying-glass"></i>
                    <span>Tampilkan Data</span>
                </button>
            </div>

            <!-- Stats Grid -->
            <div class="stats-grid">
                <div class="stat-card full-width coverage">
                    <span class="stat-label">Coverage Area</span>
                    <span id="stat-coverage-pct" class="stat-value">0.0%</span>
                </div>
                <div class="stat-card">
                    <span class="stat-label">Total Pelanggan</span>
                    <span id="stat-total" class="stat-value">0</span>
                </div>
                <div class="stat-card inside">
                    <span class="stat-label">Di Dalam Area</span>
                    <span id="stat-inside" class="stat-value">0</span>
                </div>
                <div class="stat-card outside">
                    <span class="stat-label">Di Luar Area</span>
                    <span id="stat-outside" class="stat-value">0</span>
                </div>
            </div>

            <!-- Results Section -->
            <div class="results-section">
                <div class="results-header">
                    <span class="results-title">Daftar Pelanggan</span>
                    <button id="btn-export" class="btn-export" disabled>
                        <i class="fa-solid fa-file-csv"></i>
                        <span>Export CSV</span>
                    </button>
                </div>

                <div class="customer-search-box">
                    <i class="fa-solid fa-search"></i>
                    <input type="text" id="customer-search" placeholder="Cari berdasarkan ID atau alamat..." disabled>
                </div>

                <div id="customers-list" class="customers-list">
                    <div class="no-data-alert">
                        <i class="fa-solid fa-map-location-dot"></i>
                        <p>Silakan cari dan pilih nama komplek untuk memproses analisis coverage.</p>
                    </div>
                </div>
            </div>
        </aside>

        <!-- Map Pane -->
        <main class="map-pane">
            <div id="map"></div>

            <!-- Floating Polygon Editor -->
            <div class="map-editor-overlay">
                <div class="editor-header">
                    <span class="editor-title">
                        <i class="fa-solid fa-pen-ruler"></i>
                        <span>Polygon Editor</span>
                    </span>
                </div>
                <div id="editor-active-section">
                    <p id="editor-target-komplek" style="font-size: 0.8rem; font-weight: 700; color: #a5b4fc; margin-bottom: 0.4rem;">Komplek: -</p>
                    <div style="display: flex; flex-direction: column; gap: 0.5rem; margin-top: 0.5rem;">
                        <button id="btn-draw-polygon" class="editor-btn">
                            <i class="fa-solid fa-draw-polygon"></i>
                            <span>Draw Boundary</span>
                        </button>
                        <button id="btn-save-polygon" class="editor-btn save" style="display: none;">
                            <i class="fa-solid fa-floppy-disk"></i>
                            <span>Save to Database</span>
                        </button>
                        <button id="btn-delete-polygon" class="editor-btn delete" style="display: none;">
                            <i class="fa-solid fa-trash-can"></i>
                            <span>Delete Boundary</span>
                        </button>
                        <button id="btn-sync-mymaps" class="editor-btn" style="background: rgba(99, 102, 241, 0.15); border-color: rgba(99, 102, 241, 0.3); margin-top: 0.25rem;">
                            <i class="fa-solid fa-cloud-arrow-down" style="color: #818cf8;"></i>
                            <span>Sync Google My Maps</span>
                        </button>
                    </div>
                </div>
                <div class="editor-desc">
                    Pilih komplek terlebih dahulu. Jika boundary belum ada di database, gunakan tombol <strong>Draw Boundary</strong> untuk mulai menggambar poligon coverage pada peta, lalu tekan <strong>Save</strong>. Anda juga dapat menyelaraskan seluruh batas area langsung dari Google Map.
                </div>
            </div>
            
            <div id="map-loading" class="loading-overlay" style="display: none;">
                <div class="pulse-spinner"></div>
                <p id="loading-text">Memproses spatial query...</p>
            </div>

            <!-- Custom Sync Prompt Modal -->
            <div id="sync-modal" class="custom-modal-overlay" style="display: none;">
                <div class="custom-modal-card">
                    <div class="custom-modal-header">
                        <i class="fa-solid fa-cloud-arrow-down" style="color: #818cf8; font-size: 1.25rem;"></i>
                        <h3 style="margin: 0; font-family: var(--font-main); color: var(--text-main);">Sync Google My Maps</h3>
                    </div>
                    <div class="custom-modal-body" style="margin-top: 0.5rem;">
                        <p style="font-size: 0.8rem; color: var(--text-muted); margin-bottom: 0.8rem; line-height: 1.4;">Masukkan Google Maps <strong>mid</strong> (Map ID) yang ingin Anda sinkronisasikan:</p>
                        <input type="text" id="sync-mid-input" class="search-input" value="{{ default_mid }}" style="width: 100%; box-sizing: border-box; padding: 0.6rem; margin-bottom: 0.5rem; background: rgba(15, 23, 42, 0.4); border: 1px solid rgba(255, 255, 255, 0.1); border-radius: 6px; color: var(--text-main); font-family: var(--font-main);" />
                        <p style="font-size: 0.7rem; color: #a5b4fc;">Tip: mid dapat diambil dari parameter <code>mid=...</code> di URL peta Anda.</p>
                    </div>
                    <div class="custom-modal-footer" style="display: flex; gap: 0.5rem; justify-content: flex-end; margin-top: 1.2rem;">
                        <button id="btn-sync-cancel" class="filter-btn" style="background: rgba(255,255,255,0.05); border-color: rgba(255,255,255,0.1); border-radius: 6px; padding: 0.4rem 1rem; color: var(--text-main); font-size: 0.8rem; cursor: pointer;">Batal</button>
                        <button id="btn-sync-confirm" class="filter-btn active" style="background: var(--primary-color); border-radius: 6px; padding: 0.4rem 1rem; color: white; font-size: 0.8rem; cursor: pointer; font-weight: bold; border: none; box-shadow: 0 4px 6px rgba(99, 102, 241, 0.25);">Sinkronisasi</button>
                    </div>
                </div>
            </div>
        </main>
    </div>

    <script>
        // Global variables
        let map;
        let customerMarkers = [];
        let coveragePolygonLayer = null;
        let drawnItems;
        let drawControl;
        let currentDrawPolygon = null;
        let activeComplexName = '';
        let activeComplexCleanName = '';
        let listKompleks = [];
        let allCustomersData = [];
        let filteredCustomers = [];
        
        // Initialize Map
        function initMap() {
            // Default center on Medan city coordinate (ISP is Nusanet in Medan)
            map = L.map('map', {
                zoomControl: false
            }).setView([3.5952, 98.6722], 13);
            
            // Add zoom control at bottom right
            L.control.zoom({
                position: 'bottomright'
            }).addTo(map);

            // Using premium dark styled tiles from CartoDB
            L.tileLayer('https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png', {
                attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors &copy; <a href="https://carto.com/attributions">CARTO</a>',
                subdomains: 'abcd',
                maxZoom: 20
            }).addTo(map);

            // Initialize FeatureGroup to store editable layers
            drawnItems = new L.FeatureGroup();
            map.addLayer(drawnItems);

            // Configure Leaflet Draw
            drawControl = new L.Control.Draw({
                draw: {
                    polygon: {
                        allowIntersection: false,
                        showArea: true,
                        shapeOptions: {
                            color: '#6366f1',
                            fillColor: '#6366f1',
                            fillOpacity: 0.15,
                            weight: 3
                        }
                    },
                    polyline: false,
                    rectangle: false,
                    circle: false,
                    marker: false,
                    circlemarker: false
                },
                edit: {
                    featureGroup: drawnItems,
                    remove: false
                }
            });

            // Handling Leaflet Draw creation
            map.on(L.Draw.Event.CREATED, function (event) {
                let layer = event.layer;
                drawnItems.clearLayers();
                drawnItems.addLayer(layer);
                currentDrawPolygon = layer.toGeoJSON();
                
                // Show save button
                document.getElementById('btn-save-polygon').style.display = 'flex';
            });
            
            // Handling Leaflet Draw editing
            map.on(L.Draw.Event.EDITED, function (event) {
                let layers = event.layers;
                layers.eachLayer(function (layer) {
                    currentDrawPolygon = layer.toGeoJSON();
                });
                document.getElementById('btn-save-polygon').style.display = 'flex';
            });
        }

        // Check backend database engines status
        async function checkDBStatus() {
            try {
                const res = await fetch('/api/status');
                const data = await res.json();
                const badge = document.getElementById('postgres-badge');
                const badgeText = document.getElementById('postgres-badge-text');
                
                if (data.connected) {
                    if (data.postgis_active) {
                        badge.className = 'badge postgres-active';
                        badgeText.textContent = `PostgreSQL: Active (PostGIS)`;
                    } else {
                        badge.className = 'badge postgres-fallback';
                        badgeText.textContent = `PostgreSQL: Active (Python Geo Fallback)`;
                    }
                } else {
                    badge.className = 'badge';
                    badge.style.borderColor = 'rgba(239, 68, 68, 0.3)';
                    badge.style.background = 'rgba(239, 68, 68, 0.05)';
                    badge.querySelector('.dot').style.backgroundColor = '#ef4444';
                    badge.querySelector('.dot').style.boxShadow = '0 0 8px rgba(239, 68, 68, 0.8)';
                    badgeText.textContent = 'PostgreSQL: Offline (File DB)';
                    badgeText.style.color = '#f87171';
                }
            } catch (err) {
                console.error("Error fetching db status:", err);
            }
        }

        // Fetch all complexes list for autocomplete dropdown
        async function fetchKompleks() {
            try {
                const res = await fetch('/api/kompleks');
                listKompleks = await res.json();
                
                // Setup key events for search autocomplete
                const searchInput = document.getElementById('komplek-search');
                const list = document.getElementById('autocomplete-list');
                
                searchInput.addEventListener('input', function() {
                    const val = this.value.trim();
                    list.innerHTML = '';
                    
                    if (!val) {
                        list.style.display = 'none';
                        return;
                    }
                    
                    // Filter complexes (matches containing value, case-insensitive)
                    // If started with '!', clean it for matching
                    const isNegation = val.startsWith('!');
                    const cleanVal = isNegation ? val.substring(1).toLowerCase() : val.toLowerCase();
                    
                    const matches = listKompleks.filter(name => 
                        name.toLowerCase().includes(cleanVal)
                    ).slice(0, 50); // limit 50 items
                    
                    if (matches.length === 0) {
                        list.style.display = 'none';
                        return;
                    }
                    
                    matches.forEach(name => {
                        const displayName = isNegation ? `!${name}` : name;
                        const item = document.createElement('div');
                        item.className = 'autocomplete-item';
                        item.innerHTML = `
                            <span>${displayName}</span>
                        `;
                        item.addEventListener('click', function() {
                            searchInput.value = displayName;
                            list.style.display = 'none';
                            selectComplex(displayName);
                        });
                        list.appendChild(item);
                    });
                    
                    list.style.display = 'block';
                });

                // Hide autocomplete on click outside
                document.addEventListener('click', function(e) {
                    if (e.target !== searchInput && e.target !== list) {
                        list.style.display = 'none';
                    }
                });
            } catch (err) {
                console.error("Error fetching kompleks list:", err);
            }
        }

        // Active complex select
        function selectComplex(name) {
            activeComplexName = name;
            activeComplexCleanName = name.startsWith('!') ? name.substring(1) : name;
            document.getElementById('editor-target-komplek').textContent = `Komplek: ${activeComplexCleanName}`;
            
            // Set up button drawing states
            document.getElementById('btn-save-polygon').style.display = 'none';
            document.getElementById('btn-delete-polygon').style.display = 'none';
            document.getElementById('btn-draw-polygon').style.display = 'flex';
            
            // Let's load the coverage boundary for this complex to see if it already exists
            loadCoverageBoundary(activeComplexCleanName);
        }

        // Load specific complex boundary and plot it
        async function loadCoverageBoundary(cleanName) {
            try {
                const res = await fetch(`/api/coverage-areas/${encodeURIComponent(cleanName)}`);
                const geom = await res.json();
                
                // Clear existing drawing/editing layers
                drawnItems.clearLayers();
                if (coveragePolygonLayer) {
                    map.removeLayer(coveragePolygonLayer);
                    coveragePolygonLayer = null;
                }
                currentDrawPolygon = null;

                if (geom && geom.type === 'Polygon') {
                    // It exists! Add it to both drawnItems (so it's editable) and set up the interface
                    coveragePolygonLayer = L.geoJSON(geom, {
                        style: {
                            color: '#10b981',
                            fillColor: '#10b981',
                            fillOpacity: 0.12,
                            weight: 3
                        }
                    });
                    
                    // Add it as editable layer inside drawnItems
                    L.geoJSON(geom, {
                        onEachFeature: function (feature, layer) {
                            drawnItems.addLayer(layer);
                        }
                    });
                    
                    currentDrawPolygon = geom;
                    
                    // Update buttons: we can edit or delete this existing polygon
                    document.getElementById('btn-draw-polygon').style.display = 'none';
                    document.getElementById('btn-delete-polygon').style.display = 'flex';
                    document.getElementById('btn-save-polygon').style.display = 'none'; // save is only for edits or new draws
                    
                    // Fit map bounds to the polygon
                    const tempGeo = L.geoJSON(geom);
                    map.fitBounds(tempGeo.getBounds(), { padding: [30, 30] });
                } else {
                    // Doesn't exist yet
                    document.getElementById('btn-draw-polygon').style.display = 'flex';
                    document.getElementById('btn-delete-polygon').style.display = 'none';
                    document.getElementById('btn-save-polygon').style.display = 'none';
                }
            } catch (err) {
                console.error("Error loading coverage boundary:", err);
            }
        }

        // Run analysis query and fetch customers
        async function analyzeCoverage() {
            const inputVal = document.getElementById('komplek-search').value.trim();
            if (!inputVal) {
                alert("Silakan masukkan atau pilih Nama Komplek terlebih dahulu!");
                return;
            }

            activeComplexName = inputVal;
            activeComplexCleanName = inputVal.startsWith('!') ? inputVal.substring(1) : inputVal;
            document.getElementById('editor-target-komplek').textContent = `Komplek: ${activeComplexCleanName}`;

            const activeFilterBtn = document.querySelector('.filter-btn.active');
            const statusFilter = activeFilterBtn ? activeFilterBtn.getAttribute('data-filter') : 'all';
            
            // Show loading spinner
            document.getElementById('map-loading').style.display = 'flex';
            document.getElementById('loading-text').textContent = `Mengambil data dari MySQL & PostgreSQL...`;

            try {
                // Fetch analysis API
                const res = await fetch(`/api/check-coverage?komplek=${encodeURIComponent(activeComplexName)}&status=${statusFilter}`);
                const data = await res.json();
                
                if (data.error) {
                    alert("Analisis gagal: " + data.error);
                    document.getElementById('map-loading').style.display = 'none';
                    return;
                }

                allCustomersData = data.customers || [];
                filteredCustomers = [...allCustomersData];
                
                // Update statistical display UI
                document.getElementById('stat-total').textContent = data.total_customers;
                document.getElementById('stat-inside').textContent = data.inside_count;
                document.getElementById('stat-outside').textContent = data.outside_count;
                
                if (data.has_polygon) {
                    document.getElementById('stat-coverage-pct').textContent = `${data.coverage_percentage}%`;
                } else {
                    document.getElementById('stat-coverage-pct').textContent = `N/A (No Boundary)`;
                }

                // Plot polygon (if exists)
                drawnItems.clearLayers();
                if (coveragePolygonLayer) {
                    map.removeLayer(coveragePolygonLayer);
                    coveragePolygonLayer = null;
                }
                currentDrawPolygon = null;

                if (data.polygon_geometry) {
                    coveragePolygonLayer = L.geoJSON(data.polygon_geometry, {
                        style: {
                            color: '#10b981',
                            fillColor: '#10b981',
                            fillOpacity: 0.12,
                            weight: 3
                        }
                    }).addTo(map);

                    // Add it as editable in drawnItems
                    L.geoJSON(data.polygon_geometry, {
                        onEachFeature: function(feature, layer) {
                            drawnItems.addLayer(layer);
                        }
                    });
                    currentDrawPolygon = data.polygon_geometry;
                    
                    document.getElementById('btn-draw-polygon').style.display = 'none';
                    document.getElementById('btn-delete-polygon').style.display = 'flex';
                    document.getElementById('btn-save-polygon').style.display = 'none';
                } else {
                    document.getElementById('btn-draw-polygon').style.display = 'flex';
                    document.getElementById('btn-delete-polygon').style.display = 'none';
                    document.getElementById('btn-save-polygon').style.display = 'none';
                }

                // Plot customer markers on Leaflet
                plotCustomerMarkers();
                
                // Build customers list in sidebar
                renderCustomersList();

                // Enable/disable export button
                document.getElementById('btn-export').disabled = allCustomersData.length === 0;
                document.getElementById('customer-search').disabled = allCustomersData.length === 0;
                document.getElementById('customer-search').value = '';

                // Fit map to bounds of markers or polygon
                if (customerMarkers.length > 0) {
                    const group = new L.featureGroup(customerMarkers);
                    map.fitBounds(group.getBounds(), { padding: [40, 40] });
                } else if (coveragePolygonLayer) {
                    map.fitBounds(coveragePolygonLayer.getBounds(), { padding: [40, 40] });
                }

            } catch (err) {
                console.error("Error analyzing coverage:", err);
                alert("Terjadi kesalahan sistem saat menganalisis data.");
            } finally {
                document.getElementById('map-loading').style.display = 'none';
            }
        }

        // Plot markers on map
        function plotCustomerMarkers() {
            // Clear existing markers
            customerMarkers.forEach(m => map.removeLayer(m));
            customerMarkers = [];

            filteredCustomers.forEach(cust => {
                const lat = parseFloat(cust.latitude);
                const lon = parseFloat(cust.longitude);
                if (isNaN(lat) || isNaN(lon)) return;

                // Color code pin markers
                let markerColor = '#9ca3af'; // unknown
                if (cust.status === 'inside') markerColor = '#10b981'; // green
                if (cust.status === 'outside') markerColor = '#ef4444'; // red

                // Create custom circular div icon
                const customIcon = L.divIcon({
                    html: `<div style="background-color: ${markerColor}; width: 14px; height: 14px; border: 2px solid white; border-radius: 50%; box-shadow: 0 0 10px rgba(0,0,0,0.5);"></div>`,
                    className: 'custom-customer-marker',
                    iconSize: [14, 14],
                    iconAnchor: [7, 7]
                });

                // Create Marker
                const marker = L.marker([lat, lon], { icon: customIcon });

                // Construct glassmorphic popup
                const popupContent = `
                    <div style="min-width: 220px; font-family: var(--font-main);">
                        <div class="popup-title">
                            <span style="cursor: pointer; display: inline-flex; align-items: center; gap: 0.3rem;" onclick="copyToClipboard('${cust.CustServId}', this)" title="Klik untuk salin Cust ID">
                                <span>Cust ID: ${cust.CustServId}</span>
                                <i class="fa-regular fa-copy" style="font-size: 0.75rem; color: #818cf8; transition: color 0.2s;"></i>
                            </span>
                            <span class="status-pill ${cust.status}">${cust.status}</span>
                        </div>
                        <div class="popup-row"><strong>Komplek:</strong> ${cust.komplek || 'N/A'}</div>
                        <div class="popup-row"><strong>Alamat:</strong> ${cust.installation_address || '-'}</div>
                        <div class="popup-row"><strong>Koordinat:</strong> ${lat.toFixed(6)}, ${lon.toFixed(6)}</div>
                        <div style="margin-top: 0.5rem; display: flex; gap: 0.5rem;">
                            <a href="https://maps.google.com/?q=${lat},${lon}" target="_blank" style="background: var(--primary-color); color: white; text-decoration: none; padding: 0.25rem 0.5rem; border-radius: 4px; font-size: 0.65rem; font-weight: bold; display: flex; align-items: center; gap: 0.25rem; flex: 1; justify-content: center;">
                                <i class="fa-solid fa-up-right-from-square"></i> Google Maps
                            </a>
                        </div>
                    </div>
                `;
                marker.bindPopup(popupContent);
                marker.addTo(map);
                customerMarkers.push(marker);
            });
        }

        // Render customer list cards inside Sidebar
        function renderCustomersList() {
            const listDiv = document.getElementById('customers-list');
            listDiv.innerHTML = '';

            if (filteredCustomers.length === 0) {
                listDiv.innerHTML = `
                    <div class="no-data-alert">
                        <i class="fa-solid fa-circle-exclamation"></i>
                        <p>Tidak ada data pelanggan yang sesuai dengan filter.</p>
                    </div>
                `;
                return;
            }

            filteredCustomers.forEach((cust, index) => {
                const card = document.createElement('div');
                card.className = 'customer-card';
                
                card.innerHTML = `
                    <div class="customer-card-header">
                        <span class="cust-serv-id" style="cursor: pointer; display: inline-flex; align-items: center; gap: 0.25rem;" onclick="event.stopPropagation(); copyToClipboard('${cust.CustServId}', this)" title="Klik untuk salin Cust ID">
                            <span>ID: ${cust.CustServId}</span>
                            <i class="fa-regular fa-copy" style="font-size: 0.65rem; color: #818cf8; transition: color 0.2s;"></i>
                        </span>
                        <span class="status-pill ${cust.status}">${cust.status}</span>
                    </div>
                    <div class="customer-address" title="${cust.installation_address || '-'}">
                        ${cust.installation_address || '-'}
                    </div>
                    <div class="customer-meta">
                        <span>${cust.komplek || 'No Complex'}</span>
                        <span>${cust.latitude.toFixed(5)}, ${cust.longitude.toFixed(5)}</span>
                    </div>
                `;

                // Add click listener: center map on this marker and open popup
                card.addEventListener('click', () => {
                    const lat = parseFloat(cust.latitude);
                    const lon = parseFloat(cust.longitude);
                    if (isNaN(lat) || isNaN(lon)) return;

                    map.setView([lat, lon], 17);
                    
                    // Find corresponding marker and trigger click
                    if (customerMarkers[index]) {
                        customerMarkers[index].openPopup();
                    }
                });

                listDiv.appendChild(card);
            });
        }

        // Filter customer list and markers based on sidebar search field
        function filterCustomersLocal() {
            const query = document.getElementById('customer-search').value.toLowerCase().trim();
            
            if (!query) {
                filteredCustomers = [...allCustomersData];
            } else {
                filteredCustomers = allCustomersData.filter(cust => 
                    cust.CustServId.toString().includes(query) || 
                    (cust.installation_address && cust.installation_address.toLowerCase().includes(query)) ||
                    (cust.komplek && cust.komplek.toLowerCase().includes(query))
                );
            }

            // Replot markers and list
            plotCustomerMarkers();
            renderCustomersList();
        }

        // Draw Polygon action
        function startDrawing() {
            if (!activeComplexCleanName) {
                alert("Silakan tentukan atau pilih Nama Komplek terlebih dahulu!");
                return;
            }
            
            drawnItems.clearLayers();
            currentDrawPolygon = null;
            
            // Activate Leaflet Draw polygon tool
            new L.Draw.Polygon(map, drawControl.options.draw.polygon).enable();
        }

        // Save Polygon to PostgreSQL / fallback
        async function saveDrawing() {
            if (!activeComplexCleanName || !currentDrawPolygon) {
                alert("Gagal menyimpan: Tidak ada poligon yang digambar!");
                return;
            }

            document.getElementById('map-loading').style.display = 'flex';
            document.getElementById('loading-text').textContent = 'Menyimpan boundary poligon...';

            try {
                const res = await fetch('/api/coverage-areas/save', {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json'
                    },
                    body: JSON.stringify({
                        name: activeComplexCleanName,
                        geometry: currentDrawPolygon
                    })
                });
                
                const data = await res.json();
                
                if (data.success) {
                    alert(data.message + ` (${data.engine})`);
                    
                    // Reload map/query data to check coverage automatically
                    await analyzeCoverage();
                } else {
                    alert("Gagal menyimpan: " + data.error);
                }
            } catch (err) {
                console.error("Error saving drawing:", err);
                alert("Terjadi kesalahan sistem saat menyimpan boundary.");
            } finally {
                document.getElementById('map-loading').style.display = 'none';
            }
        }

        // Delete Polygon from DB
        async function deleteBoundary() {
            if (!activeComplexCleanName) return;
            
            if (!confirm(`Apakah Anda yakin ingin menghapus boundary polygon untuk komplek '${activeComplexCleanName}'?`)) {
                return;
            }

            document.getElementById('map-loading').style.display = 'flex';
            document.getElementById('loading-text').textContent = 'Menghapus boundary...';

            try {
                const res = await fetch('/api/coverage-areas/delete', {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json'
                    },
                    body: JSON.stringify({
                        name: activeComplexCleanName
                    })
                });
                
                const data = await res.json();
                
                if (data.success) {
                    alert(data.message);
                    drawnItems.clearLayers();
                    if (coveragePolygonLayer) {
                        map.removeLayer(coveragePolygonLayer);
                        coveragePolygonLayer = null;
                    }
                    currentDrawPolygon = null;
                    
                    document.getElementById('btn-draw-polygon').style.display = 'flex';
                    document.getElementById('btn-delete-polygon').style.display = 'none';
                    document.getElementById('btn-save-polygon').style.display = 'none';

                    // Re-run coverage analysis to show 'unknown' status
                    await analyzeCoverage();
                } else {
                    alert("Gagal menghapus: " + data.error);
                }
            } catch (err) {
                console.error("Error deleting boundary:", err);
                alert("Terjadi kesalahan sistem saat menghapus boundary.");
            } finally {
                document.getElementById('map-loading').style.display = 'none';
            }
        }

        // Export data to CSV
        function exportToCSV() {
            if (allCustomersData.length === 0) return;
            
            let csvContent = "data:text/csv;charset=utf-8,";
            
            // Header
            csvContent += "CustServId,Komplek,Latitude,Longitude,Installation Address,Status\r\n";
            
            // Rows
            allCustomersData.forEach(cust => {
                const addressEscaped = (cust.installation_address || '').replace(/"/g, '""');
                const row = [
                    cust.CustServId,
                    `"${cust.komplek || ''}"`,
                    cust.latitude,
                    cust.longitude,
                    `"${addressEscaped}"`,
                    cust.status
                ].join(",");
                csvContent += row + "\r\n";
            });
            
            const encodedUri = encodeURI(csvContent);
            const link = document.createElement("a");
            link.setAttribute("href", encodedUri);
            
            const filename = `coverage_${activeComplexCleanName.toLowerCase().replace(/\s+/g, '_')}_${new Date().toISOString().slice(0,10)}.csv`;
            link.setAttribute("download", filename);
            document.body.appendChild(link);
            link.click();
            document.body.removeChild(link);
        }

        // Global Clipboard Copier with visual feedback
        function copyToClipboard(text, element) {
            navigator.clipboard.writeText(text).then(() => {
                const icon = element.querySelector('i');
                if (icon) {
                    icon.className = 'fa-solid fa-circle-check';
                    icon.style.color = '#10b981'; // Green checkmark
                    setTimeout(() => {
                        icon.className = 'fa-regular fa-copy';
                        icon.style.color = '#818cf8';
                    }, 1500);
                }
            }).catch(err => {
                console.error('Failed to copy text: ', err);
            });
        }

        // Sync boundaries with Google My Maps dynamically
        // Show/hide sync modal
        function toggleSyncModal(show) {
            const modal = document.getElementById('sync-modal');
            modal.style.display = show ? 'flex' : 'none';
            if (show) {
                document.getElementById('sync-mid-input').focus();
            }
        }

        // Trigger dynamic synchronization with Google My Maps
        async function runGoogleMyMapsSync() {
            const midInput = document.getElementById('sync-mid-input');
            const mid = midInput.value.trim() || "{{ default_mid }}";
            
            toggleSyncModal(false);
            
            document.getElementById('map-loading').style.display = 'flex';
            document.getElementById('loading-text').textContent = "Mensinkronkan batas area dari Google My Maps...";
            
            try {
                const res = await fetch('/api/mymaps/sync', {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json'
                    },
                    body: JSON.stringify({ mid: mid })
                });
                
                const data = await res.json();
                if (data.success) {
                    alert(data.message);
                    
                    // Reload complexes lists
                    await fetchKompleks();
                    
                    if (activeComplexCleanName) {
                        loadCoverageBoundary(activeComplexCleanName);
                    }
                } else {
                    alert("Sinkronisasi gagal: " + (data.error || "Unknown error"));
                }
            } catch (err) {
                console.error("Error syncing with My Maps:", err);
                alert("Terjadi kesalahan sistem saat sinkronisasi Google Maps.");
            } finally {
                document.getElementById('map-loading').style.display = 'none';
            }
        }

        // UI Event Listeners Initialization
        function initEvents() {
            // Setup database connection monitoring
            checkDBStatus();
            setInterval(checkDBStatus, 15000); // Poll status every 15s

            // Fetch list of complexes
            fetchKompleks();

            // Toggle filter status buttons
            document.querySelectorAll('.filter-btn').forEach(btn => {
                btn.addEventListener('click', function() {
                    document.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
                    this.classList.add('active');
                    
                    // If complex search is active, trigger query again automatically
                    if (document.getElementById('komplek-search').value.trim()) {
                        analyzeCoverage();
                    }
                });
            });

            // Action submit
            document.getElementById('btn-submit').addEventListener('click', analyzeCoverage);
            
            // Enter key on complex search field
            document.getElementById('komplek-search').addEventListener('keypress', function(e) {
                if (e.key === 'Enter') {
                    document.getElementById('autocomplete-list').style.display = 'none';
                    analyzeCoverage();
                }
            });

            // Autocomplete click actions for complex selection
            document.getElementById('komplek-search').addEventListener('change', function() {
                const val = this.value.trim();
                if (val) {
                    selectComplex(val);
                }
            });

            // Drawing button clicks
            document.getElementById('btn-draw-polygon').addEventListener('click', startDrawing);
            document.getElementById('btn-save-polygon').addEventListener('click', saveDrawing);
            document.getElementById('btn-delete-polygon').addEventListener('click', deleteBoundary);
            
            // Google Maps sync button click events
            document.getElementById('btn-sync-mymaps').addEventListener('click', () => toggleSyncModal(true));
            document.getElementById('btn-sync-cancel').addEventListener('click', () => toggleSyncModal(false));
            document.getElementById('btn-sync-confirm').addEventListener('click', runGoogleMyMapsSync);

            // Customer search locally
            document.getElementById('customer-search').addEventListener('input', filterCustomersLocal);

            // CSV Export
            document.getElementById('btn-export').addEventListener('click', exportToCSV);
        }

        // Page loaded entry
        window.addEventListener('DOMContentLoaded', () => {
            initMap();
            initEvents();
        });
    </script>
</body>
</html>
"""

if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5050)
