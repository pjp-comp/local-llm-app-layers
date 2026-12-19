"""Small shared wrapper around the official `ollama` client (from stage 2 on).

Stage 1 deliberately used raw HTTP so you could see the protocol. From here
on we use this helper so each stage's file can focus on its new layer.
"""
import time
from dataclasses import dataclass

import httpx
from ollama import Client

from config import CHAT_MODEL, CHAT_OPTIONS, OLLAMA_URL, REQUEST_TIMEOUT_S

client = Client(host=OLLAMA_URL, timeout=REQUEST_TIMEOUT_S)
NS = 1e9


@dataclass
class Reply:
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    ttft_s: float
    total_s: float

    @property
    def tokens_per_s(self) -> float:
        gen = self.total_s - self.ttft_s
        return self.output_tokens / gen if gen > 0 else 0.0

    def stats(self) -> str:
        return (f"[{self.model} | in={self.input_tokens} out={self.output_tokens} tok | "
                f"TTFT={self.ttft_s:.2f}s | total={self.total_s:.2f}s]")


def ask(messages: list[dict], model: str = CHAT_MODEL, options: dict | None = None,
        stream_to_stdout: bool = False) -> Reply:
    """Send messages, optionally print tokens as they stream, return text + metrics."""
    opts = {**CHAT_OPTIONS, **(options or {})}
    t0, ttft, text, final = time.perf_counter(), None, "", None
    try:
        for chunk in client.chat(model=model, messages=messages, options=opts, stream=True):
            piece = chunk.message.content
            if piece and ttft is None:
                ttft = time.perf_counter() - t0
            text += piece
            if stream_to_stdout:
                print(piece, end="", flush=True)
            if chunk.done:
                final = chunk
    except httpx.ConnectError:
        # normalise: callers only need to catch the built-in ConnectionError
        raise ConnectionError(f"cannot reach Ollama at {OLLAMA_URL}") from None
    if stream_to_stdout:
        print()
    return Reply(text=text, model=model,
                 input_tokens=final.prompt_eval_count or 0, output_tokens=final.eval_count or 0,
                 ttft_s=ttft or 0.0, total_s=time.perf_counter() - t0)
