import psycopg2
import json
from datetime import datetime, timedelta
import random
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

def get_simulated_traffic(hour, is_weekend):
    if 7 <= hour <= 11:
        occupancy = random.randint(70, 100) if is_weekend else random.randint(40, 80)
    elif 12 <= hour <= 15:
        occupancy = random.randint(95, 100) if is_weekend else random.randint(70, 95)
    elif 16 <= hour <= 19:
        occupancy = random.randint(50, 80) if is_weekend else random.randint(30, 60)
    else:
        occupancy = random.randint(5, 20)
        
    status = "Pełny" if occupancy > 95 else "Ostatnie miejsca" if occupancy > 85 else "Dostępny"
    return occupancy, status

def main():
    print("🚀 Łączenie z bazą danych...")
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur = conn.cursor()

        print("⚠️ Komenda TRUNCATE wyłączona. Rozpoczynam generowanie zimowej historii parkingowej...")

        start_date = datetime(2026, 1, 15)
        end_date = datetime(2026, 2, 28)
        delta = timedelta(days=1)

        current_date = start_date
        inserted_count = 0

        while current_date <= end_date:
            date_str = current_date.strftime('%Y-%m-%d')
            is_weekend = current_date.weekday() >= 5
            
            for check_hour in [9, 13, 17]:
                occupancy_percent, status = get_simulated_traffic(check_hour, is_weekend)

                payload = {
                    "parking_name": "Palenica Białczańska",
                    "date": date_str,
                    "occupancy_percent": occupancy_percent,
                    "status": status,
                    "checked_at_hour": check_hour
                }

                
                insert_query = """
                    INSERT INTO staging.raw_parking (location_id_requested, scraped_text)
                    VALUES (
                        (SELECT location_id FROM dwh.dim_location WHERE location_name ILIKE '%%Palenica%%' LIMIT 1),
                        %s
                    )
                """
                cur.execute(insert_query, (json.dumps(payload),))
                inserted_count += 1

            current_date += delta
        
        conn.commit()
        print(f"🎉 Sukces! Wygenerowano {inserted_count} historycznych zrzutów z parkingu do stagingu.")

    except Exception as e:
        print(f"❌ Wystąpił krytyczny błąd: {e}")
    finally:
        if 'cur' in locals(): cur.close()
        if 'conn' in locals(): conn.close()

if __name__ == "__main__":
    main()