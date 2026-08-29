import requests
import psycopg2
import json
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

OVERPASS_URL = "https://overpass-api.de/api/interpreter"

OVERPASS_QUERY = """
[out:json][timeout:300];
(
  way["highway"~"path|track|footway"](49.0, 19.5, 49.4, 20.3);
);
out geom;
"""

def main():
    print("🚀 Pobieranie inteligentnej siatki szlaków z OSM...")
    
    headers = {
        "User-Agent": "ProjektInzynierskiTatra/3.0 (Pobieranie krawedzi grafu)"
    }
    
    try:
        response = requests.post(OVERPASS_URL, data={'data': OVERPASS_QUERY}, headers=headers, timeout=300)
        
        if response.status_code != 200:
            print(f"❌ Serwer OSM odrzucił zapytanie! Kod HTTP: {response.status_code}")
            print(f"Szczegóły błędu (pierwsze 200 znaków): {response.text[:200]}")
            return
            
        data = response.json()
        elements = data.get("elements", [])
        
        print(f"📦 Pobrano z API {len(elements)} krawędzi szlaków. Trwa zapis do bazy...")
        
        conn = psycopg2.connect(**DB_CONFIG)
        cur = conn.cursor()
        
        upsert_query = """
            INSERT INTO staging.raw_trails (osm_id, api_payload)
            VALUES (%s, %s)
            ON CONFLICT (osm_id) 
            DO UPDATE SET api_payload = EXCLUDED.api_payload;
        """
        
        for el in elements:
            payload = {
                "tags": el.get("tags", {}),
                "nodes": el.get("nodes", []),
                "geometry": el.get("geometry", [])
            }
            cur.execute(upsert_query, (el["id"], json.dumps(payload)))
            
        conn.commit()
        print(f"✅ Zapisano pomyślnie {len(elements)} krawędzi szlaków w stagingu.")
        
    except requests.exceptions.Timeout:
        print("❌ Błąd: Przekroczono czas oczekiwania na odpowiedź serwera (Timeout). Spróbuj ponownie później.")
    except Exception as e:
        print(f"❌ Niespodziewany błąd: {e}")
    finally:
        if 'conn' in locals() and conn: 
            conn.close()

if __name__ == "__main__":
    main()