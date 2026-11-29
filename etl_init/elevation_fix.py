import os
import time
import psycopg2
import requests
from dotenv import load_dotenv

load_dotenv()

conn = psycopg2.connect(
    dbname=os.getenv("DB_NAME"),
    user=os.getenv("DB_USER"),
    password=os.getenv("DB_PASS"),
    host=os.getenv("DB_HOST"),
    port=os.getenv("DB_PORT"),
)
cur = conn.cursor()

cur.execute("""
    SELECT location_id, latitude, longitude
    FROM dwh.dim_location
    WHERE location_type IN ('Peak', 'Saddle')
      AND (elevation_m IS NULL OR elevation_m = 0)
      AND latitude IS NOT NULL AND longitude IS NOT NULL;
""")
rows = cur.fetchall()
print(f"Do uzupełnienia: {len(rows)} obiektów (Peak/Saddle)")

BATCH_SIZE = 100
for i in range(0, len(rows), BATCH_SIZE):
    batch = rows[i : i + BATCH_SIZE]
    lats = ",".join(str(r[1]) for r in batch)
    lons = ",".join(str(r[2]) for r in batch)

    resp = requests.get(
        "https://api.open-meteo.com/v1/elevation",
        params={"latitude": lats, "longitude": lons},
        timeout=15,
    )
    resp.raise_for_status()
    elevations = resp.json().get("elevation", [])

    for (loc_id, _, _), ele in zip(batch, elevations):
        if ele is not None:
            cur.execute(
                "UPDATE dwh.dim_location SET elevation_m = %s WHERE location_id = %s;",
                (int(round(ele)), loc_id),
            )

    print(f"Zaktualizowano {min(i + BATCH_SIZE, len(rows))}/{len(rows)}")
    time.sleep(1)

conn.commit()
cur.close()
conn.close()
print("Gotowe.")
