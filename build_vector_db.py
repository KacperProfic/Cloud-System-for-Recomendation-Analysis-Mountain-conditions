import psycopg2
import chromadb
from chromadb.utils import embedding_functions
import os
from dotenv import load_dotenv

load_dotenv()

DB_CONFIG = {
    "dbname": os.getenv("DB_NAME"),
    "user": os.getenv("DB_USER"),
    "password": os.getenv("DB_PASS"),
    "host": os.getenv("DB_HOST"),
    "port": os.getenv("DB_PORT")
}

def main():
    print("🚀 Krok 1: Pobieranie wiedzy z hurtowni DWH...")
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()

    cur.execute("""
        SELECT start_point, end_point, final_rag_chunk 
        FROM dwh.v_rag_context_enriched
        WHERE final_rag_chunk IS NOT NULL;
    """)
    rows = cur.fetchall()
    conn.close()

    print(f"✅ Pobrano {len(rows)} gotowych fragmentów kontekstu (chunks).")

    print("🧠 Krok 2: Inicjalizacja bazy wektorowej ChromaDB...")
    client = chromadb.PersistentClient(path="./tatra_db")
    
    ef = embedding_functions.SentenceTransformerEmbeddingFunction(model_name="all-MiniLM-L6-v2")

    try: 
        client.delete_collection(name="tatra_knowledge_base")
    except: 
        pass

    collection = client.create_collection(name="tatra_knowledge_base", embedding_function=ef)

    print("⏳ Krok 3: Wektoryzacja danych (to może potrwać od kilku do kilkunastu sekund)...")
    
    documents = []
    metadatas = []
    ids = []

    for idx, row in enumerate(rows):
        start_point = row[0]
        end_point = row[1]
        chunk_text = row[2]
        
        documents.append(chunk_text)
        metadatas.append({
            "start_point": start_point, 
            "end_point": end_point,
            "source_type": "trail_network"
        })
        ids.append(f"chunk_{idx}")

    collection.add(
        documents=documents,
        metadatas=metadatas,
        ids=ids
    )

    print(f"🎉 SUKCES! Zapisano {collection.count()} wektorów w bazie ChromaDB. Wiedza modelu jest gotowa.")

if __name__ == "__main__":
    main()