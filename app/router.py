"""Layer 7: router - decide which PATH (and model) handles a request.

Routes:
    greeting → small model (llama3.2:3b), no RAG, no tools           ~0.5 s
    faq      → main model (llama3.1:8b), RAG only, no tools, CACHEABLE  ~3 s
    agent    → main model with MCP tools (stage 4-6 agent), NEVER cached ~8-15 s

Why an embedding kNN classifier (docs/07-cache-router §6.1, measured):
    rules (regex)        19/22 on the test set but 10/16 on fresh wording (brittle)
    embedding kNN        35/38 overall, 14 ms, 0 costly errors   ← chosen
    llm qwen3:1.7b       19/22, 144 ms
    llm llama3.2:3b      17/22, 222 ms, 5 costly errors
"Costly" = a personal-data/action question sent to the FAQ path (it has no tools
and its answers are cached → wrong answer). The other direction (FAQ → agent)
only costs time, so ties and doubts go to the agent.

The kNN reuses the question embedding that the semantic cache and retrieval need
anyway, so routing adds no extra model call.

Why FAQ answers stay on the 8B model (measured on 12 handbook questions):
    llama3.2:3b  10/12 correct, 1.3 s - invented a "dress-code.md" policy, gave only
                 the high-cost hotel limit
    llama3.1:8b  12/12 correct, 3.1 s
Route by task risk, not only by "is the question short".
"""
from dataclasses import dataclass

import numpy as np

from config import CHAT_MODEL, SMALL_MODEL
from rag import QUERY_PREFIX, embed

# Labelled examples. The router test sets in docs/07 §6.1 use DIFFERENT wording.
EXAMPLES = {
    "greeting": ["Hello!", "Good morning", "Thanks a lot!", "Who are you?", "What can you do?",
                 "Thank you, that helped", "Hey there", "Bye, have a nice day"],
    "faq": ["How many annual leave days do employees get?", "What is the sick leave policy?",
            "How do I reset my VPN password?", "What is the meal allowance when travelling?",
            "Can I work remotely from another country?", "How long do I have to submit expenses?",
            "Who approves home office equipment purchases?", "What are the public holidays?",
            "Is there a laptop replacement policy?", "What's the salary band for an engineer?",
            "How many days can I carry over to next year?", "What are the password rules?"],
    "agent": ["How many leave days do I have left?", "Show me my open tickets",
              "Please create a ticket, my monitor is broken", "What's my remaining vacation balance?",
              "Open an IT ticket for me: Outlook keeps crashing", "Did my laptop ticket get resolved?",
              "My headset doesn't work, can you log it with IT?", "How much of my leave have I used this year?"],
}

# route → models to try in order (primary, fallback). The agent has no fallback:
# the tool loop needs a reliable tool-calling model (see guide 04 §6.4).
MODELS = {
    "greeting": [SMALL_MODEL, CHAT_MODEL],
    "faq": [CHAT_MODEL, SMALL_MODEL],
    "agent": [CHAT_MODEL],
}
K = 3


@dataclass
class Route:
    name: str                 # greeting | faq | agent
    models: list[str]
    votes: dict[str, float]   # similarity-weighted kNN votes (for logs / debugging)
    reason: str


def embed_query(text: str) -> np.ndarray:
    """One embedding per request, shared by router, semantic cache and retrieval."""
    return embed([QUERY_PREFIX + text])[0]


class Router:
    def __init__(self, examples: dict[str, list[str]] = EXAMPLES, k: int = K):
        self.labels = [label for label, texts in examples.items() for _ in texts]
        self.vectors = embed([QUERY_PREFIX + t for label, texts in examples.items() for t in texts])
        self.k = k

    def classify(self, qvec: np.ndarray) -> dict[str, float]:
        sims = self.vectors @ qvec
        votes: dict[str, float] = {}
        for i in np.argsort(-sims)[: self.k]:
            votes[self.labels[i]] = votes.get(self.labels[i], 0.0) + float(sims[i])
        return votes

    def route(self, qvec: np.ndarray, intent: str | None = None) -> Route:
        """`intent` is the stage 6 input judge's category (already paid for)."""
        votes = self.classify(qvec)
        knn = max(votes, key=votes.get)
        # The greeting path has no RAG and no grounding check, so it needs BOTH signals.
        # First demo run: the 3B judge called "I forgot my VPN password, how do I reset it?"
        # a greeting, and the 3B greeting model invented a reset procedure.
        if intent == "greeting" and knn == "greeting":
            name, why = "greeting", "judge and kNN agree: greeting"
        elif knn == "greeting":
            # kNN thinks small talk but the judge saw an HR/IT request → be safe
            name, why = "agent", "kNN said greeting but judge said hr_it → safest path"
        else:
            name, why = knn, f"kNN vote {knn}" + (" (judge said greeting; kNN overrides)" if intent == "greeting" else "")
        return Route(name, MODELS[name], votes, why)
