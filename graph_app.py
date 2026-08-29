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
        self.llm = ChatGoogleGenerativeAI(model="gemini-2.5-flash", temperature=0.1)
        
        self.G = nx.Graph()
        self._load_graph_from_dwh()
        self._build_spatial_index()

    def _load_graph_from_dwh(self):
        print("⚙️ Budowanie logicznego grafu Tatr w pamięci...")
        conn = psycopg2.connect(**DB_CONFIG)
        cur = conn.cursor()
        
        cur.execute("""
            SELECT start_point, end_point, final_rag_chunk 
            FROM dwh.v_rag_context_enriched 
            WHERE final_rag_chunk IS NOT NULL;
        """)
        rows = cur.fetchall()
        
        for row in rows:
            self.G.add_edge(row[0], row[1], text=row[2])
            
        conn.close()
        
        
        komponenty = list(nx.connected_components(self.G))
        self.largest_cc = max(komponenty, key=len)
        
      
        self.all_nodes = list(self.largest_cc)
        
        print(f"✅ Graf gotowy! Załadowano {self.G.number_of_edges()} krawędzi.")
        print(f"🏔️ Główna sieć (Giant Component) zawiera {len(self.all_nodes)} skrzyżowań. Odcięto {len(komponenty)-1} ślepych, uszkodzonych wysp.")

    def _build_spatial_index(self):
        print("🌍 Budowanie przestrzennego indeksu POI (KD-Tree)...")
        conn = psycopg2.connect(**DB_CONFIG)
        
        query = "SELECT location_name, latitude, longitude FROM dwh.v_spatial_locations_unique"
        df = pd.read_sql(query, conn)
        conn.close()
        
        self.all_locations = df.set_index('location_name')[['latitude', 'longitude']].to_dict('index')
        
        self.graph_nodes_coords = []
        self.valid_graph_nodes = []
        
        for node in self.all_nodes:
            if node in self.all_locations:
                coords = self.all_locations[node]
                self.graph_nodes_coords.append((coords['latitude'], coords['longitude']))
                self.valid_graph_nodes.append(node)
                
        self.kdtree = KDTree(self.graph_nodes_coords)
        print("✅ Indeks gotowy. Algorytm odporny na ślepe drogi!")

    def _extract_locations(self, user_query):
        prompt = f"""
        Z poniższego pytania wyciągnij punkt początkowy i końcowy wycieczki. 
        Zwróć wynik DOKŁADNIE w formacie: START | META
        Jeśli brakuje któregoś z punktów, wpisz słowo 'Brak'.
        Pytanie: {user_query}
        """
        response = self.llm.invoke([HumanMessage(content=prompt)]).content
        parts = response.split('|')
        return (parts[0].strip(), parts[1].strip()) if len(parts) == 2 else (None, None)

    def _fuzzy_match_node(self, node_name):
        if not node_name or node_name.lower() == 'brak': return None
        search_term = node_name.lower().strip()

        for node in self.all_nodes:
            if search_term in node.lower(): return node

        poi_match = None
        for loc_name in self.all_locations.keys():
            if search_term in loc_name.lower():
                poi_match = loc_name
                break
                
        if poi_match:
            coords = self.all_locations[poi_match]
            dist, idx = self.kdtree.query((coords['latitude'], coords['longitude']))
            nearest_graph_node = self.valid_graph_nodes[idx]
            print(f"📍 Zmapowano przestrzenie: POI '{poi_match}' -> węzeł z Głównej Sieci: '{nearest_graph_node}'")
            return nearest_graph_node

        matches = difflib.get_close_matches(search_term, [n.lower() for n in self.all_nodes], n=1, cutoff=0.5)
        if matches:
            for node in self.all_nodes:
                if node.lower() == matches[0]: return node
        return None

    def chat(self, user_query):
        print(f"\n🤖 Analizuję zapytanie: '{user_query}'...")
        start_raw, end_raw = self._extract_locations(user_query)
        
        if not start_raw or not end_raw or start_raw == 'Brak' or end_raw == 'Brak':
            return "Proszę, podaj wyraźnie punkt początkowy i końcowy wycieczki."

        start_node = self._fuzzy_match_node(start_raw)
        end_node = self._fuzzy_match_node(end_raw)
        
        if not start_node or not end_node:
            return "Nie potrafię odnaleźć jednego z tych punktów w mojej bazie."

        try:
            path = nx.shortest_path(self.G, source=start_node, target=end_node)
            print(f"✅ Znalazłem trasę! Składa się z {len(path)-1} mikro-odcinków.")
        except nx.NetworkXNoPath:
            return "Nie istnieje fizyczne połączenie szlakiem między tymi punktami."

        context_chunks = []
        for i in range(len(path) - 1):
            edge_data = self.G.get_edge_data(path[i], path[i+1])
            context_chunks.append(f"- {edge_data['text']}")
            
        full_context = "\n".join(context_chunks)
        
        system_prompt = f"""Jesteś wirtualnym, profesjonalnym przewodnikiem po Tatrach.
        Otrzymujesz pytanie oraz BEZPOŚREDNI, CIĄGŁY KONTEKST opisujący trasę krok po kroku.
        
        TWOJE ŻELAZNE ZASADY (KRYTYCZNE):
        1. Opieraj się WYŁĄCZNIE na dostarczonym KONTEKŚCIE TRASY. Jeśli KONTEKST TRASY jest pusty, NIE WOLNO Ci zmyślać tras, czasu ani szlaków na podstawie własnej wiedzy.
        2. Zsumuj czas przejścia wszystkich wymienionych odcinków i podaj sumaryczny łączny czas.
        3. Jeśli na początku trasy pojawia się UWAGA o parkingu, ZAWSZE wspomnij o tym na starcie.
        4. Opowiedz o trasie płynnie, formując odpowiedź w przyjazny dla turysty sposób. Skróć opis skrzyżowań.
        
        KONTEKST TRASY:
        {full_context}
        """
        
        response = self.llm.invoke([SystemMessage(content=system_prompt), HumanMessage(content=user_query)])
        return response.content

if __name__ == "__main__":
    API_KEY = os.getenv("GOOGLE_API_KEY")    
    asystent = TatraGraphAgent(api_key=API_KEY)
    
    pytanie = "Chcę iść z Palenicy Białczańskiej do Wodogrzmotów Mickiewicza. Czy są wolne miejsca na parkingu i ile zajmie mi droga?"
    
    print("\n" + "="*60)
    print("ODPOWIEDŹ AGENTA GRAFOWEGO (NetworkX + KD-Tree + LLM):")
    print("="*60)
    print(asystent.chat(pytanie))
    print("="*60)