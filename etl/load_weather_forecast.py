import json
import os
import sys
import time
import psycopg2
import requests
from dotenv import load_dotenv

load_dotenv()

DB_CONFIG = {
    "dbname": os.getenv("DB_NAME"),
    "user": os.getenv("DB_USER"),
    "password": os.getenv("DB_PASS"),
    "host": os.getenv("DB_HOST"),
    "port": os.getenv("DB_PORT"),
}

BASE_URL = "https://api.open-meteo.com/v1/forecast"
BATCH_SIZE = 30
MAX_RETRIES = 3


def fetch_with_retry(url, params):
    for attempt in range(1, MAX_RETRIES + 1):
        response = requests.get(url, params=params, timeout=20)
        if response.status_code == 429:
            print(f"⏳ Limit API (429) — próba {attempt}/{MAX_RETRIES}. Czekam 60s...")
            time.sleep(60)
            continue
        return response
    return response


def main():
    conn = None
    cur = None
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur = conn.cursor()

        cur.execute("""
            SELECT location_id, latitude, longitude
            FROM dwh.dim_location
            WHERE location_type IN ('Peak', 'Shelter')
              AND latitude IS NOT NULL AND longitude IS NOT NULL;
        """)
        locations = cur.fetchall()
        total = len(locations)
        print(f"🚀 Pobieranie prognozy (3 dni) dla {total} lokalizacji...")

        for i in range(0, total, BATCH_SIZE):
            batch = locations[i : i + BATCH_SIZE]
            lats = ",".join(str(loc[1]) for loc in batch)
            lons = ",".join(str(loc[2]) for loc in batch)
            ids = [loc[0] for loc in batch]

            params = {
                "latitude": lats,
                "longitude": lons,
                "forecast_days": 3,
                "daily": "temperature_2m_max,wind_speed_10m_max,wind_direction_10m_dominant,precipitation_sum,snowfall_sum",
                "hourly": "surface_pressure,relative_humidity_2m,snow_depth",
                "timezone": "Europe/Warsaw",
            }

            response = fetch_with_retry(BASE_URL, params)
            if response.status_code == 200:
                data_list = response.json()
                if not isinstance(data_list, list):
                    data_list = [data_list]

                for idx, weather_item in enumerate(data_list):
                    hourly = weather_item.get("hourly", {})
                    pressures = hourly.get("surface_pressure", [])
                    humidities = hourly.get("relative_humidity_2m", [])
                    snows = hourly.get("snow_depth", [])

                    daily_avg_p, daily_avg_h, daily_max_s = [], [], []
                    num_days = len(weather_item.get("daily", {}).get("time", []))

                    for d in range(num_days):
                        s, e = d * 24, d * 24 + 24
                        dp = [p for p in pressures[s:e] if p is not None]
                        dh = [h for h in humidities[s:e] if h is not None]
                        ds = [sn for sn in snows[s:e] if sn is not None]

                        daily_avg_p.append(round(sum(dp) / len(dp), 1) if dp else None)
                        daily_avg_h.append(int(sum(dh) / len(dh)) if dh else None)
                        daily_max_s.append(max(ds) if ds else 0.0)

                    weather_item["daily"]["pressure_hpa"] = daily_avg_p
                    weather_item["daily"]["humidity_percent"] = daily_avg_h
                    weather_item["daily"]["snow_depth_m"] = daily_max_s
                    weather_item.pop("hourly", None)
                    weather_item["is_forecast"] = True

                    cur.execute(
                        """
                        INSERT INTO staging.raw_weather (location_id_requested, api_payload)
                        VALUES (%s, %s);
                        """,
                        (ids[idx], json.dumps(weather_item)),
                    )

                print(f"✅ Przetworzono: {min(i + BATCH_SIZE, total)}/{total}")
            else:
                print(f"❌ Błąd API ({response.status_code}): {response.text[:200]}")

            time.sleep(5)

        conn.commit()
        print("🎉 Prognoza pogody zapisana w staging.raw_weather!")

    except Exception as e:
        print(f"❌ Błąd: {e}")
        if conn:
            conn.rollback()
        sys.exit(1)
    finally:
        if cur:
            cur.close()
        if conn:
            conn.close()


if __name__ == "__main__":
    main()
