"""Tests for 5-layer template composition, parallel `Tools || L3` engine, and full CLI."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aumo.cli.main import app
from aumo.core.config import ExternalYamlConfig
from aumo.core.errors import ExternalBlockerError, ExternalBlockerKind
from aumo.core.models import AdFormat, L2PlacementsReady, MixFormat
from aumo.engine.planner import ExecutionPlanner
from aumo.engine.runner import ExecutionHooks, ExecutionRunner
from aumo.storage.db import Database
from aumo.templates.composer import TemplateComposer, diff_specs
from aumo.templates.extractor import extract_atoms_from_legacy_preset
from aumo.templates.models import (
    L2PlacementSpec,
    L3TrafficGroupSpec,
    L4SourceFloorSpec,
    PlacementUnitTemplate,
    SourceFloorEntry,
    TemplateBundleSpec,
    TrafficGroupEntry,
)


def test_five_layer_composition_base9_plus_extension_and_extractor() -> None:
    base9 = [TrafficGroupEntry(name=f"base_{i}", priority=i) for i in range(1, 10)]
    ext10 = [TrafficGroupEntry(name=f"ext_{i}", priority=i + 10) for i in range(1, 11)]
    atom_map: dict[str, dict[str, Any]] = {
        "l2-std": {
            "layer": "l2_placement",
            "spec": L2PlacementSpec(
                aggregator="topon",
                units=[PlacementUnitTemplate(role="int", name_template="google_int（N）", ad_format=AdFormat.INTERSTITIAL)],
            ).model_dump(),
        },
        "l3-base-9": {"layer": "l3_traffic_group", "spec": L3TrafficGroupSpec(kind="base", groups=base9).model_dump()},
        "l3-ext-10": {"layer": "l3_traffic_group", "spec": L3TrafficGroupSpec(kind="extension", groups=ext10).model_dump()},
        "l4-mix": {
            "layer": "l4_source_floor",
            "spec": L4SourceFloorSpec(
                aggregator="topon",
                sources=[
                    SourceFloorEntry(
                        placement_role="int",
                        network_platform="mintegral",
                        nw_firm_id=6,
                        mix_format=MixFormat.SPLASH_MIX_INTERSTITIAL,
                        count=4,
                    )
                ],
            ).model_dump(),
        },
    }
    bundle = TemplateBundleSpec(
        bundle_key="reward-game-topon",
        name="Reward Game TopOn",
        mediation_platforms=["topon"],
        l2_placement_refs=["l2-std"],
        l3_traffic_group_refs=["l3-base-9", "l3-ext-10"],
        l4_source_floor_refs=["l4-mix"],
    )
    resolved = TemplateComposer.compose(bundle, atom_map)
    assert len(resolved.traffic_groups) == 19
    assert resolved.sources[0].mix_format == MixFormat.SPLASH_MIX_INTERSTITIAL

    # Legacy preset extraction preserves mix_format=3 and enforces setup_sw=1.
    extracted = extract_atoms_from_legacy_preset(
        atom_prefix="legacy",
        aggregator="topon",
        preset_config={
            "placements": [
                {
                    "role": "int_n",
                    "name": "int_n",
                    "format": "interstitial",
                    "sources": [{"platform": "mintegral", "nw_firm_id": 6, "mix_format": 3, "count": 4}],
                }
            ],
            "traffic_groups": [{"name": "US", "priority": 1, "countries": ["US"]}],
        },
    )
    assert extracted["legacy-l4"]["spec"]["sources"][0]["setup_sw"] == 1
    assert extracted["legacy-l4"]["spec"]["sources"][0]["mix_format"] == "splash_mix_interstitial"
    assert diff_specs({"a": 1}, {"a": 2, "b": 3}) == [
        {"path": "a", "op": "replace", "old": 1, "new": 2},
        {"path": "b", "op": "add", "old": None, "new": 3},
    ]


@pytest.mark.asyncio
async def test_parallel_tools_and_l3_with_scoped_blocker_isolation(tmp_path: Path) -> None:
    db = Database(tmp_path / "aumo.db")
    db.ensure_initialized()
    planner = ExecutionPlanner(db, ExternalYamlConfig(default_regular_game_profile="reg-alpha"))
    plan = planner.create_plan(
        mode="create",
        apps=[{"package_name": "com.example.parallel", "product_id": "92001", "category": "regular_game"}],
        mediation_platforms=["topon"],
        networks=["bigo", "mintegral"],
    )
    assert plan["gate"] == "gate_0_single_confirm"
    assert plan["apps"][0]["resolved_profile"] == "reg-alpha"
    planner.confirm_plan(plan["plan_id"])

    tools_started = asyncio.Event()
    l3_started = asyncio.Event()
    saw_parallel = False

    async def l1_ok(step: dict[str, Any], _l2: L2PlacementsReady | None) -> dict[str, Any]:
        return {"external_app_id": f"app-{step['platform']}"}

    async def l2_ok(_step: dict[str, Any], _l2: L2PlacementsReady | None) -> dict[str, Any]:
        return {"units": {"int_old": "u-int-old"}}

    async def tools_run(_step: dict[str, Any], l2: L2PlacementsReady | None) -> dict[str, Any]:
        nonlocal saw_parallel
        assert l2 is not None and l2.l2_units_by_role["int_old"] == "u-int-old"
        tools_started.set()
        await asyncio.wait_for(l3_started.wait(), timeout=2.0)
        saw_parallel = True
        return {"remote_config_id": "rc-1"}

    async def l3_run(step: dict[str, Any], _l2: L2PlacementsReady | None) -> dict[str, Any]:
        l3_started.set()
        await asyncio.wait_for(tools_started.wait(), timeout=2.0)
        if step["platform"] == "bigo":
            raise ExternalBlockerError(
                ExternalBlockerKind.BIGO_APP_REVIEW,
                "under review",
                platform="bigo",
            )
        return {"bound": True}

    runner = ExecutionRunner(
        db,
        hooks=ExecutionHooks(l1_handler=l1_ok, l2_handler=l2_ok, tools_handler=tools_run, l3_handler=l3_run),
    )
    summary = await runner.execute_plan(plan["plan_id"])
    assert saw_parallel is True
    assert summary["status"] == "waiting_human"
    assert summary["blocker_count"] == 1
    assert summary["blockers"][0]["platform"] == "bigo"

    # Tools Engine & Mintegral finished cleanly despite BIGO blocker!
    steps = {
        (s["layer"], s["platform"]): s["status"]
        for s in planner.get_plan(plan["plan_id"])["steps"]
    }
    assert steps[("tools", "tools_engine")] == "ok"
    assert steps[("l3", "mintegral")] == "ok"
    assert steps[("l3", "bigo")] == "waiting_human"


@pytest.mark.asyncio
async def test_max_strict_six_step_pipeline_order(tmp_path: Path) -> None:
    db = Database(tmp_path / "aumo.db")
    db.ensure_initialized()
    planner = ExecutionPlanner(db, ExternalYamlConfig(default_regular_game_profile="reg-alpha"))
    plan = planner.create_plan(
        mode="create",
        apps=[{"package_name": "com.example.maxsix", "product_id": "92002", "category": "regular_game"}],
        mediation_platforms=["max"],
        networks=["mintegral", "unity"],
    )
    planner.confirm_plan(plan["plan_id"])

    events: list[tuple[str, str, str]] = []
    completed_callbacks: list[tuple[str, str]] = []
    tools_done = False

    async def l1_step(step: dict[str, Any], _l2: L2PlacementsReady | None) -> dict[str, Any]:
        plat = str(step["platform"])
        events.append(("start", "l1", plat))
        if plat != "max":
            assert tools_done is True, "Step 4 network L1 started before Step 3 Tools finished"
        await asyncio.sleep(0.01)
        events.append(("end", "l1", plat))
        return {"external_app_id": f"app-{plat}"}

    async def l2_step(step: dict[str, Any], _l2: L2PlacementsReady | None) -> dict[str, Any]:
        plat = str(step["platform"])
        events.append(("start", "l2", plat))
        await asyncio.sleep(0.01)
        events.append(("end", "l2", plat))
        return {
            "units": {"inter_old": "u-int-old"},
            "copyable_units_block": "unit_int_old\nu-int-old",
        }

    async def tools_step(step: dict[str, Any], l2: L2PlacementsReady | None) -> dict[str, Any]:
        nonlocal tools_done
        assert l2 is not None and l2.l2_units_by_role["inter_old"] == "u-int-old"
        events.append(("start", "tools", str(step["platform"])))
        await asyncio.sleep(0.02)
        tools_done = True
        events.append(("end", "tools", str(step["platform"])))
        return {"remote_config_id": "rc-max-1"}

    async def l3_step(step: dict[str, Any], _l2: L2PlacementsReady | None) -> dict[str, Any]:
        plat = str(step["platform"])
        assert tools_done is True, f"Step 5/6 L3 ({plat}) started before Step 3 Tools finished"
        events.append(("start", "l3", plat))
        await asyncio.sleep(0.01)
        events.append(("end", "l3", plat))
        return {"bound": True}

    def on_complete(step: dict[str, Any], _receipt: dict[str, Any]) -> None:
        completed_callbacks.append((str(step["layer"]), str(step["platform"])))

    runner = ExecutionRunner(
        db,
        hooks=ExecutionHooks(
            l1_handler=l1_step,
            l2_handler=l2_step,
            tools_handler=tools_step,
            l3_handler=l3_step,
            on_step_complete=on_complete,
        ),
    )
    summary = await runner.execute_plan(plan["plan_id"])
    assert summary["status"] == "completed"
    assert summary["copyable_outputs"] == [
        {
            "type": "max_units",
            "package_name": "com.example.maxsix",
            "copyable_units_block": "unit_int_old\nu-int-old",
        }
    ]
    assert ("l2", "max") in completed_callbacks

    idx = {ev: i for i, ev in enumerate(events)}
    # Strict 6-step ordering:
    # 1. l1 max -> 2. l2 max -> 3. tools_engine -> 4. l1 networks -> 5. l3 networks -> 6. l3 max
    assert idx[("end", "l1", "max")] < idx[("start", "l2", "max")]
    assert idx[("end", "l2", "max")] < idx[("start", "tools", "tools_engine")]
    for net in ("mintegral", "unity"):
        assert idx[("end", "tools", "tools_engine")] < idx[("start", "l1", net)]
        assert idx[("end", "l1", net)] < idx[("start", "l3", net)]
        assert idx[("end", "l3", net)] < idx[("start", "l3", "max")]


def test_full_cli_plan_confirm_and_write_guard(tmp_path: Path, monkeypatch: object) -> None:
    runner = CliRunner()
    monkeypatch.setenv("AUMO_DATA_DIR", str(tmp_path / "data"))  # type: ignore[attr-defined]
    monkeypatch.setenv("AUMO_CONFIG_DIR", str(tmp_path / "config"))  # type: ignore[attr-defined]

    r_plan = runner.invoke(
        app,
        ["run", "plan", "--package", "com.example.cli", "--product-id", "93001", "--mediation", "max", "--networks", "bigo", "--json"],
    )
    assert r_plan.exit_code == 0, r_plan.output
    pid = json.loads(r_plan.output)["plan_id"]

    r_confirm = runner.invoke(app, ["run", "confirm", "--plan-id", pid, "--json"])
    assert r_confirm.exit_code == 0, r_confirm.output

    # Execute blocked when AUMO_WRITE_ENABLED is false (exit 20).
    r_exec = runner.invoke(app, ["run", "execute", "--plan-id", pid, "--json"])
    assert r_exec.exit_code == 20

    # Help exposes all 9 top-level domains.
    r_help = runner.invoke(app, ["--help"])
    assert r_help.exit_code == 0
    for cmd in ("sys", "account", "profile", "template", "app", "placement", "mediation", "tools", "run"):
        assert cmd in r_help.output
