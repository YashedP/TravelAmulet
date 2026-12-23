"""Prompts are files, `prompts/NAME.vN.md`, so a change in quality leads to a change in Git."""

import hashlib
from dataclasses import dataclass
from functools import cache
from importlib.resources import files


@dataclass(frozen=True, slots=True)
class Prompt:
    name: str
    version: str
    text: str


@cache
def load_prompt(name: str, number: int) -> Prompt:
    """Read a prompt. Its version id, such as `2-9f31c0aa`, holds the file's number and a hash of
    the text, so an edit without a new number shows too."""
    text = (files(__package__) / "prompts" / f"{name}.v{number}.md").read_text("utf-8").strip()
    digest = hashlib.sha256(text.encode()).hexdigest()[:8]
    return Prompt(name, f"{number}-{digest}", text)
