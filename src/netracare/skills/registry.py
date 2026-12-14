"""Agent Skills shipped in `skills/` (Phase 6): load, validate, list.

A skill is a folder with `SKILL.md` (YAML frontmatter + instructions) and `scripts/`. The
frontmatter's `metadata` says which roles use it and which clinic MCP tools it relies on;
validation checks those against the server's scope table, so a skill can't promise a role a
tool that role isn't allowed (least privilege), and can't drift from the real tool names.
"""

from __future__ import annotations

import hashlib
import importlib.util
import inspect
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from netracare.domain.enums import Role
from netracare.mcp.scopes import TOOL_SCOPES, scopes_for, tools_for

SKILLS_DIR = Path("skills")
NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
MAX_DESCRIPTION = 1024
CLIENT_HELPER = "_client.py"


@dataclass
class Skill:
    name: str
    description: str
    path: Path
    roles: list[str]
    tools: list[str]
    body: str
    scripts: list[Path] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def valid(self) -> bool:
        return not self.errors

    def summary(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "roles": self.roles,
            "tools": self.tools,
            "scripts": [p.name for p in self.scripts],
            "valid": self.valid,
            "errors": self.errors,
        }


def _frontmatter(text: str) -> tuple[dict[str, Any], str]:
    if not text.startswith("---"):
        raise ValueError("SKILL.md must start with YAML frontmatter (---)")
    _, fm, body = text.split("---", 2)
    data = yaml.safe_load(fm) or {}
    if not isinstance(data, dict):
        raise ValueError("frontmatter must be a mapping")
    return data, body.strip()


def load_skill(folder: Path) -> Skill:
    skill = Skill(name=folder.name, description="", path=folder, roles=[], tools=[], body="")
    md = folder / "SKILL.md"
    if not md.exists():
        skill.errors.append("missing SKILL.md")
        return skill
    try:
        fm, skill.body = _frontmatter(md.read_text(encoding="utf-8"))
    except (ValueError, yaml.YAMLError) as exc:
        skill.errors.append(f"frontmatter: {exc}")
        return skill
    meta = fm.get("metadata") or {}
    skill.name = str(fm.get("name", ""))
    skill.description = str(fm.get("description", "")).strip()
    skill.roles = [str(r) for r in meta.get("roles") or []]
    skill.tools = [str(t) for t in meta.get("mcp_tools") or []]
    skill.scripts = sorted(p for p in (folder / "scripts").glob("*.py") if p.name != CLIENT_HELPER)
    _validate(skill)
    return skill


def _validate(skill: Skill) -> None:
    e = skill.errors
    if skill.name != skill.path.name:
        e.append(f"name {skill.name!r} must equal the folder name {skill.path.name!r}")
    if not NAME.match(skill.name) or len(skill.name) > 64:
        e.append("name must be lowercase letters, digits and hyphens (max 64)")
    if not skill.description:
        e.append("description is required")
    elif len(skill.description) > MAX_DESCRIPTION:
        e.append(f"description longer than {MAX_DESCRIPTION} characters")
    if not skill.body:
        e.append("SKILL.md has no instructions")
    roles = set(r.value for r in Role)
    if not skill.roles:
        e.append("metadata.roles is required")
    for r in skill.roles:
        if r not in roles:
            e.append(f"unknown role {r!r}")
    if not skill.tools:
        e.append("metadata.mcp_tools is required")
    for t in skill.tools:
        if t not in TOOL_SCOPES:
            e.append(f"unknown clinic MCP tool {t!r}")
            continue
        for r in skill.roles:
            if r in roles and t not in tools_for(frozenset(scopes_for(Role(r)))):
                e.append(f"role {r!r} may not use {t!r} (least privilege)")
    if not skill.scripts:
        e.append("scripts/ has no script")
    for script in skill.scripts:
        problem = _script_problem(script)
        if problem:
            e.append(f"{script.name}: {problem}")


def _script_problem(path: Path) -> str | None:
    """Import the script (not run it) and check it exposes `async def run(client, args)`."""
    spec = importlib.util.spec_from_file_location(
        f"skill_{path.parent.parent.name}_{path.stem}", path
    )
    if spec is None or spec.loader is None:
        return "cannot be imported"
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        return f"import failed: {type(exc).__name__}: {exc}"
    run = getattr(module, "run", None)
    if run is None or not inspect.iscoroutinefunction(run):
        return "must define `async def run(client, args)`"
    return None


def load_skills(root: Path = SKILLS_DIR) -> list[Skill]:
    skills = [load_skill(p) for p in sorted(root.iterdir()) if p.is_dir()] if root.exists() else []
    digests = {
        hashlib.sha256((s.path / "scripts" / CLIENT_HELPER).read_bytes()).hexdigest()
        for s in skills
        if (s.path / "scripts" / CLIENT_HELPER).exists()
    }
    if len(digests) > 1:  # each skill carries its own copy (portable), all identical
        for s in skills:
            s.errors.append(f"scripts/{CLIENT_HELPER} differs between skills")
    return skills


def run_module(path: Path) -> Any:
    """The imported script module (tests call its `run` against an in-memory server)."""
    spec = importlib.util.spec_from_file_location(f"skillrun_{path.stem}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot import {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
