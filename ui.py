import os
import folium
import streamlit as st
from dotenv import load_dotenv
from streamlit_folium import st_folium

from app import TatraGraphAgent

load_dotenv()

st.set_page_config(
    page_title="Asystent Tatrzański AI",
    page_icon="🏔️",
    layout="wide",
)

@st.cache_resource(show_spinner="Ładowanie grafu szlaków i indeksu KD-Tree...")
def load_agent():
    api_key = os.getenv("GOOGLE_API_KEY")
    if not api_key:
        st.error("Brak klucza GOOGLE_API_KEY w pliku .env")
        st.stop()
    return TatraGraphAgent(api_key=api_key)

agent = load_agent()

st.title("🏔️ Asystent Tatrzański (DWH + NetworkX + LLM)")
st.caption("System wspomagania decyzji dla turystów w Tatrach z wizualizacją tras na mapie topograficznej.")

if "messages" not in st.session_state:
    st.session_state.messages = []
if "last_map_data" not in st.session_state:
    st.session_state.last_map_data = {"route_coords": [], "markers": []}

col_chat, col_map = st.columns([1.15, 1], gap="large")

with col_chat:
    st.subheader("💬 Czat z asystentem")

    for msg in st.session_state.messages:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])

    user_query = st.chat_input("Zapytaj o trasę, pogodę lub warunki (np. Morskie Oko -> Rysy)...")
    if user_query:
        st.session_state.messages.append({"role": "user", "content": user_query})
        with st.chat_message("user"):
            st.markdown(user_query)

        with st.chat_message("assistant"):
            with st.spinner("Analizuję graf szlaków, pogodę i komunikaty TOPR/TPN..."):
                result = agent.ask_with_map(user_query)
            st.markdown(result["answer"])

        st.session_state.messages.append({"role": "assistant", "content": result["answer"]})
        st.session_state.last_map_data = {
            "route_coords": result["route_coords"],
            "markers": result["markers"],
        }
        st.rerun()

with col_map:
    st.subheader("🗺️ Mapa wyznaczonej trasy")
    map_data = st.session_state.last_map_data
    route_coords = map_data["route_coords"]
    markers = map_data["markers"]

    # Domyślny środek na Tatry Wysokie (Morskie Oko / Kasprowy)
    center = [49.23, 20.00]
    zoom = 12
    if route_coords:
        center = route_coords[len(route_coords) // 2]
        zoom = 13
    elif markers:
        center = [markers[0]["lat"], markers[0]["lon"]]
        zoom = 13

    m = folium.Map(location=center, zoom_start=zoom, tiles=None)

    # Podkład topograficzny (warstwice i szlaki) + standardowy OSM do przełączania
    folium.TileLayer(
        tiles="https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png",
        attr="Map data: © OpenStreetMap contributors, SRTM | Map style: © OpenTopoMap (CC-BY-SA)",
        name="OpenTopoMap (Topograficzna)",
        max_zoom=17,
    ).add_to(m)
    folium.TileLayer("OpenStreetMap", name="OpenStreetMap").add_to(m)

    # Rysowanie linii trasy
    if len(route_coords) >= 2:
        folium.PolyLine(
            locations=route_coords,
            color="#d90429",
            weight=5,
            opacity=0.85,
            tooltip="Wyznaczona trasa (legalny szlak DWH)",
        ).add_to(m)
        m.fit_bounds(route_coords)

    # Rysowanie markerów (Start, Punkty pośrednie, Meta, Pozaszlak)
    for mk in markers:
        if mk["is_off_trail"]:
            color = "red"
            icon = "exclamation-sign"
            label = f"⚠️ {mk['name']} ({mk['ele']} m) – POZASZLAK (najbliższy punkt szlaku)"
        elif mk["role"] == "start":
            color = "green"
            icon = "play"
            label = f"🟢 START: {mk['name']} ({mk['ele']} m)"
        elif mk["role"] == "end":
            color = "blue"
            icon = "flag"
            label = f"🏁 META: {mk['name']} ({mk['ele']} m)"
        else:
            color = "orange"
            icon = "map-marker"
            label = f"📍 {mk['name']} ({mk['ele']} m)"

        folium.Marker(
            location=[mk["lat"], mk["lon"]],
            popup=label,
            tooltip=label,
            icon=folium.Icon(color=color, icon=icon),
        ).add_to(m)

    folium.LayerControl().add_to(m)
    st_folium(m, width=None, height=620, returned_objects=[])