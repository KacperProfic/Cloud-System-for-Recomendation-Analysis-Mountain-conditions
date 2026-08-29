import requests
import psycopg2
import json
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

OVERPASS_URL = "https://overpass.openstreetmap.fr/api/interpreter"

OVERPASS_QUERY = """
[out:json][timeout:300];
(
  // 1. Szczyty i Przełęcze
  node["natural"="peak"](49.0, 19.5, 49.4, 20.3);
  node["natural"="saddle"](49.0, 19.5, 49.4, 20.3);
  
  // 2. Schroniska, hotele górskie i hostele
  node["tourism"~"alpine_hut|hotel|hostel"](49.0, 19.5, 49.4, 20.3);
  way["tourism"~"alpine_hut|hotel|hostel"](49.0, 19.5, 49.4, 20.3);
  
  // 3. Doliny (punkty startowe i osie ewakuacyjne)
  node["natural"="valley"](49.0, 19.5, 49.4, 20.3);
  way["natural"="valley"](49.0, 19.5, 49.4, 20.3);
  
  // 4. Infrastruktura transportowa, kasy biletowe i punkty informacyjne TPN/TANAP
  node["amenity"~"parking|ticket_office"](49.0, 19.5, 49.4, 20.3);
  way["amenity"~"parking|ticket_office"](49.0, 19.5, 49.4, 20.3);
  node["highway"="bus_stop"](49.0, 19.5, 49.4, 20.3);
  node["tourism"="information"](49.0, 19.5, 49.4, 20.3);
  
  // 5. Hydrologia: stawy i wodospady
  node["natural"~"waterfall|water"](49.0, 19.5, 49.4, 20.3);
  way["natural"="water"](49.0, 19.5, 49.4, 20.3);
  
  // 6. Bezpieczeństwo/Trudność: Odcinki szlaków wyposażone w sztuczne ułatwienia
  way["safety_rope"](49.0, 19.5, 49.4, 20.3);
  way["ladder"](49.0, 19.5, 49.4, 20.3);
  way["chains"](49.0, 19.5, 49.4, 20.3);

  // 7. KLUCZOWA NOWOŚĆ: Pełna sieć szlaków, ścieżek oraz asfaltowych/leśnych dróg dojazdowych
  // Pobieramy drogi o charakterze pieszym oraz dojazdowym/gospodarczym (highway=service/track), 
  // upewniając się, że ruch pieszy nie jest tam wyraźnie zabroniony (foot!=no)
  way["highway"~"path|footway|steps|track|pedestrian|service"]["foot"!="no"](49.0, 19.5, 49.4, 20.3);
  
  // Pobieramy dedykowane relacje szlaków turystycznych, co scali potok danych w spójną sieć
  relation["route"="hiking"](49.0, 19.5, 49.4, 20.3);
);
out center;
"""

def main():
    print("🚀 Rozpoczynam pobieranie kompletnych danych topograficznych z OpenStreetMap...")
    
    custom_headers = {
        "User-Agent": "ProjektInzynierskiTatra/2.0 (Zaawansowana topografia pod graf szlaków - kontakt: kacp.pro@gmail.com)"
    }
    
    try:
        response = requests.post(OVERPASS_URL, data={'data': OVERPASS_QUERY}, headers=custom_headers, timeout=300)
        
        if response.status_code != 200:
            print(f"❌ Błąd API Overpass: {response.status_code}")
            return
            
        data = response.json()
        elements = data.get("elements", [])
        print(f"✅ Sukces! Pobrano {len(elements)} obiektów geograficznych z Tatr (w tym kompletną sieć dróg i szlaków).")

        print("💾 Ładowanie i aktualizacja bazy danych (staging.raw_osm_data - UPSERT)...")
        
        conn = psycopg2.connect(**DB_CONFIG)
        cur = conn.cursor()
        
        upsert_query = """
            INSERT INTO staging.raw_osm_data (osm_id, osm_type, tags, lat, lon)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (osm_id) 
            DO UPDATE SET 
                osm_type = EXCLUDED.osm_type,
                tags = EXCLUDED.tags,
                lat = EXCLUDED.lat,
                lon = EXCLUDED.lon,
                inserted_at = CURRENT_TIMESTAMP;
        """
        
        processed_count = 0
        for el in elements:
            tags = el.get("tags", {})
            if not tags: 
                continue 
            
            if el["type"] == "node":
                lat = el.get("lat")
                lon = el.get("lon")
            elif el["type"] in ["way", "relation"]:
                lat = el.get("center", {}).get("lat")
                lon = el.get("center", {}).get("lon")
            else:
                continue 
            
            if lat is None or lon is None:
                continue

            cur.execute(upsert_query, (
                el["id"],
                el["type"],
                json.dumps(tags, ensure_ascii=False), 
                lat,
                lon
            ))
            processed_count += 1
            
        conn.commit() 
        print(f"🎉 SUKCES! Przetworzono i zaktualizowano {processed_count} rekordów w tabeli stagingowej.")
        
    except Exception as e:
        print(f"❌ Wystąpił błąd podczas procesu ETL: {e}")
        if 'conn' in locals(): 
            conn.rollback()
    finally:
        if 'cur' in locals(): cur.close()
        if 'conn' in locals(): conn.close()

if __name__ == "__main__":
    main()