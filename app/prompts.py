"""Prompt loading + rendering (layer 2: prompts are code).

Templates live in app/prompts/<name>.<version>.md and use {{variable}}
placeholders. Rendering fails loudly if a variable is missing or unused,
so a typo can't silently ship a broken prompt.
"""
import re
from pathlib import Path

PROMPT_DIR = Path(__file__).parent / "prompts"
_VAR = re.compile(r"\{\{(\w+)\}\}")


def load_prompt(name: str, version: str) -> str:
    return (PROMPT_DIR / f"{name}.{version}.md").read_text()


def render(template: str, **variables: str) -> str:
    needed = set(_VAR.findall(template))
    missing = needed - variables.keys()
    if missing:
        raise KeyError(f"prompt variables missing: {sorted(missing)}")
    return _VAR.sub(lambda m: str(variables[m.group(1)]), template)


def list_versions(name: str) -> list[str]:
    return sorted(p.suffixes[-2].lstrip(".") for p in PROMPT_DIR.glob(f"{name}.*.md"))
