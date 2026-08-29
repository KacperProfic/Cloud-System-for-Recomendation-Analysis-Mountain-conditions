import requests
from bs4 import BeautifulSoup
import psycopg2
import json
from datetime import datetime
import time
import re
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

PARKING_NODES = [
    {
        "name": "Palenica Białczańska", 
        "url": "https://tpn.pl/kup-bilet/parking-palenica-bialczanska-i-lysa-polana",
        "dwh_search": "Palenica Białczańska"  
    },
    {
        "name": "Parking Brzeziny", 
        "url": "https://tpn.pl/kup-bilet/parking-brzeziny",
        "dwh_search": "Brzeziny" 
    }
]


HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8',
    'Accept-Language': 'pl-PL,pl;q=0.9,en-US;q=0.8,en;q=0.7',
    'Connection': 'keep-alive',
    'Upgrade-Insecure-Requests': '1'
}

def scrape_tpn_parking(session, url):
    response = session.get(url, headers=HEADERS, timeout=10)
    
    if response.status_code != 200:
        raise Exception(f"Błąd połączenia: HTTP {response.status_code}")

    soup = BeautifulSoup(response.text, 'html.parser')
    
    
    
    status_element = soup.find('div', class_='availability-status')
    tickets_element = soup.find('span', class_='tickets-left')      

    status_text = status_element.text.strip() if status_element else "Dostępny"
    
    occupancy_percent = 50
    if tickets_element:
        numbers = re.findall(r'\d+', tickets_element.text)
        if numbers:
            zostalo = int(numbers[0])
            
            occupancy_percent = int(((1000 - zostalo) / 1000) * 100) 
            
    if "brak miejsc" in status_text.lower() or "wyprzedane" in status_text.lower():
        occupancy_percent = 100
        status_text = "Pełny"
    elif occupancy_percent > 85:
        status_text = "Ostatnie miejsca"

    return occupancy_percent, status_text

def main():
    print("🚀 Inicjalizacja Web Scrapera TPN...")
    
    
    session = requests.Session()
    
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur = conn.cursor()
        
        today_str = datetime.now().strftime('%Y-%m-%d')
        current_hour = datetime.now().hour
        inserted_count = 0

        for parking in PARKING_NODES:
            p_name = parking['name']
            print(f"\n⚙️ Scrapowanie węzła: {p_name}...")
            
            cur.execute("SELECT location_id FROM dwh.dim_location WHERE location_name ILIKE %s LIMIT 1;", (f'%{parking["dwh_search"]}%',))
            loc_result = cur.fetchone()
            
            if not loc_result:
                print(f"  ❌ OMINIĘTO: Brak lokalizacji w DWH.")
                continue
                
            location_id = loc_result[0]
            occupancy_percent, status = None, "Brak danych ze scrapera"
            
            try:
                occupancy_percent, status = scrape_tpn_parking(session, parking['url'])
                print("  ✅ Źródło: Web Scraping HTML (TPN)")
            except Exception as e:
                print(f"  ⚠️ Awaria Scrapera ({e}).")

            payload = {
                "parking_name": p_name,
                "date": today_str,
                "occupancy_percent": occupancy_percent,
                "status": status,
                "checked_at_hour": current_hour
            }

            insert_query = """
                INSERT INTO staging.raw_parking (location_id_requested, scraped_text)
                VALUES (%s, %s)
            """
            cur.execute(insert_query, (location_id, json.dumps(payload)))
            inserted_count += 1
            
            print(f"  💾 Zapisano w bazie: {occupancy_percent}% ({status})")
            time.sleep(2) 
        conn.commit()
        print(f"\n🎉 SUKCES! Zakończono proces ETL dla {inserted_count} lokalizacji.")

    except Exception as e:
        print(f"\n❌ Krytyczny błąd: {e}")
    finally:
        if 'cur' in locals(): cur.close()
        if 'conn' in locals(): conn.close()

if __name__ == "__main__":
    main()