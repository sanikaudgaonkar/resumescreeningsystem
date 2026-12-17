import os
from dotenv import load_dotenv

load_dotenv()

class Settings:
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    GEMINI_TIMEOUT: float = float(os.getenv("GEMINI_TIMEOUT", "45"))  # seconds per Gemini call
    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-3.6-flash")
    DATABASE_URL: str = os.getenv("DATABASE_URL", "sqlite:///./resume_screening.db")
    CHROMA_PERSIST_DIR: str = os.getenv("CHROMA_PERSIST_DIR", "./chroma_data")
    UPLOAD_DIR: str = os.getenv("UPLOAD_DIR", "./uploads")
    EMBEDDING_MODEL: str = "BAAI/bge-small-en-v1.5"
    RERANKER_MODEL: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"

settings = Settings()

# Silences ChromaDB's harmless "Failed to send telemetry event" warnings
os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
