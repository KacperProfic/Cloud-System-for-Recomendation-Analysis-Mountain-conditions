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
    print("🚀 Łączenie z bazą danych...")
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur = conn.cursor()

        print("🔍 Szukam skrzyżowań szlaków w Tatrach...")
        query = """
        [out:json][timeout:180];
        way["highway"~"path|track|steps"](49.1, 19.8, 49.3, 20.2)->.all_trails;
        node(w.all_trails)->.all_nodes;
        foreach.all_nodes(
          way(bn)->.parent_ways;
          if (parent_ways.count(ways) > 1) {
            out;
          }
        );
        """
        
        headers = {'User-Agent': 'TatraDataWarehouse/1.0'}
        response = requests.post("https://overpass.openstreetmap.fr/api/interpreter", data={'data': query}, headers=headers)
        
        if response.status_code == 200:
            junctions = response.json().get('elements', [])
            inserted = 0
            
            for j in junctions:
                cur.execute("""
                    INSERT INTO dwh.dim_location (location_name, location_type, elevation_m, latitude, longitude, geom)
                    VALUES (%s, %s, %s, %s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326))
                """, (f"Skrzyżowanie (ID: {j['id']})", 'Junction', 0, j['lat'], j['lon'], j['lon'], j['lat']))
                inserted += 1

            conn.commit()
            print(f"🎉 Dodano {inserted} węzłów decyzyjnych (z obsługą PostGIS).")
            
    except Exception as e:
        print(f"❌ Wystąpił błąd: {e}")
    finally:
        if 'cur' in locals(): cur.close()
        if 'conn' in locals(): conn.close()

if __name__ == "__main__":
    main()