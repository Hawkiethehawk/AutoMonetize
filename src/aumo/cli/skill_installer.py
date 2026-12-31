"""Cross-agent skill directory linker (Antigravity, Codex, Claude Code, OMP, Kettu)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from aumo.core.errors import ValidationBlockedError

SUPPORTED_TARGETS = frozenset({"antigravity", "codex", "claude", "omp", "kettu"})


def _is_link_or_junction(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(os.path, "isjunction", None)
    if callable(is_junction):
        try:
            return bool(is_junction(path))
        except OSError:
            return False
    return False


def _resolve_target(path: Path) -> Path | None:
    try:
        return path.resolve(strict=False)
    except OSError:
        return None


def _create_link(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(dst), str(src)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"Failed to create NTFS junction {dst} -> {src}: {err}")
    else:
        os.symlink(src, dst, target_is_directory=True)


def _remove_link(dst: Path) -> None:
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "rmdir", str(dst)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Failed to remove existing junction {dst}")
    else:
        dst.unlink()


class SkillInstaller:
    """Install minimal routing skills via NTFS Junction / symlink with dry-run default."""

    def __init__(self, *, source_dir: Path, home_dir: Path, repo_root: Path | None = None) -> None:
        self.source_dir = Path(source_dir)
        self.home_dir = Path(home_dir)
        self.repo_root = Path(repo_root) if repo_root else self.source_dir.parent

    def _target_root(self, target: str) -> Path:
        if target in {"antigravity", "omp", "kettu"}:
            return self.home_dir / ".agents" / "skills"
        if target == "codex":
            return self.home_dir / ".codex" / "skills"
        if target == "claude":
            return self.home_dir / ".claude" / "skills"
        raise ValidationBlockedError(
            f"Unsupported skill target {target!r}; expected one of {sorted(SUPPORTED_TARGETS)}"
        )

    def _validate_skill_source(self, skill: str) -> Path:
        src = (self.source_dir / skill).resolve()
        if not src.is_dir():
            raise ValidationBlockedError(f"Skill directory not found: {src}")
        if not (src / "SKILL.md").is_file():
            raise ValidationBlockedError(f"Skill missing SKILL.md: {src}")
        if not (src / "agents" / "openai.yaml").is_file():
            raise ValidationBlockedError(f"Skill missing agents/openai.yaml: {src}")
        return src

    def run(
        self,
        *,
        skills: list[str],
        targets: list[str],
        dry_run: bool = True,
        force: bool = False,
    ) -> dict[str, Any]:
        for t in targets:
            if t not in SUPPORTED_TARGETS:
                raise ValidationBlockedError(
                    f"Unsupported skill target {t!r}; expected one of {sorted(SUPPORTED_TARGETS)}"
                )

        # Deduplicate destinations (antigravity, omp, kettu share ~/.agents/skills/).
        dest_targets: dict[Path, list[str]] = {}
        dest_meta: dict[Path, tuple[str, Path]] = {}
        for skill in skills:
            src = self._validate_skill_source(skill)
            for target in targets:
                dst = self._target_root(target) / skill
                dest_targets.setdefault(dst, [])
                if target not in dest_targets[dst]:
                    dest_targets[dst].append(target)
                dest_meta[dst] = (skill, src)

        actions: list[dict[str, Any]] = []
        for dst, target_names in dest_targets.items():
            skill, src = dest_meta[dst]
            exists_any = dst.exists() or _is_link_or_junction(dst)
            action: str
            if exists_any:
                if _is_link_or_junction(dst):
                    current = _resolve_target(dst)
                    if current == src.resolve():
                        action = "already_linked"
                    elif force and not dry_run:
                        _remove_link(dst)
                        _create_link(src, dst)
                        action = "relinked"
                    elif force and dry_run:
                        action = "would_relink"
                    else:
                        action = "conflict_other_link"
                else:
                    action = "conflict_real_dir"
            elif dry_run:
                action = "would_link"
            else:
                _create_link(src, dst)
                action = "linked"

            actions.append(
                {
                    "skill": skill,
                    "targets": target_names,
                    "source": str(src),
                    "destination": str(dst),
                    "action": action,
                }
            )

        notes: list[str] = []
        if "kettu" in targets:
            role_doc = self.repo_root / "docs" / "kettu-ops-role.example.md"
            notes.append(f"Kettu ops role template (worktree: false): {role_doc}")

        return {
            "dry_run": dry_run,
            "source_dir": str(self.source_dir),
            "home_dir": str(self.home_dir),
            "actions": actions,
            "notes": notes,
        }
