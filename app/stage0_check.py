"""Stage 0: environment check.

Verifies that the Ollama server is reachable and that every model used by
HelpDesk Buddy is installed, and lists the sample handbook documents.

Run:  python app/stage0_check.py
"""
import sys
from pathlib import Path

import requests

from config import OLLAMA_URL, REQUIRED_MODELS

HANDBOOK = Path(__file__).parent / "data" / "handbook"


def main() -> int:
    ok = True

    # 1. Is the server up?  GET /api/version
    try:
        version = requests.get(f"{OLLAMA_URL}/api/version", timeout=5).json()["version"]
        print(f"✅ Ollama server reachable at {OLLAMA_URL} (version {version})")
    except requests.ConnectionError:
        print(f"❌ Cannot reach Ollama at {OLLAMA_URL}. Start the Ollama app or run `ollama serve`.")
        return 1

    # 2. Are the models installed?  GET /api/tags  (same data as `ollama list`)
    installed = {m["name"] for m in requests.get(f"{OLLAMA_URL}/api/tags", timeout=5).json()["models"]}
    for model in REQUIRED_MODELS:
        name = model if ":" in model else f"{model}:latest"
        if name in installed:
            print(f"✅ model {model}")
        else:
            ok = False
            print(f"❌ model {model} missing -> run: ollama pull {model}")

    # 3. Which models are loaded in memory right now?  GET /api/ps
    loaded = [m["name"] for m in requests.get(f"{OLLAMA_URL}/api/ps", timeout=5).json()["models"]]
    print(f"ℹ️  currently loaded in memory: {loaded or 'none (first call will be a cold start)'}")

    # 4. Sample data present?
    docs = sorted(p.relative_to(HANDBOOK) for p in HANDBOOK.rglob("*.md"))
    print(f"✅ {len(docs)} handbook documents:" if docs else "❌ no handbook documents found")
    for d in docs:
        print(f"     - {d}")

    print("\nAll good. Next: python app/stage1_api_call.py demo" if ok else "\nFix the ❌ items above.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
