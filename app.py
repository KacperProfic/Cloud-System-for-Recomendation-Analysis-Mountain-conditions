import os
import chromadb
from chromadb.utils import embedding_functions
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_core.messages import SystemMessage, HumanMessage
from dotenv import load_dotenv

load_dotenv()

class TatraGuideAgent:
    def __init__(self, api_key):
        os.environ["GOOGLE_API_KEY"] = api_key
        self.llm = ChatGoogleGenerativeAI(model="gemini-2.5-flash", temperature=0.1)
        
        self.client = chromadb.PersistentClient(path="./tatra_db")
        self.ef = embedding_functions.SentenceTransformerEmbeddingFunction(model_name="all-MiniLM-L6-v2")
        self.collection = self.client.get_collection(name="tatra_knowledge_base", embedding_function=self.ef)

    def chat(self, user_query):
        print(f"\n🤖 Szukam tras i informacji o parkingach dla zapytania: '{user_query}'...")
        
        results = self.collection.query(
            query_texts=[user_query],
            n_results=5
        )
        
        retrieved_chunks = results['documents'][0]
        if not retrieved_chunks:
            return "Przepraszam, ale nie znalazłem żadnych informacji o tej trasie w mojej bazie."
            
        context = "\n".join(f"- {chunk}" for chunk in retrieved_chunks)
        
        print("\n🔍 Znaleziony surowy kontekst z hurtowni DWH:")
        print(context)
        print("-" * 60)

        system_prompt = f"""Jesteś wirtualnym, profesjonalnym przewodnikiem po Tatrach (TatraGuide).
        Otrzymujesz pytanie od turysty oraz KONTEKST pobrany z bazy danych DWH (zawierający odcinki tras, czasy przejść i dynamiczne alerty z parkingów).
        
        TWOJE ZASADY:
        1. Opieraj się TYLKO i WYŁĄCZNIE na dostarczonym KONTEKŚCIE. Nie używaj wiedzy zewnętrznej do wymyślania szlaków ani czasów przejść.
        2. Odpowiadaj naturalnie, tworząc spójną i przyjazną wypowiedź.
        3. Jeśli w kontekście znajduje się "UWAGA" dotycząca parkingu (zajętość, status), ZAWSZE wspomnij o tym na początku odpowiedzi, aby turysta wiedział, czy ma szansę zaparkować!
        4. Jeśli kontekst podaje czasy kilku odcinków, zsumuj je i podaj łączny szacowany czas.
        5. Jeśli kontekst nie zawiera pełnej trasy do celu, poinformuj o tym użytkownika, podając tylko te fragmenty, które znasz.
        
        KONTEKST Z BAZY WEKTOROWEJ:
        {context}
        """
        
        
        messages = [
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_query)
        ]
        
        response = self.llm.invoke(messages)
        return response.content


if __name__ == "__main__":
    
    API_KEY = os.getenv("GOOGLE_API_KEY")
    
    asystent = TatraGuideAgent(api_key=API_KEY)
    
    pytanie = "Chcę iść z Palenicy Białczańskiej do Wodogrzmotów Mickiewicza. Czy są wolne miejsca na parkingu i ile zajmie mi droga?"
    
    print("\n" + "="*60)
    print("ODPOWIEDŹ AGENTA RAG:")
    print("="*60)
    print(asystent.chat(pytanie))
    print("="*60)