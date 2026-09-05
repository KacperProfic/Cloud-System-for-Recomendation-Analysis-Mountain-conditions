import os
import psycopg2
import networkx as nx
import difflib
import pandas as pd
from scipy.spatial import KDTree
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_core.messages import SystemMessage, HumanMessage
from dotenv import load_dotenv

load_dotenv()

DB_CONFIG = {
    "dbname": os.getenv("DB_NAME"),
    "user": os.getenv("DB_USER"),
    "password": os.getenv("DB_PASS"),
    "host": os.getenv("DB_HOST"),
    "port": os.getenv("DB_PORT")
}

class TatraGraphAgent:
    def __init__(self, api_key):
        os.environ["GOOGLE_API_KEY"] = api_key
        self.llm = ChatGoogleGenerativeAI(model="gemini-3.6-flash")
        
        self.G = nx.DiGraph() 
        self._load_graph_from_dwh()
        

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
        print("🌍 Budowanie przestrzennego indeksu POI (KD-Tree)...")
        conn = psycopg2.connect(**DB_CONFIG)
        cur = conn.cursor()
        
        cur.execute("SELECT location_name, latitude, longitude FROM dwh.v_spatial_locations_unique")
        rows = cur.fetchall()
        
        self.all_locations = {row[0]: {'latitude': row[1], 'longitude': row[2]} for row in rows}
        
        cur.close()
        conn.close()
        
        self.graph_nodes_coords = []
        self.valid_graph_nodes = []
        
        for node in self.all_nodes:
            if node in self.all_locations:
                coords = self.all_locations[node]
                self.graph_nodes_coords.append((coords['latitude'], coords['longitude']))
                self.valid_graph_nodes.append(node)
                
        self.kdtree = KDTree(self.graph_nodes_coords)
        print("✅ Indeks przestrzenny zbudowany (czysty psycopg2).")

    def _extract_locations(self, user_query):
        prompt = f"""
        Z poniższego pytania wyciągnij punkt początkowy i końcowy wycieczki. 
        KRYTYCZNE: Używaj zawsze MIANOWNIKA i oficjalnych nazw (np. "Dolina Pięciu Stawów", "Zawrat", "Kozi Wierch").
        Zwróć wynik DOKŁADNIE w formacie: START | META
        Jeśli brakuje któregoś z punktów, wpisz słowo 'Brak'.
        Pytanie: {user_query}
        """
        response_obj = self.llm.invoke([HumanMessage(content=prompt)])
        raw_content = response_obj.content
        
        if isinstance(raw_content, list):
            text_content = raw_content[0].get('text', '') if isinstance(raw_content[0], dict) else str(raw_content[0])
        else:
            text_content = str(raw_content)
            
        parts = text_content.split('|')
        return (parts[0].strip(), parts[1].strip()) if len(parts) >= 2 else (None, None)

    def _get_node_from_dwh(self, search_term):
        if not search_term or search_term.lower() == 'brak': 
            return None
            
        conn = psycopg2.connect(**DB_CONFIG)
        cur = conn.cursor()
        
        
        elastic_term = search_term.strip().replace(" ", "%")
        search_pattern = f"%{elastic_term}%"
        
        query = """
            SELECT location_name 
            FROM dwh.dim_location 
            WHERE location_name NOT ILIKE 'Skrzyżowanie%%'
              AND location_name ILIKE %s
            ORDER BY LENGTH(location_name) ASC
            LIMIT 1;
        """
        cur.execute(query, (search_pattern,))
        result = cur.fetchone()
        
        cur.close()
        conn.close()
        
        return result[0] if result else None

    def chat(self, user_query):
        print(f"\n🤖 Analizuję zapytanie: '{user_query}'...")
        start_raw, end_raw = self._extract_locations(user_query)
        
        print(f"   [KROK 1: LLM] Rozpoznano START: '{start_raw}', META: '{end_raw}'")

        if not start_raw or not end_raw or start_raw == 'Brak' or end_raw == 'Brak':
            return "Proszę, podaj wyraźnie punkt początkowy i końcowy wycieczki."

        start_node = self._get_node_from_dwh(start_raw)
        end_node = self._get_node_from_dwh(end_raw)
        
        print(f"   [KROK 2: GRAF] Dopasowano START: '{start_node}', META: '{end_node}'")

        if not start_node or not end_node:
            return f"Nie potrafię odnaleźć punktów na mapie. Zrozumiałem start jako: '{start_raw}', meta: '{end_raw}'."
            
        if start_node == end_node:
            return "BŁĄD TOPOLOGII: Punkt startowy i końcowy po dopasowaniu do mapy są identyczne. Algorytm nie może wyznaczyć trasy."

        try:
            path = nx.shortest_path(self.G, source=start_node, target=end_node)
            print(f"✅ Wyznaczono topologię: {len(path)-1} krawędzi.")
        except nx.NetworkXNoPath:
            return "Nie istnieje fizyczne, bezpieczne połączenie szlakiem między tymi punktami (lub prowadzisz trasę pod prąd szlaku jednokierunkowego)."
        except nx.NodeNotFound as e:
            return f"BŁĄD GRAFU: Jeden z punktów ({e}) istnieje na mapie, ale nie ma fizycznego połączenia z główną siecią szlaków."

        context_chunks = []
        for i in range(len(path) - 1):
            edge_data = self.G.get_edge_data(path[i], path[i+1])
            context_chunks.append(f"- {edge_data['text']}")
            
        full_context = "\n".join(context_chunks)
        
        system_prompt = f"""Jesteś wirtualnym przewodnikiem po Tatrach.
        Otrzymujesz pytanie oraz BEZPOŚREDNI, CIĄGŁY KONTEKST opisujący trasę krok po kroku.
        
        TWOJE ŻELAZNE ZASADY (KRYTYCZNE):
        1. Opieraj się WYŁĄCZNIE na dostarczonym KONTEKŚCIE TRASY. Nie wolno Ci zmyślać czasów ani dystansów.
        2. Zsumuj czas wejścia wszystkich wymienionych odcinków (jeśli idziemy pod górę) lub zejścia (jeśli trasa prowadzi w dół) i podaj sumaryczny łączny czas wycieczki.
        3. Przekaż turyście sumę dystansu do pokonania w metrach lub kilometrach.
        4. Opowiedz o trasie naturalnie. Unikaj wymieniania każdego technicznego "Skrzyżowania (ID: X)" – wymień tylko kluczowe punkty, kolory szlaków i ewentualne ostrzeżenia o szlakach jednokierunkowych.
        
        KONTEKST TRASY:
        {full_context}
        """
        
        response_obj = self.llm.invoke([SystemMessage(content=system_prompt), HumanMessage(content=user_query)])
        raw_content = response_obj.content
        
        if isinstance(raw_content, list):
            final_text = raw_content[0].get('text', '') if isinstance(raw_content[0], dict) else str(raw_content[0])
        else:
            final_text = str(raw_content)
            
        return final_text

if __name__ == "__main__":
    import os
    
    API_KEY = os.getenv("GOOGLE_API_KEY")
    if not API_KEY:
        print("❌ BŁĄD: Brak klucza GOOGLE_API_KEY. Ustaw zmienną środowiskową.")
        exit(1)
        
    asystent = TatraGraphAgent(api_key=API_KEY)
    
    print("\n" + "="*80)
    print("ODPOWIEDŹ AGENTA (DWH -> PostGIS -> NetworkX -> LLM):")
    print("="*80 + "\n")
    
    pytanie = "Chcę iść z Doliny Pięciu Stawów na Zawrat, a potem dalej na Kozi Wierch. Jak to wygląda czasowo i czy to bezpieczne?"
    
    odpowiedz = asystent.chat(pytanie)
    print(odpowiedz)
    
    print("\n" + "="*80)