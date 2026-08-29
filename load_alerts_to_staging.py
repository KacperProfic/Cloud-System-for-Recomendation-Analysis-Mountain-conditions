import requests
from bs4 import BeautifulSoup
import psycopg2
import json
import re
from datetime import datetime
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

def fetch_topr_data():
    print("🕵️ Pobieranie danych z TOPR (Zagrożenie lawinowe)...")
    url = "https://lawiny.topr.pl/"
    headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}
    
    try:
        response = requests.get(url, headers=headers, timeout=10)
        if response.status_code == 200:
            soup = BeautifulSoup(response.text, 'html.parser')
            page_text = soup.get_text().lower()
            
            avalanche_level = 0
            if re.search(r'piąty|ekstremalne|5\s*stopień', page_text): avalanche_level = 5
            elif re.search(r'czwarty|wysokie|4\s*stopień', page_text): avalanche_level = 4
            elif re.search(r'trzeci|znaczne|3\s*stopień', page_text): avalanche_level = 3
            elif re.search(r'drugi|umiarkowane|2\s*stopień', page_text): avalanche_level = 2
            elif re.search(r'pierwszy|niskie|1\s*stopień', page_text): avalanche_level = 1
            
            paragraphs = soup.find_all(['p', 'div'])
            alert_text = " ".join([p.get_text(strip=True) for p in paragraphs if len(p.get_text(strip=True)) > 50])
            
            if avalanche_level == 0:
                alert_text = "Brak zagrożenia lawinowego w Tatrach. Komunikat letni."

            return {
                "source": "TOPR",
                "avalanche_level": avalanche_level,
                "alert_text": alert_text[:1000],
                "scrape_date": datetime.now().strftime("%Y-%m-%d")
            }
    except Exception as e:
        print(f"❌ Błąd podczas łączenia z TOPR: {e}")
    return None

def fetch_tpn_data():
    print("🌲 Pobieranie danych z TPN (Komunikat turystyczny)...")
    url = "https://tpn.gov.pl/komunikat-turystyczny"
    headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}
    
    try:
        response = requests.get(url, headers=headers, timeout=10)
        if response.status_code == 200:
            soup = BeautifulSoup(response.text, 'html.parser')
            
            elements = soup.find_all(['p', 'li', 'strong'])
            alert_text = " ".join([el.get_text(strip=True) for el in elements if len(el.get_text(strip=True)) > 20])
            
            return {
                "source": "TPN",
                "alert_text": alert_text[:1500],
                "scrape_date": datetime.now().strftime("%Y-%m-%d")
            }
    except Exception as e:
        print(f"❌ Błąd podczas łączenia z TPN: {e}")
    return None

def main():
    print("🚀 Łączenie z bazą danych PostgreSQL...")
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur = conn.cursor()
        
        topr_data = fetch_topr_data()
        tpn_data = fetch_tpn_data()
        
        insert_query = "INSERT INTO staging.raw_alerts (api_payload) VALUES (%s);"
        
        if topr_data:
            cur.execute(insert_query, (json.dumps(topr_data, ensure_ascii=False),))
            print(f"✅ Zapisano stan TOPR: Poziom {topr_data['avalanche_level']}")
            
        if tpn_data:
            cur.execute(insert_query, (json.dumps(tpn_data, ensure_ascii=False),))
            print("✅ Zapisano aktualne powiadomienia o szlakach z TPN.")

        conn.commit()
        print("🎉 Sukces! Proces ETL zakończony.")
        
    except Exception as e:
        print(f"❌ Wystąpił błąd bazy danych: {e}")
        if 'conn' in locals(): conn.rollback()
    finally:
        if 'cur' in locals(): cur.close()
        if 'conn' in locals(): conn.close()

if __name__ == "__main__":
    main()