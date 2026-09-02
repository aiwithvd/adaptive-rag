"""Skill registry: load ``skills/<name>/`` packages at startup.

A skill package is:

* ``SKILL.md``   - YAML frontmatter (``name``, ``description``) + a markdown body
  that becomes the skill's generation system prompt.
* ``skill.yaml`` - retrieval/ingestion config (sources, allowlist, web mode, seeds).
* ``references/`` - optional curated markdown ingested into the vector store.

The registry is built once and held on ``app.state.runtime.skills``. It is also
used by the ingestion CLI, so loading must not depend on the running app.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

from app.config import get_settings


@dataclass(frozen=True)
class Skill:
    name: str
    display_name: str
    description: str
    system_prompt: str
    web_mode: str  # "fallback" | "alongside"
    vector_sources: list[str]
    web_allowlist: list[str]
    ingest_references: bool
    ingest_topics: list[dict]
    path: Path
    references_dir: Path | None = field(default=None)


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """Split YAML frontmatter from the markdown body.

    Shared by skill loading and reference-doc ingestion so both read frontmatter
    the same way.
    """
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            frontmatter = yaml.safe_load(parts[1]) or {}
            return frontmatter, parts[2].lstrip("\n")
    return {}, text


# Backwards-compatible alias for the previous private name.
_parse_skill_md = parse_frontmatter


def _resolve_skills_dir(skills_dir: str) -> Path:
    candidate = Path(skills_dir)
    if candidate.is_absolute():
        return candidate
    # registry.py lives at <root>/app/skills/registry.py -> parents[2] == <root>.
    return Path(__file__).resolve().parents[2] / candidate


class SkillRegistry:
    def __init__(self, skills: dict[str, Skill]) -> None:
        self._skills = skills

    @classmethod
    def load(cls, skills_dir: str | None = None) -> "SkillRegistry":
        settings = get_settings()
        root = _resolve_skills_dir(skills_dir or settings.skills_dir)
        skills: dict[str, Skill] = {}
        if not root.is_dir():
            return cls(skills)

        for skill_md in sorted(root.glob("*/SKILL.md")):
            pkg = skill_md.parent
            frontmatter, body = _parse_skill_md(skill_md.read_text(encoding="utf-8"))
            config: dict = {}
            config_path = pkg / "skill.yaml"
            if config_path.is_file():
                config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}

            name = config.get("name") or frontmatter.get("name") or pkg.name
            ingest = config.get("ingest") or {}
            references_dir = pkg / "references"
            skill = Skill(
                name=name,
                display_name=config.get("display_name", name),
                description=(
                    config.get("description")
                    or (frontmatter.get("description") or "").strip()
                ),
                system_prompt=body.strip(),
                web_mode=config.get("web_mode", settings.default_web_mode),
                vector_sources=config.get("vector_sources", settings.allowed_domains),
                web_allowlist=config.get("web_allowlist", settings.allowed_domains),
                ingest_references=bool(ingest.get("references", False)),
                ingest_topics=ingest.get("topics", []),
                path=pkg,
                references_dir=references_dir if references_dir.is_dir() else None,
            )
            skills[skill.name] = skill
        return cls(skills)

    def get(self, name: str | None) -> Skill | None:
        if not name:
            return None
        return self._skills.get(name)

    def all(self) -> list[Skill]:
        return list(self._skills.values())

    def names(self) -> list[str]:
        return list(self._skills.keys())
