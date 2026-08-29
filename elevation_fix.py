import requests
import psycopg2
import time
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

def get_elevations_from_opentopodata(latitudes, longitudes):
    url = "https://api.opentopodata.org/v1/eudem25m"
    
    locations_str = "|".join([f"{lat},{lon}" for lat, lon in zip(latitudes, longitudes)])
    
    try:
        response = requests.get(url, params={"locations": locations_str}, timeout=15)
        if response.status_code == 200:
            data = response.json()
            results = data.get("results", [])
            return [res.get("elevation") for res in results], 200
        elif response.status_code == 429:
            return [], 429
        else:
            print(f"Błąd API: {response.status_code} - {response.text}")
            return [], response.status_code
    except Exception as e:
        print(f"Wyjątek podczas łączenia z API: {e}")
        return [], 500

def main():
    print("🚀 Wznawiam łatę wysokości (Przełączono na Fallback API: OpenTopoData)...")
    
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur = conn.cursor()
        
        cur.execute("""
            SELECT location_id, latitude, longitude 
            FROM dwh.dim_location 
            WHERE elevation_m = 0 AND location_id <> 0;
        """)
        missing_nodes = cur.fetchall()
        
        total_missing = len(missing_nodes)
        print(f"🔍 Pozostało do pobrania: {total_missing} punktów.")
        
        if total_missing == 0:
            print("🎉 Wszystko zaktualizowane! Brak pracy do wykonania.")
            return

        batch_size = 100
        updated_count = 0
        i = 0
        
        while i < total_missing:
            batch = missing_nodes[i:i + batch_size]
            
            ids = [row[0] for row in batch]
            lats = [row[1] for row in batch]
            lons = [row[2] for row in batch]
            
            print(f"📡 Pobieranie paczki {i+1} do {min(i+batch_size, total_missing)}...")
            elevations, status = get_elevations_from_opentopodata(lats, lons)
            
            if status == 429:
                print("⏳ Limit API osiągnięty. OpenTopoData pozwala na 1 zapytanie na sekundę. Usypiam na 5 sekund...")
                time.sleep(5)
                continue
                
            if not elevations or len(elevations) != len(batch):
                print("⚠️ Błąd pobierania paczki, próba pominięcia...")
                i += batch_size 
                time.sleep(2)
                continue
                
            update_query = """
                UPDATE dwh.dim_location 
                SET elevation_m = %s 
                WHERE location_id = %s;
            """
            
            for loc_id, ele in zip(ids, elevations):
                if ele is not None:
                    cur.execute(update_query, (int(round(ele)), loc_id))
                    updated_count += 1
            
            conn.commit()
            
            i += batch_size
            time.sleep(1.5)
            
        print(f"🎉 Sukces! Pomyślnie zaktualizowano resztę: {updated_count} lokalizacji.")
        
    except Exception as e:
        print(f"❌ Błąd skryptu: {e}")
        if 'conn' in locals(): conn.rollback()
    finally:
        if 'cur' in locals(): cur.close()
        if 'conn' in locals(): conn.close()

if __name__ == "__main__":
    main()