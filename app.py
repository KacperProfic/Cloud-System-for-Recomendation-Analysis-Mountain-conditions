import os
import psycopg2
import networkx as nx
import difflib
import pandas as pd
from scipy.spatial import KDTree
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_core.messages import SystemMessage, HumanMessage
from dotenv import load_dotenv
import re
import pickle

load_dotenv()

DB_CONFIG = {
    "dbname": os.getenv("DB_NAME"),
    "user": os.getenv("DB_USER"),
    "password": os.getenv("DB_PASS"),
    "host": os.getenv("DB_HOST"),
    "port": os.getenv("DB_PORT"),
}


class TatraGraphAgent:
    def __init__(
        self, api_key, cache_path="tatra_graph_cache.pkl", force_rebuild=False
    ):
        os.environ["GOOGLE_API_KEY"] = api_key
        self.llm = ChatGoogleGenerativeAI(model="gemini-3.6-flash")
        self.cache_path = cache_path

        if not force_rebuild and os.path.exists(self.cache_path):
            print(
                f"⚡ Ładowanie grafu i indeksu KD-Tree z cache ({self.cache_path})..."
            )
            with open(self.cache_path, "rb") as f:
                cache = pickle.load(f)
            self.G = cache["G"]
            self.largest_cc = cache["largest_cc"]
            self.all_nodes = cache["all_nodes"]
            self.spatial_node_names = cache["spatial_node_names"]
            self.kdtree = cache["kdtree"]
            print(f"✅ Załadowano z cache! Wektorów: {self.G.number_of_edges()}")
        else:
            self.G = nx.DiGraph()
            self._load_graph_from_dwh()
            self._build_spatial_index()

            print(f"💾 Zapisywanie grafu i KD-Tree do cache ({self.cache_path})...")
            with open(self.cache_path, "wb") as f:
                pickle.dump(
                    {
                        "G": self.G,
                        "largest_cc": self.largest_cc,
                        "all_nodes": self.all_nodes,
                        "spatial_node_names": self.spatial_node_names,
                        "kdtree": self.kdtree,
                    },
                    f,
                    protocol=pickle.HIGHEST_PROTOCOL,
                )

    def _get_db_connection(self):
        return psycopg2.connect(**DB_CONFIG)

    def _load_graph_from_dwh(self):
        print("⚙️ Budowanie skierowanego grafu Tatr w pamięci (NetworkX)...")
        conn = psycopg2.connect(**DB_CONFIG)
        cur = conn.cursor()

        cur.execute("""
            SELECT start_point, end_point, final_rag_chunk 
            FROM dwh.v_rag_context_enriched;
        """)
        rows = cur.fetchall()

        for start_node, end_node, chunk in rows:
            self.G.add_edge(start_node, end_node, text=chunk)
            if "JEDNOKIERUNKOWY" not in chunk:
                self.G.add_edge(end_node, start_node, text=chunk)

        conn.close()

        komponenty = list(nx.weakly_connected_components(self.G))
        self.largest_cc = max(komponenty, key=len)
        self.all_nodes = list(self.largest_cc)

        print(f"✅ Graf gotowy! Załadowano {self.G.number_of_edges()} wektorów.")

    def _build_spatial_index(self):
        """Buduje indeks przestrzenny KD-Tree wyłącznie dla węzłów z głównego kontynentu grafu."""
        with self._get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT location_name, latitude, longitude
                    FROM dwh.v_spatial_locations_unique
                    WHERE latitude IS NOT NULL AND longitude IS NOT NULL;
                """)
                rows = cur.fetchall()

        coords = []
        names = []
        for name, lat, lon in rows:
            if name in self.largest_cc:
                coords.append((float(lat), float(lon)))
                names.append(name)

        self.spatial_node_names = names
        self.kdtree = KDTree(coords) if coords else None

    def _extract_locations(self, user_query):
        prompt = f"""
        Z poniższego pytania wyciągnij WSZYSTKIE punkty trasy w kolejności ich odwiedzania (start, punkty pośrednie, meta).
        KRYTYCZNE: Używaj zawsze MIANOWNIKA i oficjalnych nazw (np. "Dolina Pięciu Stawów", "Zawrat", "Kozi Wierch").
        Zwróć wynik DOKŁADNIE jako nazwy oddzielone znakiem |, np.: Dolina Pięciu Stawów | Zawrat | Kozi Wierch
        Jeśli w pytaniu nie ma żadnych punktów geograficznych, zwróć słowo: Brak
        Pytanie: {user_query}
        """
        response_obj = self.llm.invoke([HumanMessage(content=prompt)])
        raw_content = response_obj.content

        if isinstance(raw_content, list):
            text_content = (
                raw_content[0].get("text", "")
                if isinstance(raw_content[0], dict)
                else str(raw_content[0])
            )
        else:
            text_content = str(raw_content)

        if "brak" in text_content.lower():
            return []

        return [p.strip() for p in text_content.split("|") if p.strip()]

    def _get_elevation(self, query_name: str) -> int:
        """Pobiera wysokość punktu (m n.p.m.). Jeśli wynosi 0, bierze wysokość najbliższego punktu z DWH."""
        with self._get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT elevation_m, latitude, longitude
                    FROM dwh.v_spatial_locations_unique
                    WHERE location_name ILIKE %s
                    ORDER BY (elevation_m > 0) DESC, (location_name = %s) DESC, LENGTH(location_name) ASC
                    LIMIT 1;
                    """,
                    (f"%{query_name}%", query_name),
                )
                row = cur.fetchone()
                if not row:
                    return 0

                ele, lat, lon = row
                if ele and ele > 0:
                    return int(ele)

                if lat is not None and lon is not None:
                    cur.execute(
                        """
                        SELECT elevation_m
                        FROM dwh.v_spatial_locations_unique
                        WHERE elevation_m > 0 AND latitude IS NOT NULL AND longitude IS NOT NULL
                        ORDER BY POWER(latitude - %s, 2) + POWER(longitude - %s, 2) ASC
                        LIMIT 1;
                        """,
                        (lat, lon),
                    )
                    near = cur.fetchone()
                    return int(near[0]) if near else 0
        return 0

    def _get_node_from_dwh(self, query_name: str):
        """Szuka lokalizacji w DWH; jeśli nie leży na szlaku, przyciąga ją do najbliższego węzła w grafie."""
        with self._get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT location_name, latitude, longitude
                    FROM dwh.v_spatial_locations_unique
                    WHERE location_name ILIKE %s
                    ORDER BY (location_name = %s) DESC, LENGTH(location_name) ASC
                    LIMIT 1;
                """,
                    (f"%{query_name}%", query_name),
                )
                row = cur.fetchone()

        if not row:
            return None

        loc_name, lat, lon = row

        if loc_name in self.largest_cc:
            return loc_name

        if self.kdtree is not None and lat is not None and lon is not None:
            _, idx = self.kdtree.query([float(lat), float(lon)])
            return self.spatial_node_names[idx]

        return loc_name

    def _get_live_conditions(self, target_query: str) -> str:
        """Pobiera aktualną pogodę, alerty TOPR/TPN i stan parkingu bezpośrednio z DWH."""
        sections = []
        with self._get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT avalanche_level, alert_text, published_at
                    FROM dwh.fact_trail_alert
                    ORDER BY published_at DESC
                    LIMIT 2;
                """)
                alerts = cur.fetchall()
                if alerts:
                    alert_lines = [
                        f"- (Lawiny: {lvl} st.) {txt}" for lvl, txt, _ in alerts
                    ]
                    sections.append(
                        "AKTUALNE ALERTY (TOPR / TPN):\n" + "\n".join(alert_lines)
                    )

                cur.execute(
                    """
                    SELECT l.location_name, w.temperature_c, w.wind_speed_kmh,
                           w.precipitation_mm, w.snowfall_cm, w.snow_depth_m, w.pressure_hpa
                    FROM dwh.fact_weather w
                    JOIN dwh.dim_location l ON w.location_id = l.location_id
                    WHERE l.location_name ILIKE %s
                    ORDER BY w.time_id ASC
                    LIMIT 1;
                """,
                    (f"%{target_query}%",),
                )
                weather = cur.fetchone()
                if weather:
                    loc, temp, wind, prec, snow_fall, snow_depth, press = weather
                    sections.append(
                        f"PROGNOZA POGODY ({loc}):\n"
                        f"- Temp. max: {temp}°C | Wiatr: {wind} km/h | Ciśnienie: {press} hPa\n"
                        f"- Opady: {prec} mm | Świeży śnieg: {snow_fall} cm | Pokrywa śnieżna: {snow_depth} m"
                    )

                cur.execute("""
                    SELECT available_spots, measured_at
                    FROM dwh.fact_parking_traffic
                    ORDER BY measured_at DESC
                    LIMIT 1;
                """)
                parking = cur.fetchone()
                if parking:
                    spots, ts = parking
                    sections.append(
                        f"PARKING (Palenica Białczańska): ok. {spots} wolnych miejsc (stan z {ts:%Y-%m-%d %H:%M})."
                    )

        return (
            "\n\n".join(sections)
            if sections
            else "Brak aktualnych danych dynamicznych w DWH."
        )

    def chat(self, user_query):
        print(f"\n🤖 Analizuję zapytanie: '{user_query}'...")
        raw_points = self._extract_locations(user_query)
        print(f"   [KROK 1: LLM] Rozpoznano punkty: {raw_points}")

        if len(raw_points) == 0:
            return "Proszę, podaj nazwę szczytu, schroniska lub trasy w Tatrach."

        common_rules = """Jesteś asystentem AI i systemem wspomagania decyzji dla turystów w Tatrach (opartym na hurtowni danych DWH).
NIGDY nie przedstawiaj się jako przewodnik tatrzański ani ratownik – jesteś wyłącznie narzędziem informacyjnym.

ZASADY BEZPIECZEŃSTWA I REGULAMINY (TPN / TANAP):
1. Opieraj się WYŁĄCZNIE na dostarczonym KONTEKŚCIE z DWH (nie zmyślaj liczb ani warunków).
2. Odnieś się do zagrożenia lawinowego TOPR, komunikatów TPN oraz prognozy pogody. Przy warunkach zimowych (2+ stopień lawinowy, mróz, śnieg) wskaż wymagany sprzęt (raki, czekan, kask, lawinowe ABC).
3. Regulamin TPN (Polska): od 1 marca do 30 listopada obowiązuje zakaz poruszania się po szlakach od zmierzchu do świtu; od 1 grudnia do 15 maja zamknięte są wybrane szlaki (m.in. Świstówka Roztocka, Przełęcz w Grzybowcu – Wyżnia Kondracka Przełęcz, Dolina Tomanowa – Chuda Przełączka).
4. Regulamin TANAP (Słowacja): jeśli trasa lub punkty pośrednie zahaczają o stronę słowacką (np. sedlo, štít, dolina po stronie SK), przypomnij o sezonowym zamknięciu szlaków wysokogórskich (1 listopada – 31 maja) oraz o konieczności posiadania ubezpieczenia górskiego (akcje ratunkowe HZS są odpłatne).
5. Jeśli użytkownik planuje coś niezgodnego z regulaminem (np. wyjście przed świtem, marsz po zmroku, wejście na szlak w okresie zamknięcia), nie odmawiaj odpowiedzi, ale wyraźnie ostrzeż, że jest to niezgodne z regulaminem parku i wskaż konsekwencje (ryzyko mandatu od straży parku, zagrożenie dla przyrody, a na Słowacji także ryzyko odmowy wypłaty ubezpieczenia i pełnych kosztów akcji HZS).
6. Pisz konkretnie, rzeczowo i po polsku."""

        if len(raw_points) == 1:
            target = raw_points[0]
            live_conditions = self._get_live_conditions(target)
            system_prompt = f"""{common_rules}

KONTEKST DWH DLA PUNKTU {target}:
{live_conditions}
"""
            response_obj = self.llm.invoke(
                [SystemMessage(content=system_prompt), HumanMessage(content=user_query)]
            )
            raw_content = response_obj.content
            if isinstance(raw_content, list):
                return (
                    raw_content[0].get("text", "")
                    if isinstance(raw_content[0], dict)
                    else str(raw_content[0])
                )
            return str(raw_content)

        graph_nodes = []
        elevations = []
        for p in raw_points:
            node = self._get_node_from_dwh(p)
            if not node:
                return f"Nie potrafię odnaleźć na mapie punktu: '{p}'."
            graph_nodes.append(node)
            elevations.append(self._get_elevation(p))

        print(f"   [KROK 2: GRAF] Dopasowano węzły: {graph_nodes}")
        print(f"   [KROK 2: WYSOKOŚCI] {list(zip(raw_points, elevations))}")

        total_dist_m = 0.0
        total_time_min = 0.0
        total_ascent_m = 0
        max_diff = 1
        named_waypoints = []
        leg_summaries = []

        for idx in range(len(graph_nodes) - 1):
            u_raw, v_raw = raw_points[idx], raw_points[idx + 1]
            u_node, v_node = graph_nodes[idx], graph_nodes[idx + 1]
            u_ele, v_ele = elevations[idx], elevations[idx + 1]

            if u_node == v_node:
                continue

            try:
                leg_path = nx.shortest_path(self.G, source=u_node, target=v_node)
            except nx.NetworkXNoPath:
                return f"Nie istnieje bezpieczne połączenie szlakiem na odcinku: {u_raw} -> {v_raw}."
            except nx.NodeNotFound as e:
                return f"BŁĄD GRAFU: Punkt ({e}) nie ma połączenia z główną siecią szlaków."

            undirected_len = nx.shortest_path_length(
                self.G.to_undirected(as_view=True), source=u_node, target=v_node
            )
            detour_note = ""
            if (len(leg_path) - 1) > undirected_len * 1.35:
                detour_note = (
                    f" [UWAGA TOPOLOGICZNA: Bezpośrednie przejście {u_raw} -> {v_raw} jest ZABLOKOWANE "
                    f"(szlak jednokierunkowy pod prąd). Wyznaczono legalny objazd dookoła!]"
                )

            leg_dist_m = 0.0
            leg_time_min = 0.0

            diff_multiplier = {1: 1.0, 2: 1.05, 3: 1.2, 4: 1.35, 5: 2.2}

            for i in range(len(leg_path) - 1):
                a, b = leg_path[i], leg_path[i + 1]
                chunk = self.G.get_edge_data(a, b).get("text", "")

                d_match = re.search(r"Dystans:\s*(\d+(?:\.\d+)?)\s*m", chunk)
                t_match = re.search(r"Czas wejścia:\s*(\d+(?:\.\d+)?)\s*min", chunk)
                diff_match = re.search(r"Trudność:\s*(\d+)/5", chunk)

                edge_diff = min(5, int(diff_match.group(1))) if diff_match else 1
                max_diff = max(max_diff, edge_diff)

                if d_match:
                    leg_dist_m += float(d_match.group(1))
                if t_match:
                    leg_time_min += float(t_match.group(1)) * diff_multiplier.get(
                        edge_diff, 1.0
                    )

                if (
                    not a.startswith(
                        ("Węzeł szlaku", "Skrzyżowanie", "Punkt nawigacyjny")
                    )
                    and a not in named_waypoints
                ):
                    named_waypoints.append(a)

            leg_ascent = 0
            if u_ele > 0 and v_ele > 0:
                diff_ele = v_ele - u_ele
                if diff_ele > 0:
                    leg_ascent = diff_ele
                    leg_time_min += (diff_ele / 100.0) * 10.0
                else:
                    leg_time_min += (abs(diff_ele) / 100.0) * 3.0

            total_dist_m += leg_dist_m
            total_time_min += leg_time_min
            total_ascent_m += leg_ascent
            leg_summaries.append(
                f"  * {u_raw} -> {v_raw}: {leg_dist_m / 1000:.2f} km, ok. {int(round(leg_time_min))} min"
                + (f", podejście +{leg_ascent} m" if leg_ascent > 0 else "")
                + detour_note
            )

        hours = int(total_time_min // 60)
        mins = int(round(total_time_min % 60))
        live_conditions = self._get_live_conditions(raw_points[-1])

        full_context = (
            f"PARAMETRY TRASY (WYLICZONE Z GRAFU DWH):\n"
            f"- Pełna trasa: {' -> '.join(raw_points)}\n"
            f"- Odcinki:\n" + "\n".join(leg_summaries) + "\n"
            f"- Łączny dystans: {total_dist_m / 1000:.2f} km ({int(total_dist_m)} m)\n"
            f"- Łączne przewyższenie (podejścia): ok. {total_ascent_m} m\n"
            f"- Łączny szacowany czas przejścia: {hours} godz. {mins} min ({int(round(total_time_min))} min)\n"
            f"- Maksymalna trudność na trasie: {max_diff}/5\n"
            f"- Kluczowe punkty na trasie: {', '.join(named_waypoints[:15]) if named_waypoints else 'Brak dodatkowych'}\n\n"
            f"{live_conditions}"
        )

        system_prompt = f"""{common_rules}

DODATKOWE ZASADY DLA TRASY:
- Podaj dokładnie wyliczony dystans, podział na odcinki i łączny czas przejścia z kontekstu.
- Jeśli przy którymś odcinku w kontekście pojawi się [UWAGA TOPOLOGICZNA], wyraźnie ostrzeż na samym początku odpowiedzi, że bezpośrednie przejście jest zakazane pod prąd (szlak jednokierunkowy), a podane parametry dotyczą legalnego objazdu.

KONTEKST DWH:
{full_context}
"""

        response_obj = self.llm.invoke(
            [SystemMessage(content=system_prompt), HumanMessage(content=user_query)]
        )
        raw_content = response_obj.content

        if isinstance(raw_content, list):
            return (
                raw_content[0].get("text", "")
                if isinstance(raw_content[0], dict)
                else str(raw_content[0])
            )
        return str(raw_content)


if __name__ == "__main__":
    load_dotenv()
    api_key = os.getenv("GOOGLE_API_KEY")
    if not api_key:
        print("❌ Brak klucza GOOGLE_API_KEY w pliku .env")
        exit(1)

    agent = TatraGraphAgent(api_key=api_key)

    print("\n" + "=" * 70)
    print("🏔️  ASYSTENT TATRZAŃSKI (DWH + NetworkX + LLM)")
    print("Wpisz pytanie o trasę, pogodę lub warunki w Tatrach.")
    print("Wpisz 'exit', 'q' lub naciśnij Ctrl+C, aby zakończyć.")
    print("=" * 70)

    while True:
        try:
            user_query = input("\n🧭 Twoje pytanie: ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\n👋 Do zobaczenia na szlaku!")
            break

        if not user_query:
            continue

        if user_query.lower() in ("exit", "quit", "q", "wyjdz", "koniec"):
            print("👋 Do zobaczenia na szlaku!")
            break

        try:
            response = agent.chat(user_query)
            print("\n" + "-" * 70)
            print(response)
            print("-" * 70)
        except Exception as e:
            print(f"\n❌ Wystąpił błąd podczas przetwarzania zapytania: {e}")
