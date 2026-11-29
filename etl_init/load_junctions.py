import requests
import psycopg2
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

def main():
    print("Rozpoczynam wyszukiwanie skrzyżowań szlaków w pełnych Tatrach...")
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur = conn.cursor()

        query = """
        [out:json][timeout:180];
        way["highway"~"path|track|steps"](49.0, 19.5, 49.4, 20.3)->.all_trails;
        node(w.all_trails)->.all_nodes;
        foreach.all_nodes(
          way(bn)->.parent_ways;
          if (parent_ways.count(ways) > 1) {
            out;
          }
        );
        """
        
        headers = {'User-Agent': 'TatraDWH/3.0'}
        response = requests.post("https://overpass-api.de/api/interpreter", data={'data': query}, headers=headers)
        response.raise_for_status()
        
        junctions = response.json().get('elements', [])
        inserted = 0
        
        for j in junctions:
            cur.execute("""
                INSERT INTO dwh.dim_location (location_name, location_type, elevation_m, latitude, longitude, geom)
                VALUES (%s, %s, NULL, %s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326))
                ON CONFLICT (location_name) DO NOTHING;
            """, (f"Skrzyżowanie (ID: {j['id']})", 'Junction', j['lat'], j['lon'], j['lon'], j['lat']))
            inserted += cur.rowcount

        conn.commit()
        print(f"SUKCES! Dodano {inserted} bezimiennych węzłów decyzyjnych do bazy.")
            
    except Exception as e:
        print(f"Błąd bazy danych/API: {e}")
    finally:
        if 'cur' in locals(): cur.close()
        if 'conn' in locals(): conn.close()

if __name__ == "__main__":
    main()