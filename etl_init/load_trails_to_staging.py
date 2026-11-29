import requests
import psycopg2
import json
import math
import time
import os
from dotenv import load_dotenv

load_dotenv()

DB_CONFIG = {
    "dbname": os.getenv("DB_NAME"),
    "user": os.getenv("DB_USER"),
    "password": os.getenv("DB_PASS"),
    "host": os.getenv("DB_HOST"),
    "port": os.getenv("DB_PORT")
}

DIFFICULTY_MAP = {
    "hiking": 2,                      
    "mountain_hiking": 4,             
    "demanding_mountain_hiking": 6,   
    "alpine_hiking": 8,               
    "demanding_alpine_hiking": 9,     
    "difficult_alpine_hiking": 10     
}

OVERPASS_ENDPOINTS = [
    "https://overpass.openstreetmap.fr/api/interpreter",
    "https://overpass-api.de/api/interpreter"
]

def calculate_distance(lat1, lon1, lat2, lon2):
    R = 6371e3
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)
    a = math.sin(delta_phi/2)**2 + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda/2)**2
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1-a))

def main():
    print("🚀 Łączenie z bazą danych...")
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur = conn.cursor()

        print("🗺️ Pobieranie pełnej sieci szlaków z OpenStreetMap...")
        query = """
        [out:json][timeout:250];
        (
          way["highway"~"path|track|steps|pedestrian|service"]["foot"!="no"](49.0, 19.5, 49.4, 20.3);
          relation["route"="hiking"](49.0, 19.5, 49.4, 20.3);
        );
        out body geom;
        """
        
        data = None
        for endpoint in OVERPASS_ENDPOINTS:
            print(f"🔄 Próbuję połączyć z serwerem: {endpoint} ...")
            try:
                response = requests.post(endpoint, data={'data': query}, headers={'User-Agent': 'TatraDataWarehouse/1.0'})
                if response.status_code == 200:
                    data = response.json()
                    print("✅ Udało się pobrać dane!")
                    break
            except Exception:
                pass
            time.sleep(2)

        if not data:
            print("❌ Błąd pobierania danych.")
            return

        ways = [el for el in data.get('elements', []) if el['type'] == 'way']
        print(f"✅ Przetwarzanie {len(ways)} odcinków...")

        cur.execute("TRUNCATE TABLE staging.raw_trails;")
        
        inserted = 0
        for way in ways:
            tags = way.get('tags', {})
            geom = way.get('geometry', [])
            nodes = way.get('nodes', []) 
            
            if not geom or len(geom) < 2 or not nodes:
                continue

            start_coord = geom[0]
            end_coord = geom[-1]

            total_meters = sum(calculate_distance(geom[i]['lat'], geom[i]['lon'], geom[i+1]['lat'], geom[i+1]['lon']) for i in range(len(geom)-1))
            
            sac = tags.get('sac_scale', 'hiking')
            mapped_diff = DIFFICULTY_MAP.get(sac, 3)
            duration = int((total_meters / 1000) * 15 * (1 + (mapped_diff * 0.1)))
            
            payload = {
                "osm_id": way['id'],
                "name": tags.get('name', tags.get('ref', 'Nieznany odcinek')),
                "nodes": nodes,
                "geometry": geom, 
                "tags": tags,
                "difficulty_level": mapped_diff
            }

            cur.execute("INSERT INTO staging.raw_trails (api_payload, osm_id) VALUES (%s, %s)", (json.dumps(payload), way['id']))
            inserted += 1

        conn.commit()
        print(f"🎉 Sukces! Załadowano {inserted} szlaków do stagingu.")

    except Exception as e:
        print(f"❌ Wystąpił błąd: {e}")
    finally:
        if 'cur' in locals(): cur.close()
        if 'conn' in locals(): conn.close()

if __name__ == "__main__":
    main()