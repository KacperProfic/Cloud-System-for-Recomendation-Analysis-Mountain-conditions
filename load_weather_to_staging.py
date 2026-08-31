import requests
import psycopg2
import json
import time
from datetime import datetime, timedelta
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

BASE_URL = "https://archive-api.open-meteo.com/v1/archive"
BATCH_SIZE = 30

def main():
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur = conn.cursor()

        cur.execute("SELECT location_id, latitude, longitude FROM dwh.dim_location WHERE location_type IN ('Peak', 'Shelter');")        
        locations = cur.fetchall()
        total = len(locations)
        
        
        dzisiaj = datetime.now()
        bezpieczna_data_koncowa = dzisiaj - timedelta(days=7)
        pol_roku_temu = datetime(2026, 6, 20)

        data_koncowa = bezpieczna_data_koncowa.strftime("%Y-%m-%d")
        data_poczatkowa = pol_roku_temu.strftime("%Y-%m-%d")

        print(f"🚀 Rozpoczynam pobieranie historycznych danych dla {total} lokalizacji...")
        print(f"📅 Zakres danych: od {data_poczatkowa} do {data_koncowa}")

        for i in range(0, total, BATCH_SIZE):
            batch = locations[i:i + BATCH_SIZE]
            
            lats = ",".join([str(loc[1]) for loc in batch])
            lons = ",".join([str(loc[2]) for loc in batch])
            ids = [loc[0] for loc in batch]

            params = {
                "latitude": lats,
                "longitude": lons,
                "start_date": data_poczatkowa,
                "end_date": data_koncowa,  
                "daily": "temperature_2m_max,wind_speed_10m_max,wind_direction_10m_dominant,precipitation_sum,snowfall_sum",
                "hourly": "surface_pressure,relative_humidity_2m,snow_depth",
                "timezone": "Europe/Warsaw"
            }

            max_retries = 5
            retry_wait = 120
            success = False

            for attempt in range(max_retries):
                try:
                    response = requests.get(BASE_URL, params=params, timeout=20)
                except requests.exceptions.Timeout:
                    print(f"⚠️ Serwer nie odpowiada (Timeout)! Czekam {retry_wait}s... (Próba {attempt + 1}/{max_retries})")
                    time.sleep(retry_wait)
                    retry_wait *= 2
                    continue 
                except requests.exceptions.RequestException as e:
                    print(f"❌ Krytyczny błąd sieci: {e}")
                    break

                if response.status_code == 200:
                    data_list = response.json()
                    if not isinstance(data_list, list): data_list = [data_list]

                    for idx, weather_item in enumerate(data_list):
                        hourly_data = weather_item.get('hourly', {})
                        pressures = hourly_data.get('surface_pressure', [])
                        humidities = hourly_data.get('relative_humidity_2m', [])
                        snows = hourly_data.get('snow_depth', [])

                        daily_avg_pressure, daily_avg_humidity, daily_max_snow = [], [], []
                        num_days = len(weather_item.get('daily', {}).get('time', []))

                        for day_idx in range(num_days):
                            start, end = day_idx * 24, day_idx * 24 + 24
                            day_p = [p for p in pressures[start:end] if p is not None]
                            day_h = [h for h in humidities[start:end] if h is not None]
                            day_s = [s for s in snows[start:end] if s is not None]

                            daily_avg_pressure.append(round(sum(day_p)/len(day_p), 1) if day_p else None)
                            daily_avg_humidity.append(int(sum(day_h)/len(day_h)) if day_h else None)
                            daily_max_snow.append(max(day_s) if day_s else 0.0)

                        weather_item['daily']['pressure_hpa'] = daily_avg_pressure
                        weather_item['daily']['humidity_percent'] = daily_avg_humidity
                        weather_item['daily']['snow_depth_m'] = daily_max_snow
                        del weather_item['hourly']

                        cur.execute("""
                            INSERT INTO staging.raw_weather (location_id_requested, api_payload)
                            VALUES (%s, %s)
                        """, (ids[idx], json.dumps(weather_item)))
                    
                    print(f"✅ Przetworzono: {min(i + BATCH_SIZE, total)}/{total}")
                    success = True
                    break 
                
                elif response.status_code == 429:
                    print(f"⚠️ Limit 429! Czekam {retry_wait}s... (Próba {attempt + 1}/{max_retries})")
                    time.sleep(retry_wait)
                    retry_wait += 30
                else:
                
                    print(f"❌ Błąd API: Kod {response.status_code} - {response.text}")
                    break 

            time.sleep(30) 

        conn.commit()
        print(f"🎉 Sukces! Pobrane i zapisane.")

    except Exception as e:
        print(f"❌ Wystąpił błąd ogólny: {e}")
    finally:
        if 'cur' in locals(): cur.close()
        if 'conn' in locals(): conn.close()

if __name__ == "__main__":
    main()
