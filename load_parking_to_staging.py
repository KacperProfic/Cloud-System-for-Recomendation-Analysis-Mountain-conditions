import os
import requests
import psycopg2
from datetime import datetime
from dotenv import load_dotenv

# Załadowanie zmiennych środowiskowych (hasła do bazy)
load_dotenv()

def fetch_palenica_parking_status():
    """Pobiera dane z ukrytego API Droplabs dla TPN i zwraca procent zajętości."""
    target_date = datetime.now().strftime('%Y-%m-%d')
    url = f"https://api.droplabs.pl/user-api/facilities/669/online_groups/13713/activities?locale=pl&admissionStartDate={target_date}&admissionEndDate={target_date}"
    
    try:
        response = requests.get(url)
        response.raise_for_status()
        dane = response.json()
    except Exception as e:
        print(f"Błąd połączenia z API TPN: {e}")
        return None, "Błąd API"

    dostepne_miejsca = None

    # Szukamy biletu na samochód osobowy (ID produktu 9038)
    for aktywnosc in dane:
        if aktywnosc.get('id') == 9038:
            polityka = aktywnosc.get('admissionPolicy', {})
            admission_date = polityka.get('admissionDate')
            
            if admission_date and isinstance(admission_date, dict):
                dostepne_miejsca = admission_date.get('numberOfSeats')
            break

    # Przeliczanie miejsc na procenty (zakładamy 1000 miejsc)
    if dostepne_miejsca is not None:
        if dostepne_miejsca > 1000:
            dostepne_miejsca = 1000
            
        occupancy_percent = int(((1000 - dostepne_miejsca) / 1000) * 100)
        
        if occupancy_percent == 100:
            status_text = "Pełny"
        elif occupancy_percent > 85:
            status_text = "Ostatnie miejsca"
        else:
            status_text = "Dostępny"
            
        return occupancy_percent, status_text
    else:
        return 100, "Pełny (Wyprzedane)"

def main():
    print("Inicjalizacja pobierania danych o parkingach TPN (API)...")
    
    # 1. Pobranie danych z API
    print("Pobieranie węzła: Palenica Białczańska...")
    occupancy_percent, status_text = fetch_palenica_parking_status()
    
    if occupancy_percent is None:
        print("Krytyczny błąd pobierania danych. Przerywam ładowanie.")
        return

    # 2. Połączenie z bazą danych hurtowni
    try:
        conn = psycopg2.connect(
            dbname=os.getenv("DB_NAME"),
            user=os.getenv("DB_USER"),
            password=os.getenv("DB_PASS"),
            host=os.getenv("DB_HOST"),
            port=os.getenv("DB_PORT")
        )
        cur = conn.cursor()

        # Pobieramy ID lokalizacji dla Palenicy Białczańskiej, żeby poprawnie złączyć fakty z wymiarem
        cur.execute("SELECT location_id FROM dwh.dim_location WHERE location_name = 'Palenica Białczańska' LIMIT 1;")
        result = cur.fetchone()
        
        if result:
            loc_id = result[0]
            obecny_czas = datetime.now()

            
            cur.execute("""
                INSERT INTO staging.raw_parking (location_id_requested, occupancy_percent, inserted_at)
                VALUES (%s, %s, %s);
            """, (loc_id, occupancy_percent, obecny_czas))
            
            conn.commit()
            print(f"Zapisano w stagingu: {occupancy_percent}% ({status_text})")
        else:
            print("Nie znaleziono lokalizacji 'Palenica Białczańska' w tabeli dim_location.")

    except Exception as e:
        print(f"Błąd bazy danych: {e}")
    finally:
        if 'cur' in locals():
            cur.close()
        if 'conn' in locals():
            conn.close()
            
    print("SUKCES! Zakończono proces ETL dla parkingów.")

if __name__ == "__main__":
    main()