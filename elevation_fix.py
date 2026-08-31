import os
import requests
import psycopg2
from dotenv import load_dotenv

load_dotenv()

def update_elevations():
    conn = psycopg2.connect(
        dbname=os.getenv("DB_NAME"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASS"),
        host=os.getenv("DB_HOST"),
        port=os.getenv("DB_PORT")
    )
    cur = conn.cursor()

    cur.execute("""
        SELECT location_id, latitude, longitude 
        FROM dwh.dim_location 
        WHERE elevation_m = 0 AND location_type != 'National Park';
    """)
    locations = cur.fetchall()

    if not locations:
        print("Wszystkie lokalizacje mają już przypisaną wysokość.")
        return

    print(f"Znaleziono {len(locations)} lokalizacji do aktualizacji. Pobieram dane...")

    for loc_id, lat, lon in locations:
        try:
            url = f"https://api.open-meteo.com/v1/elevation?latitude={lat}&longitude={lon}"
            response = requests.get(url)
            response.raise_for_status()
            
            data = response.json()
            elevation = data['elevation'][0]

            cur.execute("""
                UPDATE dwh.dim_location 
                SET elevation_m = %s 
                WHERE location_id = %s;
            """, (elevation, loc_id))
            
            print(f"Zaktualizowano ID {loc_id}: {elevation} m n.p.m.")
            
        except Exception as e:
            print(f"Błąd dla ID {loc_id}: {e}")

    conn.commit()
    cur.close()
    conn.close()
    print("Aktualizacja wysokości zakończona sukcesem!")

if __name__ == "__main__":
    update_elevations()