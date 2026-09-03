import requests
import psycopg2
from scipy.spatial import KDTree
from dotenv import load_dotenv
import os

load_dotenv()

DB_CONFIG = {
    "dbname": os.getenv("DB_NAME"),
    "user": os.getenv("DB_USER"),
    "password": os.getenv("DB_PASS"),
    "host": os.getenv("DB_HOST"),
    "port": os.getenv("DB_PORT")
}

def extract_color(tags):
    symbol = tags.get('osmc:symbol', '').lower()
    if 'red' in symbol: return 'Czerwony'
    if 'blue' in symbol: return 'Niebieski'
    if 'green' in symbol: return 'Zielony'
    if 'yellow' in symbol: return 'Żółty'
    if 'black' in symbol: return 'Czarny'
    return tags.get('colour', 'Brak / Łącznik').capitalize()

def main():
    print("Inicjalizacja pobierania szlaków turystycznych (OSM -> DWH)...")
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    
    cur.execute("SELECT location_id, latitude, longitude, elevation_m FROM dwh.dim_location WHERE latitude IS NOT NULL AND longitude IS NOT NULL;")
    db_locations = cur.fetchall()
    
    if not db_locations:
        print("Brak lokalizacji w dwh.dim_location. Przerywam.")
        return

    points = [(lat, lon) for _, lat, lon, _ in db_locations]
    kdtree = KDTree(points)
    
    query = """
    [out:json][timeout:300];
    relation["route"="hiking"](49.0, 19.5, 49.4, 20.3);
    out geom;
    """
    print("Pobieranie wektorów z Overpass API...")
    response = requests.post("https://overpass-api.de/api/interpreter", data={'data': query}, headers={'User-Agent': 'TatraDWH/3.0'})
    response.raise_for_status()
    relations = response.json().get('elements', [])
    
    inserted_trails = 0
    inserted_segments = 0

    for rel in relations:
        tags = rel.get('tags', {})
        trail_name = tags.get('name', 'Szlak nienazwany')
        color = extract_color(tags)
        difficulty = tags.get('sac_scale', 'hiking')
        
        cur.execute("""
            INSERT INTO dwh.dim_trail (trail_name, color, difficulty_level)
            VALUES (%s, %s, %s)
            RETURNING trail_id;
        """, (trail_name, color, difficulty))
        trail_id = cur.fetchone()[0]
        inserted_trails += 1

        for member in rel.get('members', []):
            if member['type'] != 'way':
                continue
                
            geom = member.get('geometry', [])
            if not geom:
                continue

            segment_start_idx = 0
            start_node_info = None

            for i, point in enumerate(geom):
                dist, idx = kdtree.query((point['lat'], point['lon']))
                if dist < 0.0005: 
                    start_node_info = db_locations[idx]
                    segment_start_idx = i
                    break
            
            if not start_node_info:
                continue 
                
            
            for i in range(segment_start_idx + 1, len(geom)):
                point = geom[i]
                dist, idx = kdtree.query((point['lat'], point['lon']))
                
                if dist < 0.0005:
                    end_node_info = db_locations[idx]
                    
                    
                    if end_node_info[0] != start_node_info[0]:
                        segment_points = geom[segment_start_idx:i+1]
                        linestring_wkt = "LINESTRING(" + ", ".join([f"{p['lon']} {p['lat']}" for p in segment_points]) + ")"
                        
                        ele_start = start_node_info[3] or 0
                        ele_end = end_node_info[3] or 0
                        ele_diff = ele_end - ele_start
                        gain = ele_diff if ele_diff > 0 else 0
                        loss = abs(ele_diff) if ele_diff < 0 else 0

                        cur.execute("""
                            INSERT INTO dwh.dim_trail_segment 
                            (trail_id, start_location_id, end_location_id, elevation_gain_m, elevation_loss_m, geom) 
                            VALUES (%s, %s, %s, %s, %s, ST_GeogFromText(%s))
                        """, (trail_id, start_node_info[0], end_node_info[0], gain, loss, linestring_wkt))
                        
                        inserted_segments += 1
                        
                        start_node_info = end_node_info
                        segment_start_idx = i

    conn.commit()
    cur.close()
    conn.close()
    print(f"SUKCES! Zapisano {inserted_trails} szlaków głównych i {inserted_segments} odcinków (krawędzi grafu) z obsługą PostGIS.")

if __name__ == "__main__":
    main()