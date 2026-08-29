import os
import pandas as pd
from sqlalchemy import create_engine
from dotenv import load_dotenv
import seaborn as sns
import matplotlib.pyplot as plt

load_dotenv()

db_user = os.getenv("DB_USER")
db_pass = os.getenv("DB_PASS")
db_host = os.getenv("DB_HOST")
db_port = os.getenv("DB_PORT")
db_name = os.getenv("DB_NAME")


conn_string = f"postgresql+psycopg2://{db_user}:{db_pass}@{db_host}:{db_port}/{db_name}"


engine = create_engine(conn_string)


query_weather = """
    SELECT 
        w.*, 
        l.location_name,
        t.full_date,
        t.month
    FROM dwh.fact_weather w
    JOIN dwh.dim_location l ON w.location_id = l.location_id
    JOIN dwh.dim_time t ON w.time_id = t.time_id
"""
query_segments = """
    SELECT * FROM dwh.dim_trail_segment
"""
df_segments = pd.read_sql_query(query_segments, engine)

df_weather_full = pd.read_sql_query(query_weather, engine)


print(df_weather_full.head())

sns.set_theme(style="whitegrid")


df_clean_heatmap = df_weather_full[~df_weather_full['location_name'].str.contains(r'\d', na=False, regex=True)]


pivot_weather = df_clean_heatmap.pivot_table(
    index='full_date', 
    columns='location_name', 
    values='temperature_c',
    dropna=False
)


plt.figure(figsize=(12, 6))
sns.heatmap(pivot_weather.isnull(), cbar=False, cmap='viridis')
plt.title('Mapa braków danych: Temperatura na nazwanych lokalizacjach', fontsize=14)
plt.ylabel('Data')
plt.xlabel('Lokalizacja')
plt.xticks(rotation=90) 
plt.show()


wybrane_szczyty = [      'Gerlach',                      'Hrebienok',
                         'Krywań',                        'Cubryna',
                      'Kościelec',                 'Bujaczy Wierch',
                   'Veľký Košiar',                   'Zadnie Jatki',
                 'Szalony Wierch',                'Płaczliwa Skała'] 
df_filtered = df_weather_full[df_weather_full['location_name'].isin(wybrane_szczyty)]

plt.figure(figsize=(12, 6))

sns.boxplot(
    data=df_filtered, 
    x='location_name', 
    y='wind_speed_kmh',
    palette='Set2'
)

plt.title('Rozkład prędkości wiatru dla wybranych szczytów', fontsize=14)
plt.ylabel('Prędkość wiatru (km/h)')
plt.xlabel('Lokalizacja')
plt.show()

plt.figure(figsize=(10, 6))

sns.scatterplot(
    data=df_segments, 
    x='difficulty_level', 
    y='duration_minutes',
    hue='difficulty_level', 
    palette='coolwarm',
    s=100, 
    alpha=0.7 
)

plt.title('Poziom trudności vs Czas przejścia odcinka', fontsize=14)
plt.xlabel('Poziom trudności (np. 1-10)')
plt.ylabel('Szacowany czas przejścia (minuty)')
plt.legend(title='Trudność')
plt.show()


monthly_stats = df_weather_full.groupby('month').agg({
    'temperature_c': 'mean',
    'precipitation_mm': 'mean' 
}).reset_index()


fig, ax1 = plt.subplots(figsize=(12, 6))


color = 'tab:red'
ax1.set_xlabel('Miesiąc')
ax1.set_ylabel('Średnia Temperatura (°C)', color=color)
sns.lineplot(data=monthly_stats, x='month', y='temperature_c', ax=ax1, color=color, marker='o', linewidth=2)
ax1.tick_params(axis='y', labelcolor=color)


ax2 = ax1.twinx()  
color = 'tab:blue'
ax2.set_ylabel('Średnia ilość opadów (mm)', color=color)
sns.lineplot(data=monthly_stats, x='month', y='precipitation_mm', ax=ax2, color=color, marker='s', linestyle='--', linewidth=2)
ax2.tick_params(axis='y', labelcolor=color)

plt.title('Sezonowość w Tatrach: Średnia Temperatura i Średnia Ilość Opadów wg Miesięcy', fontsize=14)
plt.xticks(range(1, 13))
plt.show()