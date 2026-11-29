import os
import re
import networkx as nx
from dotenv import load_dotenv
from app import TatraGraphAgent

load_dotenv()
API_KEY = os.getenv("GOOGLE_API_KEY")
if not API_KEY:
    print("❌ Brak klucza GOOGLE_API_KEY w .env")
    exit(1)

agent = TatraGraphAgent(api_key=API_KEY)
G = agent.G
G_undirected = G.to_undirected(as_view=True)

ONEWAY_TESTS = [
    ("Orla Perć (całość)", "Zawrat", "Kozi Wierch"),
    ("Orla Perć cz. 1", "Zawrat", "Mały Kozi Wierch"),
    ("Orla Perć cz. 2", "Mały Kozi Wierch", "Kozia Przełęcz"),
    ("Orla Perć cz. 3", "Kozia Przełęcz", "Kozia Przełęcz Wyżnia"),
    ("Orla Perć cz. 4", "Kozia Przełęcz Wyżnia", "Kozi Wierch"),
    ("Kontrola (2-kier.): Orla Perć dalej", "Kozi Wierch", "Zadni Granat"),
]


def get_path_distance_m(graph, u, v):
    """Zwraca (liczba_kroków, dystans_w_metrach) albo (None, None) jeśli brak drogi."""
    try:
        path = nx.shortest_path(graph, source=u, target=v)
    except (nx.NetworkXNoPath, nx.NodeNotFound):
        return None, None

    dist = 0.0
    for i in range(len(path) - 1):
        chunk = graph.get_edge_data(path[i], path[i + 1]).get("text", "")
        m = re.search(r"Dystans:\s*(\d+(?:\.\d+)?)\s*m", chunk)
        if m:
            dist += float(m.group(1))
    return len(path) - 1, round(dist, 1)


print("\n" + "=" * 85)
print("1. TEST KONKRETNYCH ODCINKÓW JEDNOKIERUNKOWYCH (LEGALNY vs POD PRĄD)")
print("=" * 85)

for label, start_name, end_name in ONEWAY_TESTS:
    u = agent._get_node_from_dwh(start_name)
    v = agent._get_node_from_dwh(end_name)

    if not u or not v:
        print(
            f"❓ [{label}] Nie znaleziono węzła w DWH: '{start_name}' -> {u} | '{end_name}' -> {v}"
        )
        continue

    _, dist_undir = get_path_distance_m(G_undirected, u, v)
    steps_fwd, dist_fwd = get_path_distance_m(G, u, v)
    steps_rev, dist_rev = get_path_distance_m(G, v, u)

    # Ocena wyniku
    if dist_fwd is None and dist_rev is not None:
        status = "❌ ODWRÓCONY KIERUNEK (legalny zablokowany!)"
    elif dist_fwd is not None and dist_rev is None:
        status = "✅ OK (twarda blokada pod prąd)"
    elif dist_fwd is not None and dist_rev is not None:
        if dist_fwd > dist_rev * 1.15:
            status = "❌ ODWRÓCONY KIERUNEK (legalny robi objazd!)"
        elif dist_rev > dist_fwd * 1.15:
            status = "✅ OK (pod prąd wymusza objazd)"
        else:
            status = "⚠️ DWUKIERUNKOWY (brak blokady)"
    else:
        status = "❌ BRAK POŁĄCZENIA W OBIE STRONY"

    print(f"\n[{label}] {start_name} -> {end_name}")
    print(f"   Węzły: {u}  -->  {v}")
    print(
        f"   Legalnie (A->B): {dist_fwd} m | Pod prąd (B->A): {dist_rev} m | Nieskierowany: {dist_undir} m"
    )
    print(f"   Status: {status}")


print("\n" + "=" * 85)
print("2. AUDYT WSZYSTKICH KRAWĘDZI JEDNOKIERUNKOWYCH W GRAFIE")
print("=" * 85)

oneway_edges = 0
broken_reverse_edges = 0
by_segment = {}

for u, v, data in G.edges(data=True):
    txt = data.get("text", "")
    if "JEDNOKIERUNKOWY" in txt:
        oneway_edges += 1
        seg_match = re.search(r"Odcinek:\s*([^(|]+)", txt)
        seg_name = seg_match.group(1).strip() if seg_match else "Nieznany"

        has_reverse = G.has_edge(v, u)
        if has_reverse:
            broken_reverse_edges += 1

        if seg_name not in by_segment:
            by_segment[seg_name] = {"total": 0, "with_reverse": 0}
        by_segment[seg_name]["total"] += 1
        if has_reverse:
            by_segment[seg_name]["with_reverse"] += 1

print(f"Łącznie krawędzi jednokierunkowych w grafie: {oneway_edges}")
print(
    f"Krawędzie jednokierunkowe z BŁĘDNĄ krawędzią powrotną (v->u): {broken_reverse_edges}\n"
)

for seg, stats in sorted(by_segment.items(), key=lambda x: x[1]["total"], reverse=True):
    flag = "⚠️" if stats["with_reverse"] > 0 else "✅"
    print(
        f" {flag} {seg}: {stats['total']} krawędzi (powrotnych: {stats['with_reverse']})"
    )
