import requests
import psycopg2
import math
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

DIFFICULTY_MAP = {
    "hiking": 1, "mountain_hiking": 2, "demanding_mountain_hiking": 3, 
    "alpine_hiking": 4, "demanding_alpine_hiking": 5, "difficult_alpine_hiking": 6     
}

def fast_distance(lat1, lon1, lat2, lon2):
    dx = (lon2 - lon1) * math.cos(math.radians(lat1)) * 111320
    dy = (lat2 - lat1) * 110574
    return math.sqrt(dx*dx + dy*dy)

def main():
    print("🚀 Faza 1: Łączenie z DWH i pobieranie węzłów...")
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    
    cur.execute("SELECT location_id, latitude, longitude, elevation_m FROM dwh.dim_location WHERE latitude IS NOT NULL;")
    db_locations = cur.fetchall()
    print(f"📍 Załadowano {len(db_locations)} nazwanych punktów (POI) do pamięci.")

    print("🗺️ Faza 2: Pobieranie geometrii szlaków z OSM...")
    query = """
    [out:json][timeout:250];
    way["highway"~"path|track|steps"](49.1, 19.8, 49.3, 20.2);
    out geom;
    """
    response = requests.post("https://overpass-api.de/api/interpreter", data={'data': query}, headers={'User-Agent': 'TatraGraphBuilder/2.0'})
    ways = response.json().get('elements', [])
    print(f"✅ Pobrano {len(ways)} surowych ścieżek. Rozpoczynam cięcie przestrzenne...")

    inserted = 0
    
    for way in ways:
        tags = way.get('tags', {})
        geom = way.get('geometry', [])
        
        name = tags.get('name')
        if not name:
            symbol = tags.get('osmc:symbol', '')
            if 'red' in symbol: name = 'Szlak czerwony'
            elif 'blue' in symbol: name = 'Szlak niebieski'
            elif 'green' in symbol: name = 'Szlak zielony'
            elif 'yellow' in symbol: name = 'Szlak żółty'
            elif 'black' in symbol: name = 'Szlak czarny'
            else: name = 'Odcinek łącznikowy'

        sac = tags.get('sac_scale', 'hiking')
        diff = DIFFICULTY_MAP.get(sac, 2)
        
        segment_start = None
        current_points = []

        for point in geom:
            p_lat, p_lon = point['lat'], point['lon']
            
            best_node = None
            min_d = 50.0 
            
            for loc_id, l_lat, l_lon, l_ele in db_locations:
                d = fast_distance(p_lat, p_lon, l_lat, l_lon)
                if d < min_d:
                    min_d = d
                    best_node = {"id": loc_id, "ele": l_ele}
            
            if best_node:
                if segment_start is None:
                    segment_start = best_node
                    current_points = [point]
                elif best_node['id'] != segment_start['id']:
                    current_points.append(point)
                    
                    dist_m = sum(fast_distance(current_points[i]['lat'], current_points[i]['lon'], current_points[i+1]['lat'], current_points[i+1]['lon']) for i in range(len(current_points)-1))
                    ascent_m = max(0, (best_node['ele'] or 0) - (segment_start['ele'] or 0))
                    
                    duration = max(1, int(((dist_m * 1.3) / 1000.0 * 12.0) + (ascent_m / 100.0 * 10.0)))
                    
                    cur.execute("""
                        INSERT INTO dwh.dim_trail_segment 
                        (start_location_id, end_location_id, segment_name, difficulty_level, duration_minutes, inserted_at) 
                        VALUES (%s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                    """, (segment_start['id'], best_node['id'], name, diff, duration))
                    
                    inserted += 1
                    
                    segment_start = best_node
                    current_points = [point]
            else:
                if segment_start is not None:
                    current_points.append(point)

    conn.commit()
    cur.close()
    conn.close()
    print(f"🎉 SUKCES! Zapisano {inserted} precyzyjnie dociętych krawędzi do DWH.")

if __name__ == "__main__":
    main()