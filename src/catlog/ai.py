"""Optional AI description of a project. Only a folder listing is sent, never file contents
(plus the first few hundred characters of a README, when one exists).

Providers: local Ollama (private, free) or the Anthropic API (faster). Both use the standard library.
"""
from __future__ import annotations

import json
import os
import re
import urllib.request
from typing import Any, Callable, Protocol

from .db import Database
from .enrich import peek


class Provider(Protocol):
    def complete(self, prompt: str) -> str: ...


def _post(url: str, headers: dict[str, str], body: dict, opener: Callable = urllib.request.urlopen, timeout: int = 120) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", **headers})
    with opener(req, timeout=timeout) as resp:
        return json.loads(resp.read())


class OllamaProvider:
    def __init__(self, model: str = "gemma3:4b", url: str = "http://localhost:11434/api/generate", opener: Callable = urllib.request.urlopen):
        self.model, self.url, self.opener = model, url, opener

    def complete(self, prompt: str) -> str:
        data = _post(self.url, {}, {"model": self.model, "prompt": prompt, "stream": False}, self.opener)
        return data["response"]


class AnthropicProvider:
    def __init__(self, api_key: str | None = None, model: str | None = None, opener: Callable = urllib.request.urlopen):
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
        self.model = model or os.environ.get("CATLOG_ANTHROPIC_MODEL", "claude-sonnet-5-5")
        self.opener = opener
        if not self.api_key:
            raise RuntimeError("set ANTHROPIC_API_KEY to use the Anthropic provider")

    def complete(self, prompt: str) -> str:
        data = _post(
            "https://api.anthropic.com/v1/messages",
            {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"},
            {"model": self.model, "max_tokens": 600, "messages": [{"role": "user", "content": prompt}]},
            self.opener,
        )
        return "".join(b.get("text", "") for b in data["content"] if b.get("type") == "text")


def provider_from_env() -> Provider | None:
    kind = os.environ.get("CATLOG_AI", "").lower()
    if kind == "ollama":
        return OllamaProvider(model=os.environ.get("CATLOG_OLLAMA_MODEL", "gemma3:4b"))
    if kind == "anthropic":
        return AnthropicProvider()
    return None


def project_listing(db: Database, project_id: int, max_files: int = 150) -> str:
    proj = db.one("SELECT name FROM projects WHERE id = ?", (project_id,))
    files = db.query(
        "SELECT id, rel_path, ext, size FROM files WHERE project_id = ? ORDER BY size DESC LIMIT ?", (project_id, max_files)
    )
    lines = [f"Project folder: {proj['name']}", "Largest files (path | size in bytes):"]
    lines += [f"{r['rel_path']} | {r['size']}" for r in files]
    readme = db.one(
        "SELECT id FROM files WHERE project_id = ? AND lower(name) LIKE 'readme%' ORDER BY length(rel_path) LIMIT 1", (project_id,)
    )
    if readme:
        info = peek(db.file_abs_path(readme["id"]), max_chars=500)
        if info.get("kind") == "text":
            lines += ["README start:", info["text"]]
    return "\n".join(lines)


def build_prompt(listing: str) -> str:
    return (
        "You help catalog archived work projects. Using ONLY the folder listing below, reply with one JSON object:\n"
        '{"name": str, "description": one sentence, "importance": number from 0 to 1 '
        "(how likely this is a finished project worth keeping), "
        '"outputs": up to 5 relative paths of final deliverable files}\n'
        "Reply with JSON only.\n\n" + listing
    )


def parse_response(text: str) -> dict[str, Any]:
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        raise ValueError("no JSON object in AI response")
    data = json.loads(m.group(0))
    try:
        importance = float(data.get("importance", 0.0))
    except (TypeError, ValueError):
        importance = 0.0
    outputs = data.get("outputs") or []
    return {
        "name": str(data.get("name", "")),
        "description": str(data.get("description", "")),
        "importance": max(0.0, min(1.0, importance)),
        "outputs": [str(o) for o in outputs][:5] if isinstance(outputs, list) else [],
    }


def describe_project(db: Database, project_id: int, provider: Provider) -> dict[str, Any]:
    result = parse_response(provider.complete(build_prompt(project_listing(db, project_id))))
    db.execute("UPDATE projects SET ai_json = ? WHERE id = ?", (json.dumps(result), project_id))
    db.execute("UPDATE projects SET description = ? WHERE id = ? AND description = ''", (result["description"], project_id))
    db.commit()
    return result
