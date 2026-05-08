"""Prompt loading, rendering, and reproducibility metadata."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping


PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
_VERSION_PATTERN = re.compile(r"^\s*Prompt-Version:\s*(\S+)\s*$", re.MULTILINE)


@dataclass(frozen=True)
class PromptTemplate:
    name: str
    path: Path
    version: str
    text: str
    prompt_hash: str


class PromptNotFoundError(FileNotFoundError):
    """Raised when a requested prompt template does not exist."""


class PromptStore:
    def __init__(self, prompts_dir: Path | str = PROMPTS_DIR) -> None:
        self.prompts_dir = Path(prompts_dir)

    def load(self, name: str) -> PromptTemplate:
        if "/" in name or "\\" in name or name in {"", ".", ".."}:
            raise PromptNotFoundError(f"Invalid prompt name: {name!r}")

        path = self.prompts_dir / f"{name}.md"
        if not path.exists():
            raise PromptNotFoundError(f"Prompt file not found: {path}")

        text = path.read_text(encoding="utf-8")
        prompt_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
        version_match = _VERSION_PATTERN.search(text)
        version = version_match.group(1) if version_match else prompt_hash[:12]
        return PromptTemplate(
            name=name,
            path=path,
            version=version,
            text=text,
            prompt_hash=prompt_hash,
        )


def load_prompt(name: str, prompts_dir: Path | str = PROMPTS_DIR) -> PromptTemplate:
    return PromptStore(prompts_dir=prompts_dir).load(name)


def render_prompt(template: PromptTemplate, input_data: Mapping[str, Any]) -> str:
    input_json = json.dumps(input_data, ensure_ascii=False, indent=2, sort_keys=True)
    return (
        f"{template.text.rstrip()}\n\n"
        "## Input JSON\n"
        "Return JSON only. Do not wrap the response in Markdown fences.\n\n"
        f"{input_json}\n"
    )
