import os
import mysql.connector
import psycopg2
from psycopg2 import sql
import pandas as pd
import argparse
from dotenv import load_dotenv

# Load sensitive environment variables from .env file
dotenv_path = os.path.join(os.path.dirname(__file__), '.env')
if not os.path.exists(dotenv_path):
    dotenv_path = '/Users/tomi/wardix/polygon-komplek/.env'
load_dotenv(dotenv_path)

# Koneksi ke MariaDB/MySQL
mysql_connection = mysql.connector.connect(
    host=os.getenv('MYSQL_HOST', 'db.mdn.nusa.net.id'),
    user=os.getenv('MYSQL_USER', 'ro_cdr'),
    password=os.getenv('MYSQL_PASSWORD', 'dXF2tm5dcbGUfkNKme9tWcYsELXP5Od2EGYEvt57'),
    database=os.getenv('MYSQL_DB', 'Nusanet'),
    port=int(os.getenv('MYSQL_PORT', 3306))
)

# Koneksi ke PostgreSQL
postgres_connection = psycopg2.connect(
    host=os.getenv('PG_HOST', 'localhost'),
    user=os.getenv('PG_USER', 'bagundal'),
    password=os.getenv('PG_PASSWORD', 'BagundalAjo'),
    dbname=os.getenv('PG_DB', 'coverage_system'),
    port=int(os.getenv('PG_PORT', 5432))
)

# Fungsi untuk menjalankan query di MariaDB/MySQL dan mendapatkan hasil
def fetch_data_from_mysql(komplek_name):
    if komplek_name.startswith('!'):
        # Jika komplek_name dimulai dengan '!', hilangkan '!' dan filter berdasarkan 'NOT LIKE'
        komplek_name = komplek_name[1:]
        query = f"""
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
            AND (k.name != '{komplek_name}' OR k.name IS NULL)
        """
    else:
        # Kondisi untuk komplek_name biasa (misalnya '17 Indah')
        query = f"""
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
            AND k.name = '{komplek_name}';
        """

    cursor = mysql_connection.cursor()
    cursor.execute(query)
    data = cursor.fetchall()
    cursor.close()
    return data

# Python Ray-Casting algorithm for fallback geometry checking (supports holes)
def is_point_in_polygon(lat, lon, polygon_coordinates):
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

    # Exterior ring (first ring)
    exterior = polygon_coordinates[0]
    if not ray_cast(lon, lat, exterior):
        return False
        
    # Interior rings (holes)
    for hole in polygon_coordinates[1:]:
        if ray_cast(lon, lat, hole):
            return False
            
    return True

# Fungsi untuk memeriksa apakah titik ada di luar atau dalam area menggunakan PostgreSQL (PostGIS)
def check_if_status_postgis(latitude, longitude, komplek_name, status_filter):
    # Cek ketersediaan PostGIS dan tipe kolom area
    cursor = postgres_connection.cursor()
    has_postgis = False
    is_geom_col = False
    try:
        cursor.execute("SELECT postgis_version();")
        if cursor.fetchone():
            has_postgis = True
            cursor.execute("SELECT data_type FROM information_schema.columns WHERE table_name = 'coverage_areas' AND column_name = 'area';")
            col_type = cursor.fetchone()
            if col_type and col_type[0].lower().startswith('geomet'):
                is_geom_col = True
    except:
        postgres_connection.rollback()
    
    if has_postgis and is_geom_col:
        # Gunakan query PostGIS asli
        query = sql.SQL("""
            SELECT 
                CASE 
                    WHEN ST_Contains(area, ST_SetSRID(ST_MakePoint(%s, %s), 4326)) THEN 'inside'
                    ELSE 'outside'
                END AS status
            FROM coverage_areas
            WHERE name = %s
              AND ST_Contains(area, ST_SetSRID(ST_MakePoint(%s, %s), 4326)) = %s;  -- Filter berdasarkan status boolean
        """)
        status_boolean = True if status_filter == 'inside' else False
        cursor.execute(query, (longitude, latitude, komplek_name, longitude, latitude, status_boolean))
        result = cursor.fetchone()
        cursor.close()
        if result is None:
            return 'unknown'
        return result[0]
    else:
        # Fallback menggunakan Python Ray-Casting
        try:
            cursor.execute("SELECT area FROM coverage_areas WHERE name = %s;", (komplek_name,))
            row = cursor.fetchone()
            cursor.close()
            if not row:
                return 'unknown'
            
            import json
            geom = json.loads(row[0])
            if geom.get('type') == 'Polygon':
                poly_coords = geom.get('coordinates', [])
                try:
                    lat_f = float(latitude)
                    lon_f = float(longitude)
                    is_inside = is_point_in_polygon(lat_f, lon_f, poly_coords)
                except Exception as ex:
                    return 'unknown'
                
                status_str = 'inside' if is_inside else 'outside'
                if status_str == status_filter:
                    return status_str
                else:
                    return 'outside' if status_str == 'inside' else 'inside'  # ensure exact matching behavior
        except Exception as e:
            postgres_connection.rollback()
            cursor.close()
            print(f"Warning: Fallback geometry check failed: {e}")
        return 'unknown'

# Main function untuk menjalankan script
def main(komplek_arg, status_filter):
    # Ambil data dari MySQL (mengirimkan argumen asli termasuk '!' jika ada)
    customer_data = fetch_data_from_mysql(komplek_arg)

    # Nama komplek tanpa '!' untuk pencarian area di PostGIS
    clean_komplek_name = komplek_arg[1:] if komplek_arg.startswith('!') else komplek_arg

    # Menyimpan hasil
    results = []

    # Periksa apakah titik berada di dalam atau di luar area di PostGIS
    for cust_serv_id, name, latitude, longitude, installation_address in customer_data:
        # Gunakan clean_komplek_name untuk mencari polygon di PostGIS
        status = check_if_status_postgis(latitude, longitude, clean_komplek_name, status_filter)
        if status == status_filter:  # Hanya ambil yang status sesuai dengan filter ('inside' atau 'outside')
            results.append({
                'CustServId': cust_serv_id,
                'komplek': name,
                'latitude': latitude,
                'longitude': longitude,
                'installation_address': installation_address,  # Menambahkan alamat instalasi
                'status': status  # Status berada setelah alamat instalasi
            })

    # Set option untuk menampilkan semua baris di Pandas
    pd.set_option('display.max_rows', None)  # Menampilkan semua baris hasil
    pd.set_option('display.max_columns', None)
    pd.set_option('display.width', None)
    pd.set_option('display.max_colwidth', None)  # Mengatur agar kolom dengan teks panjang (seperti installation_address) tidak terpotong

    # Convert ke DataFrame untuk lebih mudah membaca hasil
    df = pd.DataFrame(results)
    print(df)

# Menangani argumen input dari baris perintah
if __name__ == "__main__":
    # Menyiapkan parser untuk menerima argumen dari command line
    parser = argparse.ArgumentParser(description="Filter data berdasarkan komplek, status (inside/outside), dan alamat instalasi.")
    parser.add_argument('komplek', type=str, help='Nama komplek yang ingin diproses (misalnya "17 Indah" atau "!Multatuli")')
    parser.add_argument('status', type=str, choices=['inside', 'outside'], help='Status yang ingin diproses (inside atau outside)')
    args = parser.parse_args()

    main(args.komplek, args.status)

    # Menutup koneksi setelah selesai
    mysql_connection.close()
    postgres_connection.close()
