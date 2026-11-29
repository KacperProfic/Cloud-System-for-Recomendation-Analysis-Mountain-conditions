import math
import os
import pickle
import re
import sys

import networkx as nx
import psycopg2
from dotenv import load_dotenv
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from scipy.spatial import KDTree
from itertools import permutations

load_dotenv()

DB_CONFIG = {
    "dbname": os.getenv("DB_NAME"),
    "user": os.getenv("DB_USER"),
    "password": os.getenv("DB_PASS"),
    "host": os.getenv("DB_HOST"),
    "port": os.getenv("DB_PORT"),
}

# Próg odległości (w metrach) od najbliższego węzła na szlaku,
# powyżej którego punkt uznawany jest za pozaszlakowy.
OFF_TRAIL_THRESHOLD_M = 120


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
            self.node_names = cache["node_names"]
            self.node_coords = cache["node_coords"]
            self.node_elevations = cache["node_elevations"]
            self.spatial_node_ids = cache["spatial_node_ids"]
            self.kdtree = cache["kdtree"]
            print(f"✅ Załadowano z cache! Krawędzi: {self.G.number_of_edges()}")
        else:
            self.G = nx.DiGraph()
            self._load_graph_from_dwh()

            print(f"💾 Zapisywanie grafu i KD-Tree do cache ({self.cache_path})...")
            cache = {
                "G": self.G,
                "largest_cc": self.largest_cc,
                "all_nodes": self.all_nodes,
                "node_names": self.node_names,
                "node_coords": self.node_coords,
                "node_elevations": self.node_elevations,
                "spatial_node_ids": self.spatial_node_ids,
                "kdtree": self.kdtree,
            }
            with open(self.cache_path, "wb") as f:
                pickle.dump(cache, f)

    def _optimize_waypoint_order(self, raw_points, graph_nodes, elevations):
        """Znajduje optymalną kolejność punktów pośrednich (TSP z ustalonym startem i metą)."""
        n = len(graph_nodes)
        # Optymalizujemy tylko gdy mamy 2..6 punktów pośrednich
        if n < 4 or n > 8:
            return raw_points, graph_nodes, elevations, ""

        # 1. Prekalkulacja macierzy odległości między wszystkimi parami punktów
        dist_matrix = {}
        for i in range(n):
            for j in range(n):
                if i == j:
                    dist_matrix[(i, j)] = 0.0
                else:
                    try:
                        dist_matrix[(i, j)] = nx.shortest_path_length(
                            self.G, source=graph_nodes[i], target=graph_nodes[j], weight="dist"
                        )
                    except (nx.NetworkXNoPath, nx.NodeNotFound):
                        dist_matrix[(i, j)] = float("inf")

        def total_cost(order):
            return sum(dist_matrix[(order[k], order[k + 1])] for k in range(len(order) - 1))

        original_order = tuple(range(n))
        original_dist = total_cost(original_order)

        best_order = original_order
        best_dist = original_dist

        mid_indices = list(range(1, n - 1))
        for perm in permutations(mid_indices):
            candidate = (0,) + perm + (n - 1,)
            cost = total_cost(candidate)
            if cost < best_dist:
                best_dist = cost
                best_order = candidate

        # Podmieniamy kolejność tylko jeśli oszczędność to min. 500 m
        if best_order != original_order and (original_dist - best_dist) >= 500:
            new_raw = [raw_points[i] for i in best_order]
            new_nodes = [graph_nodes[i] for i in best_order]
            new_eles = [elevations[i] for i in best_order]
            note = (
                f"[OPTYMALIZACJA KOLEJNOŚCI]: Zoptymalizowano kolejność punktów pośrednich "
                f"(m.in. ze względu na szlaki jednokierunkowe i minimalizację dystansu). "
                f"Zamiast kolejności użytkownika ({' → '.join(raw_points)}, ok. {original_dist / 1000:.2f} km) "
                f"wyznaczono optymalny wariant: {' → '.join(new_raw)} (ok. {best_dist / 1000:.2f} km)."
            )
            return new_raw, new_nodes, new_eles, note

        return raw_points, graph_nodes, elevations, ""
    
    def ask_with_map(self, user_query: str) -> dict:
        """Zwraca odpowiedź LLM oraz współrzędne trasy i markerów do wizualizacji na mapie."""
        answer = self.chat(user_query)
        raw_points = self._extract_locations(user_query)

        route_coords = []
        markers = []

        if len(raw_points) >= 1:
            graph_nodes = []
            for idx, p in enumerate(raw_points):
                node, ele, off_trail_warn = self._resolve_location(p)
                if node and node in self.node_coords:
                    graph_nodes.append(node)
                    lat, lon = self.node_coords[node]
                    markers.append(
                        {
                            "name": p,
                            "ele": ele,
                            "lat": lat,
                            "lon": lon,
                            "is_off_trail": bool(off_trail_warn),
                            "role": "start"
                            if idx == 0
                            else ("end" if idx == len(raw_points) - 1 else "via"),
                        }
                    )
                    
            if len(graph_nodes) == len(raw_points):
                dummy_eles = [m["ele"] for m in markers]
                raw_points, graph_nodes, _, _ = self._optimize_waypoint_order(
                    raw_points, graph_nodes, dummy_eles
                )
                
            # Zbieranie wszystkich mikro-węzłów na najkrótszej ścieżce
            for i in range(len(graph_nodes) - 1):
                u_node, v_node = graph_nodes[i], graph_nodes[i + 1]
                if u_node == v_node:
                    continue
                try:
                    leg_path = nx.shortest_path(self.G, source=u_node, target=v_node, weight="dist")
                    for n in leg_path:
                        if n in self.node_coords:
                            pt = self.node_coords[n]
                            if route_coords:
                                jump_m = self._approx_distance_m(
                                    route_coords[-1][0], route_coords[-1][1], pt[0], pt[1]
                                )
                                if jump_m > 1000:
                                    continue  # pomiń kolizję nazwy (teleportacja)
                            route_coords.append(pt)
                except (nx.NetworkXNoPath, nx.NodeNotFound):
                    pass

        return {
            "answer": answer,
            "route_coords": route_coords,
            "markers": markers,
        }

    def _get_db_connection(self):
        return psycopg2.connect(**DB_CONFIG)

    def _load_graph_from_dwh(self):
        print("⚙️ Budowanie skierowanego grafu Tatr w pamięci (NetworkX, po location_id)...")
        conn = psycopg2.connect(**DB_CONFIG)
        cur = conn.cursor()

        # 1. Krawędzie bezpośrednio z dim_trail_segment (tylko < 10, żeby Świnica i Orla Perć zostały)
        cur.execute("""
            SELECT
                start_location_id,
                end_location_id,
                COALESCE(distance_m, 0)::float,
                COALESCE(duration_minutes, 0)::float,
                COALESCE(difficulty_level, 1)::int,
                COALESCE(is_oneway, false)
            FROM dwh.dim_trail_segment
            WHERE COALESCE(difficulty_level, 1) < 10;
        """)
        rows = cur.fetchall()

        for u_id, v_id, dist_m, dur_min, diff_lvl, is_oneway in rows:
            edge_attrs = {"dist": dist_m, "time": dur_min, "diff": diff_lvl}
            self.G.add_edge(u_id, v_id, **edge_attrs)
            if not is_oneway:
                self.G.add_edge(v_id, u_id, **edge_attrs)

        komponenty = list(nx.weakly_connected_components(self.G))
        self.largest_cc = max(komponenty, key=len)
        self.all_nodes = list(self.largest_cc)

        # 2. Nazwy i współrzędne węzłów po unikalnym location_id
        cur.execute("""
            SELECT location_id, location_name, latitude, longitude, COALESCE(elevation_m, 0)
            FROM dwh.dim_location
            WHERE latitude IS NOT NULL AND longitude IS NOT NULL;
        """)
        self.node_names = {}
        self.node_coords = {}
        self.node_elevations = {}
        spatial_ids = []
        spatial_coords = []

        for loc_id, loc_name, lat, lon, ele in cur.fetchall():
            self.node_names[loc_id] = loc_name
            self.node_elevations[loc_id] = int(ele)
            if loc_id in self.largest_cc:
                self.node_coords[loc_id] = (float(lat), float(lon))
                spatial_ids.append(loc_id)
                spatial_coords.append([float(lat), float(lon)])

        conn.close()

        self.spatial_node_ids = spatial_ids
        self.kdtree = KDTree(spatial_coords) if spatial_coords else None

        print(f"✅ Graf gotowy! Załadowano {self.G.number_of_edges()} krawędzi i {len(spatial_ids)} węzłów.")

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

    @staticmethod
    def _approx_distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> int:
        """Przybliżony dystans w metrach dla szerokości geograficznej Tatr (~49.2°N)."""
        d_lat_m = (lat1 - lat2) * 111200.0
        d_lon_m = (lon1 - lon2) * 72600.0
        return int(round(math.hypot(d_lat_m, d_lon_m)))

    def _extract_llm_text(self, response_obj) -> str:
        raw_content = response_obj.content
        if isinstance(raw_content, list):
            if not raw_content:
                return "⚠️ Model nie zwrócił treści odpowiedzi. Spróbuj ponownie sformułować pytanie."
            parts = []
            for part in raw_content:
                if isinstance(part, dict):
                    parts.append(part.get("text", ""))
                else:
                    parts.append(str(part))
            return (
                "\n".join(p for p in parts if p).strip() or "⚠️ Pusta odpowiedź modelu."
            )
        return str(raw_content)

    def _extract_locations(self, user_query):
        prompt = f"""
        Z poniższego pytania wyciągnij WSZYSTKIE punkty trasy w kolejności ich odwiedzania (start, punkty pośrednie, meta).
        KRYTYCZNE: Używaj zawsze MIANOWNIKA i oficjalnych nazw (np. "Dolina Pięciu Stawów", "Zawrat", "Kozi Wierch").
        Zwróć wynik DOKŁADNIE jako nazwy oddzielone znakiem |, np.: Dolina Pięciu Stawów | Zawrat | Kozi Wierch
        Jeśli w pytaniu nie ma żadnych punktów geograficznych, zwróć słowo: Brak
        Pytanie: {user_query}
        """
        response_obj = self.llm.invoke([HumanMessage(content=prompt)])
        text_content = self._extract_llm_text(response_obj)

        if "brak" in text_content.lower():
            return []

        return [p.strip() for p in text_content.split("|") if p.strip()]

    def _resolve_location(self, query_name: str):
        aliases = {
            "giewont": "Wielki Giewont",
            "szczyrbskie jezioro": "Štrba, Štrbské Pleso, hotel FIS",
            "śląski dom": "Sliezsky dom",
            "gerlach": "Gerlachovský štít",
            "łomnica": "Lomnický štít",
            "lodowy szczyt": "Ľadový štít",
            "krywań": "Kriváň",
            "sławkowski szczyt": "Slavkovský štít",
            "chata przy zielonym stawie": "Chata pri Zelenom plese",
            "schronisko tery'ego": "Téryho chata",
            "schronisko zbójnickie": "Zbojnícka chata",
        }
        query_name = aliases.get(query_name.strip().lower(), query_name)
        """Znajduje najlepszy obiekt w DWH (priorytet: Peak/Saddle/Shelter),
        zwraca krotkę (węzeł_w_grafie, wysokość_m, ostrzeżenie_pozaszlak)."""
        with self._get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT location_id, location_name, location_type, latitude, longitude, COALESCE(elevation_m, 0) AS ele
                    FROM dwh.dim_location
                    WHERE location_name ILIKE %(pattern)s
                      AND latitude IS NOT NULL
                      AND longitude IS NOT NULL
                    ORDER BY
                        CASE
                            WHEN LOWER(location_name) = LOWER(%(term)s) THEN 0
                            WHEN LOWER(location_name) LIKE LOWER(%(term)s) || ' /%%' THEN 1
                            WHEN LOWER(location_name) LIKE '%% / ' || LOWER(%(term)s) THEN 1
                            WHEN LOWER(location_name) LIKE LOWER(%(term)s) || '%%' THEN 2
                            ELSE 3
                        END ASC,
                        CASE WHEN location_type IN ('Peak', 'Saddle', 'Shelter', 'Lake', 'Parking') THEN 0 ELSE 1 END ASC,
                        LENGTH(location_name) ASC,
                        elevation_m DESC NULLS LAST
                    LIMIT 1;
                    """,
                    {"pattern": f"%{query_name}%", "term": query_name},
                )
                row = cur.fetchone()
                if not row:
                    return None, 0, None

                loc_id, loc_name, loc_type, lat, lon, ele = row
                lat, lon, ele = float(lat), float(lon), int(ele)

                # Fallback wysokości, jeśli wybrany obiekt nie ma podanej wysokości
                if ele == 0:
                    cur.execute(
                        """
                        SELECT elevation_m
                        FROM dwh.dim_location
                        WHERE elevation_m > 0
                          AND latitude IS NOT NULL AND longitude IS NOT NULL
                        ORDER BY POWER(latitude - %s, 2) + POWER(longitude - %s, 2) ASC
                        LIMIT 1;
                        """,
                        (lat, lon),
                    )
                    near = cur.fetchone()
                    ele = int(near[0]) if near else 0

        # Dopasowanie do węzła w głównym grafie (KD-Tree) + detekcja pozaszlaku
        off_trail_warning = None
        if loc_id in self.largest_cc:
            graph_node = loc_id
        elif self.kdtree is not None:
            _, idx = self.kdtree.query([lat, lon])
            graph_node = self.spatial_node_ids[idx]
            node_lat, node_lon = self.kdtree.data[idx]
            dist_m = self._approx_distance_m(lat, lon, float(node_lat), float(node_lon))

            if dist_m > OFF_TRAIL_THRESHOLD_M and loc_type in ("Peak", "Saddle"):
                readable_node = self.node_names.get(graph_node, str(graph_node))
                with self._get_db_connection() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            SELECT location_id, location_name, latitude, longitude
                            FROM dwh.dim_location
                            WHERE location_type IN ('Saddle', 'Shelter', 'Peak', 'Lake', 'Parking')
                              AND location_id <> %s
                              AND latitude IS NOT NULL AND longitude IS NOT NULL
                            ORDER BY POWER(latitude - %s, 2) + POWER(longitude - %s, 2) ASC
                            LIMIT 15;
                            """,
                            (loc_id, lat, lon),
                        )
                        candidates = cur.fetchall()

                # 1. Priorytet: najbliższy nazwany punkt leżący BEZPOŚREDNIO w grafie
                found_direct = False
                for cand_id, cand_name, cand_lat, cand_lon in candidates:
                    if cand_id in self.largest_cc:
                        readable_node = cand_name
                        graph_node = cand_id
                        found_direct = True
                        break

                # 2. Fallback: punkt w promieniu <= 30 m od szlaku
                if not found_direct:
                    for cand_id, cand_name, cand_lat, cand_lon in candidates:
                        _, c_idx = self.kdtree.query([cand_lat, cand_lon])
                        c_node_lat, c_node_lon = self.kdtree.data[c_idx]
                        c_dist = self._approx_distance_m(cand_lat, cand_lon, float(c_node_lat), float(c_node_lon))
                        if c_dist <= 30:
                            readable_node = cand_name
                            graph_node = self.spatial_node_ids[c_idx]
                            break

                off_trail_warning = (
                    f"Punkt '{loc_name}' ({ele} m n.p.m.) znajduje się POZA oficjalną siecią "
                    f"znakowanych szlaków turystycznych (ok. {dist_m} m w linii prostej od szlaku). "
                    f"Zamiast na sam szczyt, wyznaczono legalne dojście wyłącznie do najbliższego "
                    f"nazwanego punktu na szlaku: '{readable_node}'."
                )
        else:
            graph_node = loc_id

        return graph_node, ele, off_trail_warning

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
5. Jeśli w kontekście pojawi się [UWAGA POZASZLAK], WYRAŹNIE ostrzeż już na samym początku odpowiedzi, że cel leży POZA oficjalną siecią znakowanych szlaków turystycznych (w TPN obowiązuje zakaz schodzenia ze szlaków poza wyznaczonymi rejonami taternickimi wymagającymi rejestracji, umiejętności i sprzętu wspinaczkowego; w TANAP wejście pozaszlakowe jest legalne wyłącznie z uprawnionym przewodnikiem UIAGM/IVBV lub jako zrzeszony taternik). System NIE wyznacza nielegalnych tras pozaszlakowych – podkreśl, że ewentualna wyznaczona trasa doprowadza WYŁĄCZNIE do najbliższego legalnego punktu na szlaku.
6. Jeśli użytkownik planuje coś niezgodnego z regulaminem (np. wyjście przed świtem, marsz po zmroku, wejście na szlak w okresie zamknięcia lub poza szlak), nie odmawiaj odpowiedzi, ale wyraźnie ostrzeż i wskaż konsekwencje (ryzyko mandatu od straży parku, zagrożenie dla przyrody, a na Słowacji także ryzyko odmowy wypłaty ubezpieczenia i pełnych kosztów akcji HZS).
7. Formatuj tekst w czystym Markdownie – NIE używaj składni LaTeX (np. $\\rightarrow$), zamiast tego używaj zwykłego znaku strzałki →.
8. Pisz konkretnie, rzeczowo i po polsku."""

        if len(raw_points) == 1:
            target = raw_points[0]
            _, _, off_trail_warning = self._resolve_location(target)
            live_conditions = self._get_live_conditions(target)

            off_trail_block = (
                f"[UWAGA POZASZLAK: {off_trail_warning}]\n\n"
                if off_trail_warning
                else ""
            )
            if off_trail_warning:
                print(f"   [KROK 2: POZASZLAK] {off_trail_warning}")

            system_prompt = f"""{common_rules}

KONTEKST DWH DLA PUNKTU {target}:
{off_trail_block}{live_conditions}
"""
            response_obj = self.llm.invoke(
                [SystemMessage(content=system_prompt), HumanMessage(content=user_query)]
            )
            return self._extract_llm_text(response_obj)

        graph_nodes = []
        elevations = []
        off_trail_warnings = []
        for p in raw_points:
            node, ele, off_trail_warn = self._resolve_location(p)
            if not node:
                return f"Nie potrafię odnaleźć na mapie punktu: '{p}'."
            graph_nodes.append(node)
            elevations.append(ele)
            if off_trail_warn:
                off_trail_warnings.append(off_trail_warn)

        print(f"   [KROK 2: GRAF] Dopasowano węzły: {graph_nodes}")
        print(f"   [KROK 2: WYSOKOŚCI] {list(zip(raw_points, elevations))}")
        if off_trail_warnings:
            print(f"   [KROK 2: POZASZLAK] {off_trail_warnings}")

        raw_points, graph_nodes, elevations, opt_note = self._optimize_waypoint_order(
            raw_points, graph_nodes, elevations
        )
        if opt_note:
            print(f"   [KROK 2: OPTYMALIZACJA] {opt_note}")
            
        total_dist_m = 0.0
        total_time_min = 0.0
        total_descent_m = 0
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
                leg_path = nx.shortest_path(self.G, source=u_node, target=v_node, weight="dist")
            except nx.NetworkXNoPath:
                return f"Nie istnieje bezpieczne połączenie szlakiem na odcinku: {u_raw} → {v_raw}."
            except nx.NodeNotFound as e:
                return f"BŁĄD GRAFU: Punkt ({e}) nie ma połączenia z główną siecią szlaków."

            undirected_len = nx.shortest_path_length(
                self.G.to_undirected(as_view=True), source=u_node, target=v_node
            )
            detour_note = ""
            if (len(leg_path) - 1) > undirected_len * 1.35:
                detour_note = (
                    f" [UWAGA TOPOLOGICZNA: Bezpośrednie przejście {u_raw} → {v_raw} jest ZABLOKOWANE "
                    f"(szlak jednokierunkowy pod prąd). Wyznaczono legalny objazd dookoła!]"
                )

            leg_dist_m = 0.0
            leg_time_min = 0.0

            diff_multiplier = {
                1: 1.0,
                2: 1.05,
                3: 1.15,
                4: 1.3,
                5: 1.5,
                6: 1.8,  
                7: 2.4,
                8: 3.2,   
                9: 4.8,   
            }

            for i in range(len(leg_path) - 1):
                a, b = leg_path[i], leg_path[i + 1]
                edge = self.G.get_edge_data(a, b) or {}

                raw_diff = int(edge.get("diff", 1))
                max_diff = max(max_diff, min(5, raw_diff))
                leg_dist_m += float(edge.get("dist", 0.0))
                leg_time_min += float(edge.get("time", 0.0)) * diff_multiplier.get(raw_diff, 1.0)

                node_label = self.node_names.get(a, "")
                if (
                    node_label
                    and not node_label.startswith(("Węzeł szlaku", "Skrzyżowanie", "Punkt nawigacyjny"))
                    and node_label not in named_waypoints
                ):
                    named_waypoints.append(node_label)

            leg_ascent = 0
            leg_descent = 0
            last_ele = u_ele if u_ele > 0 else None

            for node_id in leg_path:
                cur_ele = self.node_elevations.get(node_id, 0)
                if cur_ele > 0:
                    if last_ele is not None:
                        delta = cur_ele - last_ele
                        if delta > 0:
                            leg_ascent += delta
                        elif delta < 0:
                            leg_descent += abs(delta)
                    last_ele = cur_ele

            if v_ele > 0 and last_ele is not None:
                delta = v_ele - last_ele
                if delta > 0:
                    leg_ascent += delta
                elif delta < 0:
                    leg_descent += abs(delta)

            leg_time_min += (leg_ascent / 100.0) * 10.0 + (leg_descent / 100.0) * 3.0

            total_dist_m += leg_dist_m
            total_time_min += leg_time_min
            total_ascent_m += leg_ascent
            total_descent_m += leg_descent
            leg_summaries.append(
                f"  * {u_raw} → {v_raw}: {leg_dist_m / 1000:.2f} km, ok. {int(round(leg_time_min))} min"
                + (f", podejście +{leg_ascent} m" if leg_ascent > 0 else "")
                + (f", zejście -{leg_descent} m" if leg_descent > 0 else "")
                + detour_note
            )

        hours = int(total_time_min // 60)
        mins = int(round(total_time_min % 60))
        live_conditions = self._get_live_conditions(raw_points[-1])

        off_trail_section = ""
        if off_trail_warnings:
            off_trail_section = (
                "UWAGI O POZASZLAKACH (KRYTYCZNE):\n"
                + "\n".join(f"- [UWAGA POZASZLAK] {w}" for w in off_trail_warnings)
                + "\n\n"
            )
            
        opt_section = f"{opt_note}\n\n" if opt_note else ""
        full_context = (
            f"{off_trail_section}"
            f"{opt_section}"
            f"PARAMETRY TRASY (WYLICZONE Z GRAFU DWH – WYŁĄCZNIE PO ZNAKOWANYCH SZLAKACH):\n"
            f"- Pełna trasa: {' → '.join(raw_points)}\n"
            f"- Odcinki:\n" + "\n".join(leg_summaries) + "\n"
            f"- Łączny dystans: {total_dist_m / 1000:.2f} km ({int(total_dist_m)} m)\n"
            f"- Łączne podejścia: +{total_ascent_m} m | Łączne zejścia: -{total_descent_m} m\n"
            f"- Łączny szacowany czas przejścia: {hours} godz. {mins} min ({int(round(total_time_min))} min)\n"
            f"- Maksymalna trudność na trasie: {max_diff}/5\n"
            f"- Kluczowe punkty na trasie: {', '.join(named_waypoints[:15]) if named_waypoints else 'Brak dodatkowych'}\n\n"
            f"{live_conditions}"
        )

        system_prompt = f"""{common_rules}

DODATKOWE ZASADY DLA TRASY:
- Podaj dokładnie wyliczony dystans, podział na odcinki i łączny czas przejścia z kontekstu.
- Jeśli punkt startowy i końcowy są różne (trasa nie jest pętlą), wyraźnie zaznacz, że podany czas i dystans dotyczą przejścia wyłącznie w jedną stronę, i przypomnij o konieczności doliczenia czasu na bezpieczny powrót przed zmrokiem.
- Jeśli przy którymś odcinku w kontekście pojawi się [UWAGA TOPOLOGICZNA], wyraźnie ostrzeż na samym początku odpowiedzi, że bezpośrednie przejście jest zakazane pod prąd (szlak jednokierunkowy), a podane parametry dotyczą legalnego objazdu.
- Jeśli w kontekście pojawi się [UWAGA POZASZLAK], wyraźnie zaznacz na samym początku odpowiedzi, że podane parametry dotyczą wyłącznie legalnego dojścia do najbliższego punktu na znakowanym szlaku, a nie wejścia na sam pozaszlakowy wierzchołek.

KONTEKST DWH:
{full_context}
"""

        response_obj = self.llm.invoke(
            [SystemMessage(content=system_prompt), HumanMessage(content=user_query)]
        )
        return self._extract_llm_text(response_obj)


if __name__ == "__main__":
    console = Console()
    load_dotenv()

    api_key = os.getenv("GOOGLE_API_KEY")
    if not api_key:
        console.print("[bold red]❌ Brak klucza GOOGLE_API_KEY w pliku .env[/bold red]")
        sys.exit(1)

    console.clear()
    console.print(
        Panel.fit(
            "[bold cyan]🏔️  ASYSTENT TATRZAŃSKI[/bold cyan] [dim](DWH + NetworkX + LLM)[/dim]\n"
            "Wpisz pytanie o trasę, pogodę lub warunki w Tatrach.\n"
            "[dim]Komendy: 'clear' (wyczyść ekran) | 'exit', 'q' lub Ctrl+C (zakończ)[/dim]",
            border_style="cyan",
            padding=(1, 2),
        )
    )

    with console.status(
        "[bold green]Ładowanie grafu szlaków i połączenia z hurtownią...",
        spinner="dots",
    ):
        agent = TatraGraphAgent(api_key=api_key)

    console.print("[bold green]✓ System gotowy.[/bold green]\n")

    while True:
        try:
            user_query = console.input(
                "[bold yellow]🧭 Twoje pytanie: [/bold yellow]"
            ).strip()
        except (KeyboardInterrupt, EOFError):
            console.print("\n[dim]👋 Do zobaczenia na szlaku![/dim]")
            break

        if not user_query:
            continue

        if user_query.lower() in ("exit", "quit", "q", "wyjdz", "koniec"):
            console.print("[dim]👋 Do zobaczenia na szlaku![/dim]")
            break

        if user_query.lower() in ("clear", "cls"):
            console.clear()
            continue

        try:
            with console.status(
                "[bold cyan]Analizuję trasę, pogodę i komunikaty TOPR/TPN...",
                spinner="dots",
            ):
                response = agent.chat(user_query)

            console.print(
                Panel(
                    Markdown(response),
                    title="[bold cyan]🏔️ Odpowiedź asystenta[/bold cyan]",
                    title_align="left",
                    border_style="blue",
                    padding=(1, 2),
                )
            )
            console.print()
        except Exception as e:
            console.print(
                Panel(
                    f"[bold red]{e}[/bold red]",
                    title="[bold red]❌ Błąd przetwarzania[/bold red]",
                    border_style="red",
                )
            )
