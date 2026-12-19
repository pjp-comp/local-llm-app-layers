"""Shared settings for every stage of HelpDesk Buddy.

Override any value with an environment variable, e.g.:
    CHAT_MODEL=llama3.2:3b python app/stage1_api_call.py
"""
import os

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")

CHAT_MODEL = os.getenv("CHAT_MODEL", "llama3.1:8b")      # main model (tools-capable)
SMALL_MODEL = os.getenv("SMALL_MODEL", "llama3.2:3b")    # router / guard judge (stage 6-7)
TINY_MODEL = os.getenv("TINY_MODEL", "qwen3:1.7b")       # classifier (stage 7)
EMBED_MODEL = os.getenv("EMBED_MODEL", "nomic-embed-text")  # RAG + semantic cache (stage 3, 7)

REQUIRED_MODELS = [CHAT_MODEL, SMALL_MODEL, TINY_MODEL, EMBED_MODEL]

# Default generation options (layer 1). num_ctx is set explicitly on purpose:
# the server default depends on Ollama version/hardware (see docs/01-api-call).
# Use the SAME num_ctx for every call to a model: Ollama reloads the model when num_ctx
# changes (measured in stage 7: 1-3.4 s load_duration on every switch, prefix cache lost).
NUM_CTX = 8192
CHAT_OPTIONS = {"temperature": 0.3, "num_ctx": NUM_CTX, "num_predict": 512}

REQUEST_TIMEOUT_S = 180
