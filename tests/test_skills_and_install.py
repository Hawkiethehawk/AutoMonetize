"""Guard tests for minimal cross-agent skills and `aumo sys skill-install`."""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml
from typer.testing import CliRunner

from aumo.cli.main import app as cli_app
from aumo.cli.skill_installer import SkillInstaller

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_ROOT = REPO_ROOT / "skills"


def _parse_frontmatter(text: str) -> dict[str, object]:
    match = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n", text, flags=re.DOTALL)
    assert match is not None, "Missing YAML frontmatter"
    data = yaml.safe_load(match.group(1))
    assert isinstance(data, dict)
    return data


def _extract_fenced_blocks(text: str) -> list[str]:
    return re.findall(r"```[^\n]*\n(.*?)```", text, flags=re.DOTALL)


def test_aumo_ops_and_monitor_skill_contracts() -> None:
    ops_dir = SKILLS_ROOT / "aumo-ops"
    mon_dir = SKILLS_ROOT / "aumo-monitor"

    for sdir, max_lines, max_bytes in ((ops_dir, 180, 6000), (mon_dir, 150, 5000)):
        assert not (sdir / "README.md").exists()
        assert not (sdir / "CHANGELOG.md").exists()

        skill_md = sdir / "SKILL.md"
        raw_bytes = skill_md.read_bytes()
        text = raw_bytes.decode("utf-8")
        lines = text.splitlines()
        assert len(lines) <= max_lines, f"{sdir.name}: {len(lines)} lines > {max_lines}"
        assert len(raw_bytes) <= max_bytes, f"{sdir.name}: {len(raw_bytes)} bytes > {max_bytes}"

        fm = _parse_frontmatter(text)
        assert set(fm.keys()) == {"name", "description"}
        assert fm["name"] == sdir.name

        # Zero source paths or single-client tool references
        for forbidden in (".py", ".ts", ".tsx", ".cjs", "src/aumo", "pytest", "git commit", "npm run", "ask_question", "run_workflow", "schedule"):
            assert forbidden not in text, f"{sdir.name} contains forbidden token {forbidden!r}"

        # Every fenced command must be a single standalone CLI call
        for block in _extract_fenced_blocks(text):
            for bad_op in ("&&", "||", ";", "|", "$env:", "export ", "jq "):
                assert bad_op not in block, f"{sdir.name} fenced block contains {bad_op!r}: {block!r}"

        openai_yaml = sdir / "agents" / "openai.yaml"
        assert openai_yaml.is_file()
        meta = yaml.safe_load(openai_yaml.read_text(encoding="utf-8"))
        assert isinstance(meta, dict) and isinstance(meta.get("interface"), dict)

    ops_text = (ops_dir / "SKILL.md").read_text(encoding="utf-8")
    assert "worktree: false" in ops_text


def test_skill_installer_dry_run_apply_idempotent_and_conflict(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    installer = SkillInstaller(source_dir=SKILLS_ROOT, home_dir=fake_home, repo_root=REPO_ROOT)

    # Dry-run creates nothing and deduplicates antigravity/omp/kettu -> .agents/skills
    dry = installer.run(
        skills=["aumo-ops", "aumo-monitor"],
        targets=["antigravity", "omp", "kettu", "codex", "claude"],
        dry_run=True,
    )
    assert len(dry["actions"]) == 6  # 2 skills * 3 unique dirs (.agents, .codex, .claude)
    assert all(a["action"] == "would_link" for a in dry["actions"])
    assert not (fake_home / ".agents").exists()

    # Pre-create a conflicting real directory to verify protection
    real_conflict = fake_home / ".claude" / "skills" / "aumo-monitor"
    real_conflict.mkdir(parents=True)
    marker = real_conflict / "keep.txt"
    marker.write_text("do-not-delete", encoding="utf-8")

    # Apply via CLI against fake_home
    runner = CliRunner()
    r_apply = runner.invoke(
        cli_app,
        [
            "sys",
            "skill-install",
            "--home",
            str(fake_home),
            "--source-dir",
            str(SKILLS_ROOT),
            "--apply",
            "--json",
        ],
    )
    assert r_apply.exit_code == 0, r_apply.stdout
    actions = json.loads(r_apply.stdout)["summary"]["actions"]
    by_dest = {Path(a["destination"]): a["action"] for a in actions}
    assert by_dest[fake_home / ".agents" / "skills" / "aumo-ops"] == "linked"
    assert by_dest[fake_home / ".codex" / "skills" / "aumo-ops"] == "linked"
    assert by_dest[real_conflict] == "conflict_real_dir"
    assert marker.read_text(encoding="utf-8") == "do-not-delete"

    # Re-run is idempotent
    r_again = runner.invoke(
        cli_app,
        [
            "sys",
            "skill-install",
            "--home",
            str(fake_home),
            "--source-dir",
            str(SKILLS_ROOT),
            "--apply",
            "--json",
        ],
    )
    assert r_again.exit_code == 0
    actions2 = json.loads(r_again.stdout)["summary"]["actions"]
    by_dest2 = {Path(a["destination"]): a["action"] for a in actions2}
    assert by_dest2[fake_home / ".agents" / "skills" / "aumo-ops"] == "already_linked"
    assert by_dest2[real_conflict] == "conflict_real_dir"
