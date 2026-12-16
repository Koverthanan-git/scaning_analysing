"""Configuration: default rule book + per-archive overrides (TOML, standard library only)."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_RULES_PATH = Path(__file__).with_name("default_rules.toml")


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for key, val in over.items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], val)
        else:
            out[key] = val
    return out


def load_toml(path: str | Path) -> dict[str, Any]:
    with open(path, "rb") as fh:
        return tomllib.load(fh)


def load_rules_dict(override: str | Path | None = None) -> dict[str, Any]:
    rules = load_toml(DEFAULT_RULES_PATH)
    if override:
        rules = _merge(rules, load_toml(override))
    return rules


@dataclass
class ArchiveConfig:
    name: str
    root: Path
    project_depth: int
    rules: dict[str, Any]


def load_archives(path: str | Path) -> list[ArchiveConfig]:
    path = Path(path).expanduser()
    data = load_toml(path)
    archives: list[ArchiveConfig] = []
    seen: set[str] = set()
    for entry in data.get("archive", []):
        name = entry["name"]
        if name in seen:
            raise ValueError(f"duplicate archive name: {name}")
        seen.add(name)
        depth = int(entry.get("project_depth", 1))
        if depth < 1:
            raise ValueError(f"{name}: project_depth must be 1 or more")
        rules_file = entry.get("rules")
        if rules_file and not Path(rules_file).is_absolute():
            rules_file = path.parent / rules_file
        archives.append(
            ArchiveConfig(
                name=name,
                root=Path(entry["root"]).expanduser(),
                project_depth=depth,
                rules=load_rules_dict(rules_file),
            )
        )
    return archives
