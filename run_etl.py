import subprocess
import sys
import time
import psycopg2
from app import DB_CONFIG

STAGING_SCRIPTS = [
    "etl/load_weather_forecast.py",
    "etl/load_alerts_to_staging.py",
    "etl/load_parking_to_staging.py",
]


def run_script(script_path: str) -> bool:
    print(f"\n▶️  Uruchamiam: {script_path}...")
    t0 = time.time()
    result = subprocess.run([sys.executable, script_path], check=False)
    elapsed = round(time.time() - t0, 1)

    if result.returncode == 0:
        print(f"✅ {script_path} zakończony poprawnie ({elapsed}s).")
        return True

    print(
        f"❌ {script_path} zakończony błędem (kod: {result.returncode}, czas: {elapsed}s)."
    )
    return False


def refresh_dwh():
    print("\n🔄 Odświeżam tabele faktów w DWH (CALL dwh.refresh_dynamic_facts())...")
    t0 = time.time()
    with psycopg2.connect(**DB_CONFIG) as conn:
        with conn.cursor() as cur:
            cur.execute("CALL dwh.refresh_dynamic_facts();")
        conn.commit()
    print(f"✅ DWH zaktualizowane ({round(time.time() - t0, 1)}s).")


def main():
    total_start = time.time()
    print("=" * 60)
    print("START POTOKU ETL (STAGING -> DWH)")
    print("=" * 60)

    failed = []
    for script in STAGING_SCRIPTS:
        if not run_script(script):
            failed.append(script)

    refresh_dwh()

    print("\n" + "=" * 60)
    total_time = round(time.time() - total_start, 1)
    if failed:
        print(f"⚠️  Potok zakończony z ostrzeżeniami ({total_time}s). Błędy w: {failed}")
    else:
        print(f"🚀 Cały potok ETL zakończony sukcesem w {total_time}s!")
    print("=" * 60)


if __name__ == "__main__":
    main()
