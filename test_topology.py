import itertools
import networkx as nx
import re
from app import TatraGraphAgent

def extract_metrics(chunk):
    dist_match = re.search(r'Dystans:\s*(\d+)\s*m', chunk)
    time_up_match = re.search(r'Czas wejścia:\s*(\d+)\s*min', chunk)
    
    dist = int(dist_match.group(1)) if dist_match else 0
    time_up = int(time_up_match.group(1)) if time_up_match else 0
    return dist, time_up

def run_mass_tests():
    print("🚀 Inicjalizacja środowiska testowego DWH...")
    asystent = TatraGraphAgent(api_key="TEST_MODE")
    G = asystent.G
    
    print("\n" + "="*50)
    print("1. GLOBALNA SPÓJNOŚĆ GRAFU (KONTYNENTY)")
    print("="*50)
    komponenty = list(nx.weakly_connected_components(G))
    komponenty.sort(key=len, reverse=True)
    
    print(f"Liczba wszystkich wysp: {len(komponenty)}")
    print("Top 5 największych połączonych obszarów:")
    for i in range(min(5, len(komponenty))):
        wyspa = komponenty[i]
        print(f" - Kontynent {i}: {len(wyspa)} węzłów (Przykłady: {list(wyspa)[:4]})")

    print("\n" + "="*50)
    print("2. MACIERZ OSIĄGALNOŚCI (REACHABILITY MATRIX)")
    print("="*50)
    
    punkty = [
        "Morskie Oko (Ścieżka do Morskiego Oka)", 
        "Iwaniacka Przełęcz - Hala Ornak", 
        "Giewont", 
        "Kasprowy Wierch", 
        "Świnica", 
        "Zawrat", 
        "Kozi Wierch",
        "Rysy",
        "Polana Chochołowska - kaplica św. Jana Chrzciciela - Polana Chochołowska"
    ]
    
    wezly = {p: asystent._get_node_from_dwh(p) for p in punkty}
    sukcesy, bledy, anomalie = 0, 0, 0
    
    pary = list(itertools.combinations(punkty, 2))
    print(f"Przygotowano {len(pary)} unikalnych tras do weryfikacji.\n")
    
    for start_name, end_name in pary:
        start_node = wezly[start_name]
        end_node = wezly[end_name]
        
        if not start_node or not end_node:
            print(f"❌ BRAK W BAZIE: {start_name} lub {end_name}")
            bledy += 1
            continue
            
        try:
            path = nx.shortest_path(G, start_node, end_node)
            
            total_dist_m = 0
            total_time_min = 0
            
            for i in range(len(path)-1):
                u, v = path[i], path[i+1]
                chunk = G[u][v].get('text', '')
                dist, time = extract_metrics(chunk)
                total_dist_m += dist
                total_time_min += time
                
            predkosc_kmh = (total_dist_m / 1000) / (total_time_min / 60) if total_time_min > 0 else 0
            
            if predkosc_kmh > 7.0 or predkosc_kmh < 1.0:
                print(f"⚠️ ANOMALIA METRYK [{start_name} -> {end_name}]: Dystans {total_dist_m}m w {total_time_min}min (Śr. prędkość: {predkosc_kmh:.1f} km/h)")
                anomalie += 1
            else:
                sukcesy += 1
                
        except nx.NetworkXNoPath:
            print(f"❌ DZIURA TOPOLOGICZNA: Brak przejścia z {start_name} do {end_name}")
            bledy += 1
        except nx.NodeNotFound as e:
            print(f"⚠️ BŁĄD WĘZŁA [{start_name} -> {end_name}]: {e}")
            bledy += 1
            
    print("\n" + "="*50)
    print("PODSUMOWANIE TESTÓW:")
    print(f"✅ Udane trasy: {sukcesy}")
    print(f"❌ Błędy topologii (dziury): {bledy}")
    print(f"⚠️ Anomalie metryk (złe czasy): {anomalie}")
    print("="*50)

if __name__ == "__main__":
    run_mass_tests()