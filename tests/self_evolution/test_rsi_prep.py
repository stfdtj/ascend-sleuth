# -*- coding: utf-8 -*-
"""本地实验准备桥：配置读写校验、Seed、样本、材料、生效值、生成与记录链路。"""

import json
import hashlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import rsi_prep as prep  # noqa: E402
from evolve.experiment_session import ExperimentSession  # noqa: E402
from evolve.experiment_spec import ExperimentSpec  # noqa: E402
from evolve.store import open_store  # noqa: E402

SAMPLE = """\
id: S-1
status: active
object_type: diagnosis
origin: core
purpose: regression
source: github/example/repo#1
input:
  title: 路由命中测试样本
expected:
  resolution: 修复路由
"""

SKILL = """\
---
name: diagnose
description: 诊断
---

# Diagnose

## 路由

路由提示与追问顺序。
"""

BIG_SKILL = SKILL * 30


def run_cli(*args):
    return subprocess.run([sys.executable, str(ROOT / "scripts" / "evolve.py"), *args],
                          capture_output=True, text=True, encoding="utf-8",
                          cwd=str(ROOT))


class PrepTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.base = self.root / ".s2-replay" / "evolve"
        self.base.mkdir(parents=True)
        shutil.copy(ROOT / "sleuth.config.yaml", self.root / "sleuth.config.yaml")
        shutil.copytree(ROOT / "config" / "rsi", self.root / "config" / "rsi")
        skill = self.root / "skills" / "diagnose" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(SKILL, encoding="utf-8")
        sample = self.root / "eval" / "samples" / "S-1.yaml"
        sample.parent.mkdir(parents=True)
        sample.write_text(SAMPLE, encoding="utf-8")

    def draft(self, **overrides):
        data = {
            "experimentName": "prep-gepa-test",
            "target": "skill",
            "component": "diagnose.routing_hints",
            "loop": "gepa",
            "recipe": "gepa-default",
            "control": False,
            "evalRole": "eval",
            "goal": "验证路由提示改写",
            "userRules": ["不修改 phase 与工具"],
            "seed": {"kind": "file", "path": "skills/diagnose/SKILL.md",
                     "start": 1, "end": 6, "text": SKILL},
            "samples": {"eval": ["S-1"]},
            "override": {"params": {"population": 2},
                         "budget": {"target_runs": 4}, "seed": 0},
        }
        data.update(overrides)
        return data

    def test_material_matches_are_scoped_to_one_request(self):
        request = {"requestId": "a" * 32}
        prep.action_material_request(self.root, self.base,
                                     dict(request, materials="trace\nlogs/run.log"))
        rows = [{"id": "S-1", "source": "trace", "reason": "匹配现象"}]
        written = prep.material_matches(self.root, self.base, dict(request, matches=rows))
        self.assertEqual(written["matches"][0]["basis"], "来源与本次请求材料一致")
        saved = prep.material_matches(self.root, self.base, request)["matches"]
        self.assertEqual(saved[0]["id"], "S-1")
        self.assertEqual(saved[0]["basis"], "来源与本次请求材料一致")
        with self.assertRaisesRegex(prep.PrepError, "找不到本次材料请求"):
            prep.material_matches(self.root, self.base, {"requestId": "b"*32})
        with self.assertRaises(prep.PrepError):
            prep.material_matches(self.root, self.base, dict(request, matches=[dict(rows[0], id="unknown")]))
        with self.assertRaisesRegex(prep.PrepError, "不属于本次请求材料"):
            prep.material_matches(self.root, self.base, dict(request, matches=[
                dict(rows[0], source="forged-source")]))
        with self.assertRaisesRegex(prep.PrepError, "找不到本次材料请求"):
            prep.material_matches(self.root, self.base, {
                "requestId": "c" * 32, "matches": rows})
        # 跨请求：另一个请求登记过的材料来源不能回填到本请求。
        other = {"requestId": "d" * 32}
        prep.action_material_request(self.root, self.base, dict(other, materials="other-trace"))
        with self.assertRaisesRegex(prep.PrepError, "不属于本次请求材料"):
            prep.material_matches(self.root, self.base, dict(request, matches=[
                dict(rows[0], source="other-trace")]))

    def test_bootstrap_lists_native_surfaces(self):
        data = prep.action_bootstrap(self.root, self.base)
        self.assertTrue(data["ok"])
        self.assertEqual([item["id"] for item in data["loops"]],
                         ["baseline", "gepa", "loo", "reapo", "skillopt"])
        for loop in data["loops"]:
            self.assertEqual(loop["paramHelp"], prep.get_loop(loop["id"]).param_help)
        self.assertIn("gepa-default", [item["id"] for item in data["recipes"]])
        self.assertIn("reapo-default", [item["id"] for item in data["recipes"]])
        self.assertEqual(data["proposalPolicies"][0]["id"], "alphaevolve")
        self.assertIn("skill", [item["id"] for item in data["targets"]])
        self.assertIn("diagnose.routing_hints",
                      [item["id"] for item in data["regions"]])
        self.assertEqual([item["id"] for item in data["samples"]], ["S-1"])
        self.assertEqual(data["defaults"]["target"], "skill")

    def test_bootstrap_dedupes_sample_ids_and_reports_exclusion_reasons(self):
        runtime = self.base / "samples"
        runtime.mkdir(parents=True, exist_ok=True)
        runtime.joinpath("S-1.yaml").write_text(
            SAMPLE.replace("purpose: regression", "purpose: evaluation"), encoding="utf-8")
        runtime.joinpath("S-2.yaml").write_text(
            SAMPLE.replace("id: S-1", "id: S-2"), encoding="utf-8")
        data = prep.action_bootstrap(self.root, self.base)
        self.assertEqual(data["sampleSummary"]["records"], 3)
        self.assertEqual(data["sampleSummary"]["loaded"], 2)
        self.assertEqual(data["sampleSummary"]["duplicateIds"], ["S-1"])
        self.assertEqual([row["id"] for row in data["samples"]], ["S-1", "S-2"])
        self.assertEqual(data["samples"][0]["sourceKind"], "runtime")
        self.assertIn("runtime", data["samples"][0]["duplicateSources"])
        self.assertIn("regression", data["samples"][1]["excludeReason"])
        self.assertEqual(data["sampleSummary"]["selectable"], 1)

    def test_plan_preview_does_not_write_bundle_and_saves_algorithm_reason(self):
        draft = self.draft(
            optimization={"tokens": True, "maxRounds": 2},
            samples={"eval": ["S-1"]}, evalRole="eval",
            plan={"algorithm": "gepa", "reason": "仅有探索样本，用兼容 GEPA 探索",
                  "sampleSplit": {"eval": ["S-1"]}})
        preview = prep.action_generate(self.root, self.base,
                                       {"draft": draft, "dryRun": True})
        self.assertTrue(preview["ok"], preview)
        self.assertTrue(preview["preview"])
        self.assertEqual(preview["plan"]["algorithm"], "gepa")
        self.assertIn("GEPA", preview["plan"]["reason"])
        self.assertEqual(preview["plan"]["validation"]["method"], "none")
        self.assertIn("未独立验证", preview["plan"]["validation"]["note"])
        self.assertFalse((self.base / "workspace" / "prep").exists())
        mismatch = prep.action_generate(self.root, self.base, {
            "draft": dict(draft, plan={"algorithm": "reapo", "reason": "x"})
        })
        self.assertFalse(mismatch["ok"])
        self.assertIn("方案算法", "；".join(mismatch["errors"]))

    def test_reapo_requires_independent_validation_samples(self):
        result = prep.action_generate(self.root, self.base, {"draft": self.draft(
            loop="reapo", recipe="", samples={"train": ["S-1"]}, evalRole="train",
            optimization={"tokens": True},
        )})
        self.assertFalse(result["ok"])
        self.assertIn("ReAPO 需要独立验证样本", "；".join(result["errors"]))

    def test_mount_returns_first_screen_data_in_one_call(self):
        data = prep.action_mount(self.root, self.base, {})
        self.assertTrue(data["ok"])
        self.assertIn("loops", data["bootstrap"])
        self.assertIsInstance(data["preps"], list)
        self.assertIsInstance(data["validationPackages"], list)
        self.assertIsInstance(data["proposals"], list)
        self.assertIn("experiments", data["list"])

    def test_mount_keeps_history_when_bootstrap_fails(self):
        with mock.patch.object(prep, "action_bootstrap", side_effect=RuntimeError("boom")):
            data = prep.action_mount(self.root, self.base, {})
        self.assertTrue(data["ok"], data)
        self.assertFalse(data["bootstrap"]["ok"])
        self.assertIn("boom", data["bootstrap"]["error"])
        self.assertIn("experiments", data["list"])

    def test_explore_state_bundles_seed_files_and_effective(self):
        data = prep.action_explore_state(self.root, self.base, {"draft": self.draft()})
        self.assertTrue(data["ok"])
        self.assertIsInstance(data["seedFiles"], list)
        self.assertIn("effective", data)
        self.assertIn("scope", data)
        with mock.patch.object(prep, "_git_head", return_value="abc123"), \
                mock.patch.object(prep, "_scope_seed_files",
                                  return_value={"skills/diagnose/SKILL.md": "abcd"}):
            counted = prep.action_explore_state(self.root, self.base, {"draft": self.draft()})
        self.assertTrue(counted["scope"]["ok"], counted["scope"])
        self.assertEqual(counted["scope"]["count"], 1)
        self.assertEqual(counted["scope"]["bytes"], 4)

    def test_global_validate_save_conflict_and_backup(self):
        current = prep.action_read(self.root, self.base, {"kind": "global"})
        self.assertTrue(current["exists"])
        bad = prep.action_validate(self.root, self.base,
                                   {"kind": "global", "text": "schema: ["})
        self.assertFalse(bad["ok"])
        text = current["text"] + "\n# prep 测试注释\n"
        good = prep.action_validate(self.root, self.base,
                                    {"kind": "global", "text": text})
        self.assertTrue(good["ok"])
        conflict = prep.action_save(self.root, self.base, {
            "kind": "global", "text": text, "expectedSha": "stale"})
        self.assertFalse(conflict["ok"])
        self.assertTrue(conflict["conflict"])
        blind = prep.action_save(self.root, self.base, {"kind": "global", "text": text})
        self.assertFalse(blind["ok"])
        self.assertTrue(blind["conflict"])
        saved = prep.action_save(self.root, self.base, {
            "kind": "global", "text": text, "expectedSha": current["sha256"]})
        self.assertTrue(saved["ok"])
        self.assertEqual((self.root / "sleuth.config.yaml")
                         .read_text(encoding="utf-8"), text)
        self.assertTrue(saved["backup"])
        self.assertTrue((self.root / saved["backup"]).is_file())

    def test_config_save_digest_survives_crlf_input(self):
        current = prep.action_read(self.root, self.base, {"kind": "global"})
        text = current["text"].replace("\n", "\r\n") + "\r\n# 连续保存测试\r\n"
        first = prep.action_save(self.root, self.base, {
            "kind": "global", "text": text, "expectedSha": current["sha256"]})
        self.assertTrue(first["ok"], first)
        self.assertNotIn("\r", (self.root / "sleuth.config.yaml")
                         .read_bytes().decode("utf-8"))
        second = prep.action_save(self.root, self.base, {
            "kind": "global", "text": text, "expectedSha": first["sha256"]})
        self.assertTrue(second["ok"], second)

    def test_recipe_validate_save_and_backup(self):
        current = prep.action_read(self.root, self.base,
                                   {"kind": "recipe", "id": "gepa-default"})
        text = current["text"].replace("population: 4", "population: 2")
        self.assertNotEqual(text, current["text"])
        result = prep.action_save(self.root, self.base, {
            "kind": "recipe", "id": "gepa-default",
            "text": text, "expectedSha": current["sha256"]})
        self.assertTrue(result["ok"])
        self.assertIn("population: 2",
                      (self.root / "config" / "rsi" / "recipes"
                       / "gepa-default.yaml").read_text(encoding="utf-8"))
        bad = prep.action_validate(self.root, self.base, {
            "kind": "recipe", "id": "gepa-default",
            "text": "id: gepa-default\nloop: nope\n"})
        self.assertFalse(bad["ok"])

    def test_validate_recipe_rejects_path_like_id(self):
        config = self.root / "sleuth.config.yaml"
        before = config.read_text(encoding="utf-8")
        bad = prep.action_validate(self.root, self.base, {
            "kind": "recipe", "id": "../sleuth.config",
            "text": "id: x\nloop: gepa\n"})
        self.assertFalse(bad["ok"])
        self.assertEqual(config.read_text(encoding="utf-8"), before)
        bad_abs = prep.action_validate(self.root, self.base, {
            "kind": "recipe", "id": str(self.root / "evil"),
            "text": "id: evil\nloop: gepa\n"})
        self.assertFalse(bad_abs["ok"])
        self.assertFalse((self.root / "evil.yaml").exists())

    def test_seed_read_slice_and_outside_root(self):
        data = prep.action_read(self.root, self.base, {
            "kind": "seed", "path": "skills/diagnose/SKILL.md",
            "target": "skill", "component": "diagnose.routing_hints"})
        self.assertTrue(data["ok"])
        self.assertTrue(data["allowed"])
        sliced = prep.action_seed_slice(self.root, self.base, {
            "path": "skills/diagnose/SKILL.md", "start": 1, "end": 3,
            "target": "skill", "component": "diagnose.routing_hints"})
        self.assertEqual(sliced["start"], 1)
        self.assertIn("name: diagnose", sliced["text"])
        with self.assertRaises(prep.PrepError):
            prep.action_read(self.root, self.base,
                             {"kind": "seed", "path": "../outside.md"})

    def test_effective_layers_and_override(self):
        data = prep.action_effective(self.root, self.base,
                                     {"draft": self.draft()})
        self.assertTrue(data["ok"])
        self.assertEqual(data["loop"], "gepa")
        self.assertEqual(data["params"]["population"], 2)
        self.assertEqual(data["budget"]["target_runs"], 4)
        sources = {row["key"]: row["source"] for row in data["paramDetail"]}
        self.assertEqual(sources["population"], "本次实验覆盖")
        population = next(row for row in data["paramDetail"]
                          if row["key"] == "population")
        self.assertGreaterEqual(len(population["layers"]), 3)
        # recipe 优先：显式 recipe 时 policy.experiment.loops 不再叠加；不用 recipe 才读它。
        config = yaml.safe_load((self.root / "sleuth.config.yaml")
                                .read_text(encoding="utf-8"))
        config["evolution"]["policy"]["experiment"]["loops"] = {
            "gepa": {"params": {"population": 9}, "budget": {"target_runs": 9}},
        }
        (self.root / "sleuth.config.yaml").write_text(
            yaml.safe_dump(config, allow_unicode=True, sort_keys=False),
            encoding="utf-8")
        no_override = self.draft(override={"params": {}, "budget": {}, "seed": 0})
        with_recipe = prep.action_effective(self.root, self.base,
                                            {"draft": no_override})
        self.assertEqual(with_recipe["params"]["population"], 4)
        without_recipe = prep.action_effective(
            self.root, self.base, {"draft": self.draft(
                recipe="", override={"params": {}, "budget": {}, "seed": 0})})
        self.assertEqual(without_recipe["params"]["population"], 9)
        self.assertEqual(without_recipe["budget"]["target_runs"], 9)
        bad = prep.action_effective(self.root, self.base, {
            "draft": self.draft(override={"params": {"nope": 1}})})
        self.assertFalse(bad["ok"])

    def test_materials_ready_and_missing(self):
        data = prep.action_materials(self.root, self.base, {"draft": self.draft()})
        self.assertTrue(data["ok"])
        self.assertEqual(data["summary"]["blocked"], 0)
        self.assertTrue(data["summary"]["ready"])
        missing = prep.action_materials(self.root, self.base, {
            "draft": self.draft(seed={}, samples={})})
        ids = {row["id"]: row["status"] for row in missing["materials"]}
        # 种子还能从现有文件选，因此是 convertible 而不是 missing。
        self.assertEqual(ids["seed"], "convertible")
        self.assertEqual(ids["eval"], "missing")

    def test_protocol_items(self):
        data = prep.action_protocol(self.root, self.base, {"draft": self.draft()})
        self.assertTrue(data["ok"])
        ids = {item["id"] for item in data["items"]}
        self.assertIn("goal", ids)
        self.assertIn("object", ids)
        self.assertIn("user-0", ids)
        self.assertGreater(data["counts"]["enforced"], 0)
        scoring = next(item for item in data["items"] if item["id"] == "scoring")
        self.assertIn("主指标 case_hit", scoring["detail"])
        self.assertIn("主成本维度 tokens", scoring["detail"])
        self.assertIn("质量不许下降（delta=0）", scoring["detail"])
        self.assertIn("主成本至少降低 10%", scoring["detail"])
        self.assertIn("成本上升上限 10%", scoring["detail"])
        self.assertNotIn("未配置", scoring["detail"])

    def test_protocol_scoring_uses_effective_defaults_and_overrides(self):
        config_path = self.root / "sleuth.config.yaml"
        config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        # 删除显式值时仍展示加载器提供的默认值，而不是假报未配置。
        config["evolution"]["policy"].pop("objective", None)
        config["evolution"]["policy"].pop("cost", None)
        config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
        data = prep.action_protocol(self.root, self.base, {"draft": self.draft()})
        scoring = next(item for item in data["items"] if item["id"] == "scoring")
        self.assertIn("主指标 case_hit", scoring["detail"])
        self.assertIn("生效策略（含默认值）", scoring["source"])
        config["evolution"]["policy"].update({
            "objective": {"primary": "root_cause"},
            "cost": {"primary_dimension": "calls", "delta": 0.03,
                     "epsilon": 0.25, "B": 0},
        })
        config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
        data = prep.action_protocol(self.root, self.base, {"draft": self.draft()})
        detail = next(item["detail"] for item in data["items"] if item["id"] == "scoring")
        self.assertIn("主指标 root_cause", detail)
        self.assertIn("主成本维度 calls", detail)
        self.assertIn("允许的质量下降 delta=0.03", detail)
        self.assertIn("主成本至少降低 25%", detail)
        self.assertIn("成本上升上限 0%", detail)
        config["evolution"]["policy"]["objective"]["primary"] = None
        config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "objective.primary"):
            prep.action_protocol(self.root, self.base, {"draft": self.draft()})

    def test_design_start_rejects_unavailable_scope_and_regression(self):
        with self.assertRaisesRegex(prep.PrepError, "Wild Mode"):
            prep.action_design_start(self.root, self.base, {"wildMode": True})
        with self.assertRaisesRegex(prep.PrepError, "不可用于自主探索"):
            prep.action_design_start(self.root, self.base, {"draft": {
                "goal": "定位异常", "samples": {"eval": ["S-1"]}}})
        self.assertFalse((self.base / "workspace" / "prep").exists())

    def test_autonomous_specialized_algorithms(self):
        (self.root / "eval" / "holdout.yaml").write_text("entries: []\n", encoding="utf8")
        for n in range(1, 4):
            sample = SAMPLE.replace("S-1", f"S-{n}").replace("regression", "evaluation")
            sample = sample.replace("测试样本", f"测试样本{n}").replace("#1", f"#{n}")
            (self.root / "eval" / "samples" / f"S-{n}.yaml").write_text(sample, encoding="utf-8")
        if not (self.root / ".git").exists():
            for args in (["init", "-q"], ["add", "."], ["-c", "user.name=Prep", "-c",
                         "user.email=test@example.com", "commit", "-qm", "fixture"]):
                subprocess.run(["git", "-C", str(self.root), *args], check=True)
        draft = {"goal": "检查规则贡献", "loop": "loo", "target": "skill",
                 "component": "diagnose.routing_hints", "optimization": {"quality": True, "maxRounds": 1},
                 "samples": {"audit": ["S-1"]}, "auditUnits": ["路由提示与追问顺序。"]}
        def start(d):
            plan = prep.ACTIONS["plan"](self.root, self.base, {"draft": d})
            self.assertTrue(plan.get("ok"), plan)
            self.assertEqual(plan["plan"]["algorithm"], d["loop"])
            result = prep.action_design_start(self.root, self.base, {"draft": dict(d, plan=plan["plan"])})
            self.assertTrue(result.get("ok"), result)
            return ExperimentSession.from_dict(json.loads(Path(result["state"]).read_text(encoding="utf8")))
        session = start(draft)
        def answer(r, score):
            session.apply(r, {"score": score, "calls": [{"id": "1"}], "memory_disabled": True,
                             "memory_used": False, "steps": 2, "usage": {"tokens": 10, "elapsed_ms": 50},
                             "candidate": r["candidate"]})
        session.automation["executor_digest"] = "test"
        first = session.next_action()
        self.assertIn("路由提示与追问顺序。", first["action"]["skill"])
        answer(first, 1)
        second = session.next_action()
        self.assertNotIn("路由提示与追问顺序。", second["action"]["skill"])
        answer(second, 0)
        session.next_action()
        self.assertEqual(session.arm_results[0]["utilities"]["rule-1"], 1)
        draft.pop("auditUnits")
        draft.update(loop="skillopt", samples={"train": ["S-1"], "dev": ["S-2"], "eval": ["S-3"]})
        session = start(draft)
        session.automation["executor_digest"] = "test"
        for _ in range(2):
            action = session.next_action()
            self.assertNotEqual(action["action"]["sample_id"], "S-3")
            answer(action, 0)
        reflect = session.next_action()
        self.assertEqual(reflect["action"]["kind"], "reflect")
        session.apply(reflect, {"text": "new", "attribution": "a", "evidence": "e", "hypothesis": "h"})
        answer(session.next_action(), 1)
        session.next_action()
        for side, score in (("baseline", 0), ("candidate", 1)):
            session = ExperimentSession.from_dict(session.to_dict())
            action = session.next_action()
            self.assertEqual(action["action"]["sample_id"], "S-3")
            self.assertEqual(action["action"]["verification"], side)
            answer(action, score)
            session.next_action()
        self.assertEqual(session.arm_results[0]["verification"]["status"], "passed")
        self.assertEqual(session.arm_results[0]["search_samples"], ["S-2"])
        self.assertEqual(session.arm_results[0]["batch_reviews"][0]["evidence"], "e")
        with self.assertRaises(prep.PrepError):
            prep.action_design_start(self.root, self.base, {"draft": dict(draft, loop="baseline")})

    def test_design_optimization_reaches_live_loop(self):
        sample = self.root / "eval" / "samples" / "S-1.yaml"
        sample.write_text(SAMPLE.replace("purpose: regression", "purpose: evaluation"), encoding="utf-8")
        if not (self.root / ".git").exists():
            subprocess.run(["git", "-C", str(self.root), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(self.root), "config", "user.email",
                            "prep@example.com"], check=True)
            subprocess.run(["git", "-C", str(self.root), "config", "user.name", "Prep"], check=True)
            subprocess.run(["git", "-C", str(self.root), "add", "."], check=True)
            subprocess.run(["git", "-C", str(self.root), "commit", "-qm", "prep fixture"], check=True)
        settings = {"maxRounds": 2, "tokens": True}
        started = prep.action_design_start(self.root, self.base, {"draft": {
            "goal": "减少检索", "target": "skill", "component": "diagnose.routing_hints",
            "scopeRegions": ["diagnose.routing_hints"], "loop": "gepa",
            "optimization": settings, "samples": {"eval": ["S-1"]}}})
        self.assertTrue(started.get("ok"), started)
        manifest = json.loads((self.root / started["dir"] / "manifest.json")
                              .read_text(encoding="utf-8"))
        self.assertEqual(manifest["plan"]["algorithm"], "gepa")
        self.assertTrue(manifest["plan"]["reason"])
        self.assertEqual(manifest["plan"]["validation"]["method"], "none")
        state = Path(started["state"])
        command = run_cli("experiment", "arms", "next", "--state", str(state))
        self.assertEqual(command.returncode, 0, command.stderr)
        self.assertEqual(json.loads(state.read_text(encoding="utf-8"))["loop"]["state"]["optimization"], settings)
        self.assertEqual(json.loads(command.stdout)["memory_policy"], "disabled")
        rejected = run_cli("experiment", "arms", "apply", "--state", str(state), "--score", "1")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("Memory", rejected.stderr)
        changed = prep.action_run_control(self.root, self.base, {
            "prepId": started["prepId"], "command": "adjust", "maxRounds": 3,
            "instruction": "减少重复读取"})
        self.assertTrue(changed["ok"], changed)
        self.assertEqual(json.loads(state.read_text(encoding="utf-8"))["loop"]["state"]["optimization"]["maxRounds"], 3)
        (self.root / "eval" / "holdout.yaml").write_text("entries: []", encoding="utf-8")
        second = sample.with_name("S-2.yaml")
        second.write_text(sample.read_text(encoding="utf-8").replace("S-1","S-2")
                          .replace("repo#1","repo#2").replace("路由命中测试样本","新问题"), encoding="utf-8")
        draft = {"goal": "配对测试", "target": "skill", "component": "diagnose.routing_hints",
                 "scopeRegions": ["diagnose.routing_hints"], "loop": "gepa",
                 "optimization": settings, "samples": {"train": ["S-1"], "eval": ["S-2"]}, "evalRole":"eval"}
        pair = prep.action_design_start(self.root, self.base, {"draft": draft})
        self.assertTrue(pair["ok"], pair)
        command = run_cli("experiment", "arms", "next", "--state", pair["state"])
        self.assertEqual(command.returncode, 0, command.stderr)
        raw = json.loads(Path(pair["state"]).read_text(encoding="utf-8"))
        self.assertEqual(raw["loop"]["state"]["samples"], ["S-1"])
        self.assertEqual(raw["automation"]["verification"]["reserved"], 2)
        update = {"prepId": pair["prepId"], "command": "adjust", "maxRounds": 4,
                  "optimization": {"tokens": False, "steps": True, "weights": {"steps": 2},
                                   "verificationBudget": 1, "searchTokens": 2000}}
        self.assertTrue(prep.action_run_control(self.root, self.base, update)["ok"])
        command = run_cli("experiment", "arms", "next", "--state", pair["state"])
        self.assertEqual(command.returncode, 0, command.stderr)
        raw = json.loads(Path(pair["state"]).read_text(encoding="utf-8"))
        self.assertEqual(raw["automation"]["verification"]["reserved"], 0)
        self.assertEqual(raw["loop"]["state"]["optimization"]["weights"], {"steps": 2})
        from argparse import Namespace
        from unittest.mock import patch
        from evolve.cli.arms import cmd_arms_drive
        from evolve import isolated_executor
        update["optimization"] = {"tokens": True, "steps": False, "verificationBudget": 2}
        update["maxRounds"] = 1
        self.assertTrue(prep.action_run_control(self.root, self.base, update)["ok"])
        with tempfile.TemporaryDirectory() as folder:
            for role in ("worker", "target", "judge"):
                (Path(folder) / role).mkdir()
            calls = []
            def invoke(directory, role, command, payload, timeout):
                if role == "worker":
                    action = payload["action"]
                    return {"text": "updated", "change": "减少读取", "attribution": "重复读取",
                            "evidence": "探索调用轨迹", "hypothesis": "复用数据减少调用",
                            "events": [{"request_id": "w1", "input_tokens": 10, "output_tokens": 2}],
                            **({"files": {k: v + " updated" for k, v in action["files"].items()}}
                               if action.get("files") else {})}
                if role == "judge":
                    return {"score": 1}
                self.assertEqual(set(payload), {"input", "candidate"})
                calls.append(payload["candidate"])
                return {"output": "ok", "diagnosis_steps": ["read"],
                        "memory_disabled": True, "memory_used": False,
                        "events": [{"request_id": str(len(calls)), "output_tokens": 5,
                                    "input_tokens": 60 if "updated" in str(calls[-1]) else 95}]}
            args = Namespace(state=pair["state"], isolated_executor_dir=folder,
                             target_command='["target"]', worker_command='["worker"]',
                             judge_command='["judge"]', timeout=5, max_actions=10)
            with patch.object(isolated_executor, "invoke", side_effect=invoke):
                self.assertEqual(cmd_arms_drive(args), 0)
            raw = json.loads(Path(pair["state"]).read_text(encoding="utf-8"))
            self.assertEqual(len(calls), 4)
            self.assertEqual(calls[:2], calls[2:])
            self.assertEqual(raw["arm_results"][0]["verification"]["status"], "passed")
            self.assertEqual(raw["automation"]["verification"]["used"], 2)
            self.assertEqual(len(raw["automation"]["executions"]), 5)
            totals = prep._monitor_budget(raw)["totals"]
            self.assertEqual(totals["tokens"]["used"], 342)
            self.assertEqual(totals["target_runs"]["used"], 4)
        known = self.root / "knowledge" / "S-2.yaml"
        known.parent.mkdir(exist_ok=True)
        known.write_text("answer: leaked", encoding="utf-8")
        command = run_cli("experiment", "arms", "next", "--state", pair["state"])
        self.assertIn("E_INPUT_DRIFT", command.stderr)
        with self.assertRaisesRegex(prep.PrepError, "已收录"):
            prep.action_design_start(self.root, self.base, {"draft": draft})


    def test_workbench_rejects_changed_policy_and_sample(self):
        result = prep.action_generate(self.root, self.base, {"draft": self.draft()})
        self.assertTrue(result["ok"], result.get("errors"))
        policy = self.root / result["files"]["policy"]
        original = policy.read_bytes()
        policy.write_bytes(original + b"# changed\\n")
        payload = {"prepId": result["id"], "mode": "assisted"}
        denied = prep.action_run_start(self.root, self.base, payload)
        self.assertIn("E_INPUT_DRIFT", str(denied.get("errors")))
        policy.write_bytes(original)
        started = prep.action_run_start(self.root, self.base, payload)
        self.assertTrue(started["ok"], started.get("errors"))
        sample = self.root / "eval" / "samples" / "S-1.yaml"
        sample.write_text(SAMPLE.replace("路由命中测试样本", "新样本"), encoding="utf-8")
        next_action = run_cli("experiment", "arms", "next", "--state", started["run"]["state"])
        self.assertNotEqual(next_action.returncode, 0)
        self.assertIn("E_INPUT_DRIFT", next_action.stderr)

    def test_report_history_lists_and_reads_verified_report(self):
        from evolve import eval_boundary
        boundary = eval_boundary.create(
            self.root, self.base, kind="search", experiment_id="EX-report",
            definition={"target": "skill", "component": "diagnose.routing_hints"})
        folder = self.base / "workspace" / "prep" / "auto-report"
        folder.mkdir(parents=True)
        (folder / "run.json").write_text(json.dumps({
            "event_id": "E-1", "experiment_id": "EX-report"}), encoding="utf-8")
        facts = {
            "schema": 1, "experiment": "EX-report", "eventId": "E-1", "title": "路由实验",
            "target": "skill", "component": "diagnose.routing_hints", "stop": "complete",
            "generatedAt": "2026-01-01T00:00:00+00:00", "boundaryId": boundary["id"],
            "policyHash": "policy", "usage": {"values": {}, "missing": []},
            "arms": [{
                "name": "gepa", "loop": "gepa", "stop": "complete", "versions": 2,
                "complete": 2, "best": "c1", "score": 1.0, "delta": 0.5,
                "up": ["S-1"], "down": [], "rejected": [],
                "changes": [{"id": "c1", "parent": "seed", "files": ["skills/diagnose/SKILL.md"],
                             "delta": 0.5}],
            }],
        }
        facts["arms"][0]["comparison"] = {"models": ["test-model"], "searchTokens": 34}
        (folder / "report.generated.json").write_text(
            json.dumps(facts, ensure_ascii=False), encoding="utf-8")
        listed = prep.action_report_history(self.root, self.base, {"includeChanges": True})
        self.assertTrue(listed["ok"], listed)
        self.assertEqual(len(listed["items"]), 1)
        self.assertEqual(listed["items"][0]["prepId"], "auto-report")
        self.assertIn("skills/diagnose/SKILL.md", listed["items"][0]["files"])
        self.assertNotIn("comparison", listed["items"][0])
        analysis = prep.action_report_history(self.root, self.base, {"analysis": True})
        self.assertEqual(analysis["items"][0]["comparison"], facts["arms"][0]["comparison"])
        self.assertEqual(analysis["items"][0]["best"], "c1")
        selected = prep.action_report_history(self.root, self.base, {"prepId": "auto-report"})
        self.assertTrue(selected["ok"], selected)
        self.assertIn("# 实验结果", selected["report"])
        self.assertTrue(selected["path"].endswith("report.generated.md"))
        eval_boundary.invalidate(boundary, code="E_EVAL_INTEGRITY", message="changed")
        with self.assertRaises(prep.PrepError):
            prep.action_report_history(self.root, self.base, {"prepId": "auto-report"})

    def test_metric_review_uses_existing_calibration_and_requires_confirmed_digest(self):
        labels = {"scores": [{"id": "A", "score": 0}, {"id": "B", "score": 1},
                             {"id": "C", "score": 1}]}
        computed = prep.action_metric_review(self.root, self.base, {
            "name": "new_metric", "version": "v1", "human": labels, "judge": labels})
        review = computed["review"]
        self.assertTrue(review["passed"])
        self.assertEqual(review["n"], 3)
        self.assertEqual(review["agreement"], 1.0)
        self.assertEqual(review["status"], "exploration")
        self.assertFalse((self.base / "workspace" / "metric-reviews").exists())
        with self.assertRaisesRegex(prep.PrepError, "证据已变化"):
            prep.action_metric_review(self.root, self.base, {
                "name": "new_metric", "version": "v1", "human": labels, "judge": labels,
                "approve": True, "digest": "stale"})
        approved = prep.action_metric_review(self.root, self.base, {
            "name": "new_metric", "version": "v1", "human": labels, "judge": labels,
            "approve": True, "digest": review["digest"]})
        self.assertEqual(approved["review"]["status"], "review_requested")
        saved = self.base / "workspace" / "metric-reviews" / (review["digest"] + ".json")
        self.assertTrue(saved.is_file())

    def test_generate_bundle_and_spec(self):
        data = prep.action_generate(self.root, self.base, {"draft": self.draft()})
        self.assertTrue(data["ok"], data.get("errors"))
        bundle = self.root / data["dir"]
        spec = yaml.safe_load((bundle / "experiment.yaml").read_text(encoding="utf-8"))
        ExperimentSpec.from_dict(spec).validate()
        self.assertEqual(spec["target"], "skill")
        self.assertEqual(spec["component"], "diagnose.routing_hints")
        self.assertEqual(spec["arms"][0]["loop"], "gepa")
        self.assertEqual(spec["samples"]["eval"], ["S-1"])
        manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema"], "rsi-prep-v1")
        self.assertEqual(manifest["seedSha256"], prep.sha256_text(SKILL))
        self.assertTrue((bundle / "AGENT-TASK.md").is_file())
        self.assertIn("实验任务", data["task"])
        self.assertIn("arms init", data["commands"]["init"])

    def test_generate_auto_multifile_seed_from_scope(self):
        (self.root / "scripts").mkdir(parents=True, exist_ok=True)
        (self.root / "scripts" / "src_fetch.py").write_text("timeout = 30\n", encoding="utf-8")
        catalog = self.root / "source-catalog.d"
        catalog.mkdir(parents=True, exist_ok=True)
        (catalog / "cann.yaml").write_text("id: cann\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.root), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(self.root), "config", "user.email",
                        "prep@example.com"], check=True)
        subprocess.run(["git", "-C", str(self.root), "config", "user.name", "Prep"], check=True)
        subprocess.run(["git", "-C", str(self.root), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.root), "commit", "-qm", "prep fixture"], check=True)
        draft = self.draft(
            scopeRegions=["diagnose.routing_hints", "tooling.source_fetch"])
        draft.pop("seed", None)
        data = prep.action_generate(self.root, self.base, {"draft": draft})
        self.assertTrue(data["ok"], data.get("errors"))
        spec = data["spec"]
        self.assertEqual(spec["seed_text"], "")
        self.assertEqual(
            set(spec["seed_files"]),
            {"skills/diagnose/SKILL.md", "scripts/src_fetch.py",
             "source-catalog.d/cann.yaml"})
        self.assertEqual(len(spec["seed_meta"]["regions"]), 2)
        experiment = ExperimentSpec.from_dict(spec).validate()
        session = ExperimentSession(experiment)
        action = session.next_action()
        self.assertEqual(action["action"]["kind"], "evaluate")
        self.assertEqual(action["action"]["files"], spec["seed_files"])
        restored = ExperimentSession.from_dict(session.to_dict())
        self.assertEqual(restored.to_dict()["spec"]["seed_files"], spec["seed_files"])

    def test_goal_preset_freezes_policy_and_exploration_without_global_write(self):
        before = (self.root / "sleuth.config.yaml").read_bytes()
        draft = self.draft(goalPreset="calls", confirmMaterials=True)
        data = prep.action_generate(self.root, self.base, {"draft": draft})
        self.assertTrue(data["ok"], data.get("errors"))
        bundle = self.root / data["dir"]
        policy = yaml.safe_load((bundle / "policy.yaml").read_text(encoding="utf-8"))
        self.assertEqual(policy["cost"]["primary_dimension"], "calls")
        self.assertEqual(policy["cost"]["delta"], 0)
        self.assertEqual(policy["cost"]["epsilon"], 0.1)
        self.assertFalse(data["manifest"]["exploratory"])
        self.assertEqual(data["spec"]["workbench"]["goalPreset"], "calls")
        self.assertEqual((self.root / "sleuth.config.yaml").read_bytes(), before)
        reopened = prep.action_prep_load(self.root, self.base, {"id": data["id"], "reuse": False})
        self.assertEqual(reopened["draft"]["experimentName"], data["id"])
        self.assertEqual(reopened["draft"]["goalPreset"], "calls")
        copied = prep.action_prep_load(self.root, self.base, {"id": data["id"]})
        self.assertIn("-reuse-", copied["draft"]["experimentName"])
        explored = prep.action_generate(self.root, self.base, {"draft": self.draft(
            experimentName="custom-explore")})
        self.assertTrue(explored["manifest"]["exploratory"])
        self.assertIn("不能据此直接采纳", explored["task"])
        with self.assertRaisesRegex(prep.PrepError, "未知的实验目标"):
            prep._draft_policy(self.root, self.draft(goalPreset="unknown"))

    def test_sample_answers_require_scoring_role_and_output_lock(self):
        sample = self.root / "eval" / "samples" / "S-1.yaml"
        marker = "ANSWER-MARKER-936"
        text = SAMPLE.replace("purpose: regression", "purpose: evaluation").replace(
            "resolution: 修复路由", "resolution: 修复路由 " + marker)
        for purpose in ("evaluation", "test", "holdout"):
            sample.write_text(text.replace("purpose: evaluation", "purpose: " + purpose),
                              encoding="utf-8")
            for role in (None, "viewer", "designer", "diagnostician", "optimizer"):
                payload = {"kind": "sample", "id": "S-1"}
                if role:
                    payload["role"] = role
                data = prep.action_read(self.root, self.base, payload)["sample"]
                self.assertTrue(data["path"])
                self.assertEqual(data["version"], "未记录")
                self.assertNotIn("expected", data)
                self.assertNotIn("rubric", data)
                self.assertNotIn("expectedKeys", data)
                self.assertNotIn(marker, json.dumps(data, ensure_ascii=False))
                self.assertIsNone(data["contentDigest"])
                self.assertIsNone(data["fileSha256"])
                self.assertIn("受保护", data["digestAccess"])
            with self.assertRaisesRegex(prep.PrepError, "输出锁定"):
                prep.action_read(self.root, self.base,
                                 {"kind": "sample", "id": "S-1", "role": "scorer"})
            with self.assertRaisesRegex(prep.PrepError, "输出锁定"):
                prep.action_read(self.root, self.base, {
                    "kind": "sample", "id": "S-1", "role": "scorer",
                    "outputLocked": True, "outputSha256": "bad",
                })
            readable = prep.action_read(self.root, self.base, {
                "kind": "sample", "id": "S-1", "role": "scorer",
                "outputLocked": True, "outputSha256": "a" * 64,
            })["sample"]
            self.assertIn("resolution", readable["expected"])
            self.assertIn(marker, readable["expected"]["resolution"])
            self.assertTrue(readable["contentDigest"])
            self.assertEqual(readable["contentDigest"], readable["currentDigest"])
            self.assertEqual(readable["fileSha256"],
                             hashlib.sha256(sample.read_bytes()).hexdigest())
        with self.assertRaisesRegex(prep.PrepError, "未知的样本读取角色"):
            prep.action_read(self.root, self.base,
                             {"kind": "sample", "id": "S-1", "role": "someone"})

    def test_judge_preview_checks_location_scope_size_and_digest(self):
        judge = self.root / "judge.json"
        judge.write_text('{"meta": {"agent": "demo"}, "candidate": {"S-1": 1}}',
                         encoding="utf-8")
        digest = hashlib.sha256(judge.read_bytes()).hexdigest()
        store = open_store(self.base)
        store.append("experiment", {
            "experiment": {
                "judge_sha256": digest,
                "validation": {"input": {"judge": str(judge)}},
            },
        }, experiment_id="EX-J")
        event_id = next(row["event_id"] for row in store.read()
                        if row.get("experiment_id") == "EX-J"
                        and row.get("kind") == "experiment")
        ok = prep.action_judge_preview(self.root, self.base, {"eventId": event_id})
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["status"], "ok")
        self.assertIn("demo", ok["text"])
        judge.write_text('{"meta": {"agent": "changed"}}', encoding="utf-8")
        changed = prep.action_judge_preview(self.root, self.base, {"eventId": event_id})
        self.assertEqual(changed["status"], "digest_mismatch")
        self.assertIsNone(changed["text"])
        outside = self.root.parent / (self.root.name + "-outside-judge.json")
        outside.write_text("{}", encoding="utf-8")
        self.addCleanup(lambda: outside.unlink(missing_ok=True))
        store.append("experiment", {
            "experiment": {
                "judge_sha256": hashlib.sha256(outside.read_bytes()).hexdigest(),
                "validation": {"input": {"judge": str(outside)}},
            },
        }, experiment_id="EX-OUTSIDE")
        outside_event = next(row["event_id"] for row in store.read()
                             if row.get("experiment_id") == "EX-OUTSIDE"
                             and row.get("kind") == "experiment")
        blocked = prep.action_judge_preview(self.root, self.base, {"eventId": outside_event})
        self.assertEqual(blocked["status"], "outside_root")
        self.assertIsNone(blocked["text"])

        bad_event = prep.action_judge_preview(self.root, self.base, {"eventId": "bad;event"})
        self.assertFalse(bad_event["ok"])
        self.assertEqual(bad_event["reason"], "bad_event")
        missing = prep.action_judge_preview(self.root, self.base, {"eventId": "missing"})
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["reason"], "not_found")

        store.append("experiment", {
            "experiment": {
                "validation": {"input": {"judge": str(self.root / "missing-judge.json")}},
            },
        }, experiment_id="EX-MISSING-JUDGE")
        missing_event = next(row["event_id"] for row in store.read()
                             if row.get("experiment_id") == "EX-MISSING-JUDGE"
                             and row.get("kind") == "experiment")
        missing = prep.action_judge_preview(self.root, self.base, {"eventId": missing_event})
        self.assertEqual(missing["status"], "missing")

        judge.write_text('{"meta": {"agent": "nohash"}}', encoding="utf-8")
        store.append("experiment", {
            "experiment": {
                "validation": {"input": {"judge": str(judge)}},
            },
        }, experiment_id="EX-NO-JUDGE-SHA")
        no_sha_event = next(row["event_id"] for row in store.read()
                            if row.get("experiment_id") == "EX-NO-JUDGE-SHA"
                            and row.get("kind") == "experiment")
        no_sha = prep.action_judge_preview(self.root, self.base, {"eventId": no_sha_event})
        self.assertEqual(no_sha["status"], "digest_missing")

        large = self.root / "large-judge.json"
        large.write_bytes(b"x" * (prep.JUDGE_PREVIEW_LIMIT + 1))
        store.append("experiment", {
            "experiment": {
                "judge_sha256": hashlib.sha256(large.read_bytes()).hexdigest(),
                "validation": {"input": {"judge": str(large)}},
            },
        }, experiment_id="EX-LARGE-JUDGE")
        large_event = next(row["event_id"] for row in store.read()
                           if row.get("experiment_id") == "EX-LARGE-JUDGE"
                           and row.get("kind") == "experiment")
        too_large = prep.action_judge_preview(self.root, self.base, {"eventId": large_event})
        self.assertEqual(too_large["status"], "too_large")
        self.assertIsNone(too_large["text"])

    def test_list_and_load_prep_bundle(self):
        generated = prep.action_generate(self.root, self.base, {"draft": self.draft()})
        self.assertTrue(generated["ok"], generated.get("errors"))
        listed = prep.action_preps(self.root, self.base)
        self.assertTrue(listed["ok"])
        row = next(item for item in listed["preps"]
                   if item["id"] == "prep-gepa-test")
        self.assertEqual(row["kind"], "experiment")
        self.assertEqual(row["loop"], "gepa")
        self.assertFalse(row["broken"])
        loaded = prep.action_prep_load(self.root, self.base, {"id": "prep-gepa-test"})
        self.assertTrue(loaded["ok"], loaded.get("errors"))
        draft = loaded["draft"]
        self.assertEqual(draft["loop"], "gepa")
        self.assertEqual(draft["recipe"], "gepa-default")
        self.assertEqual(draft["samples"]["eval"], ["S-1"])
        self.assertEqual(draft["goal"], "验证路由提示改写")
        self.assertEqual(draft["userRules"], ["不修改 phase 与工具"])
        self.assertIn("-reuse-", draft["experimentName"])
        self.assertIn("实验任务", loaded["package"]["task"])
        self.assertIn("arms init", loaded["package"]["commands"]["init"])

    def test_list_and_load_policy_bundle(self):
        scenario = self.root / "scenario.json"
        scenario.write_text(json.dumps({
            "target_kind": "skill",
            "target_component": "diagnose.routing_hints",
            "samples": ["S-1"],
            "candidates": [{
                "draft": {
                    "target_kind": "skill",
                    "target_component": "diagnose.routing_hints",
                    "summary": "candidate",
                    "expected": "路由命中",
                    "risk": "无",
                    "rollback": "恢复原文",
                    "change": {"files": ["skills/diagnose/SKILL.md"],
                               "diff": "+ 路由提示"},
                },
                "scores": {"S-1": 1, "objective": 1, "correct": 1},
            }],
            "alphaevolve": {"objective": "objective", "correctness": "correct",
                            "dimensions": {}, "seed": 0},
        }), encoding="utf-8")
        draft = self.draft(algorithmKind="policy", policyId="alphaevolve",
                           scenarioPath="scenario.json", loop="", recipe="",
                           seed={}, samples={})
        auto = {"goal": "筛选提案", "loop": "alphaevolve", "scenarioPath": "scenario.json"}
        preview = prep.ACTIONS["plan"](self.root, self.base, {"draft": auto})
        self.assertTrue(preview["preview"])
        self.assertFalse((self.base / "workspace" / "prep").exists())
        task = prep.action_design_start(self.root, self.base, {"draft": dict(auto, plan=preview["plan"])})
        self.assertIn("--policy alphaevolve", task["commands"]["run"])
        bundle = Path(task["absolute"])
        archive = bundle / "proposals.jsonl"
        run = run_cli("experiment", "search", "--root", str(self.root), "--scenario",
                      str(bundle / "scenario.json"), "--policy", "alphaevolve", "--archive", str(archive))
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertTrue(json.loads(run.stdout)["selected"])
        self.assertTrue(archive.is_file())
        with self.assertRaises(prep.PrepError):
            prep.action_design_start(self.root, self.base, {"draft": dict(auto, plan=dict(
                preview["plan"], scenarioDigest="changed"))})
        generated = prep.action_generate(self.root, self.base, {"draft": draft})
        self.assertTrue(generated["ok"], generated.get("errors"))
        listed = prep.action_preps(self.root, self.base)
        row = next(item for item in listed["preps"]
                   if item["id"] == generated["id"])
        self.assertEqual(row["kind"], "policy")
        loaded = prep.action_prep_load(self.root, self.base,
                                       {"id": generated["id"]})
        self.assertTrue(loaded["ok"], loaded.get("errors"))
        self.assertEqual(loaded["draft"]["algorithmKind"], "policy")
        self.assertEqual(loaded["draft"]["policyId"], "alphaevolve")
        self.assertIn("--policy alphaevolve", loaded["package"]["commands"]["run"])

    def test_broken_prep_is_listed_but_not_loadable(self):
        broken = self.base / "workspace" / "prep" / "broken-pack"
        broken.mkdir(parents=True)
        (broken / "AGENT-TASK.md").write_text("x", encoding="utf-8")
        listed = prep.action_preps(self.root, self.base)
        row = next(item for item in listed["preps"]
                   if item["id"] == "broken-pack")
        self.assertTrue(row["broken"])
        loaded = prep.action_prep_load(self.root, self.base, {"id": "broken-pack"})
        self.assertFalse(loaded["ok"])
        self.assertTrue(loaded["errors"])

    def test_reapo_prep_adds_eval_role_and_recipe(self):
        # 固定 train 角色的循环不接受 regression/test 训练样本；用 evaluation 样本。
        train = self.root / "eval" / "samples" / "S-1.yaml"
        train.write_text(SAMPLE.replace("purpose: regression", "purpose: evaluation"),
                         encoding="utf-8")
        sample = self.root / "eval" / "samples" / "S-2.yaml"
        sample.write_text(SAMPLE.replace("id: S-1", "id: S-2").replace(
            "purpose: regression", "purpose: evaluation").replace(
            "github/example/repo#1", "github/example/repo#2"), encoding="utf-8")
        draft = self.draft(loop="reapo", recipe="reapo-default",
                           samples={"train": ["S-1"], "eval": ["S-2"]},
                           override={"params": {}, "budget": {"target_runs": 3},
                                     "seed": 0})
        effective = prep.action_effective(self.root, self.base, {"draft": draft})
        self.assertTrue(effective["ok"], effective.get("errors"))
        self.assertEqual(effective["loop"], "reapo")
        self.assertEqual(effective["params"]["rounds"], 3)
        materials = prep.action_materials(self.root, self.base, {"draft": draft})
        ids = {row["id"]: row["status"] for row in materials["materials"]}
        self.assertEqual(ids["train"], "prepared")
        self.assertEqual(ids["eval"], "prepared")
        generated = prep.action_generate(self.root, self.base, {"draft": draft})
        self.assertTrue(generated["ok"], generated.get("errors"))
        spec = yaml.safe_load((self.root / generated["files"]["experiment"])
                              .read_text(encoding="utf-8"))
        self.assertEqual(spec["arms"][0]["loop"], "reapo")
        self.assertEqual(spec["arms"][0]["recipe"], "reapo-default")
        self.assertIn("--kind optimize", generated["commands"]["applyOptimize"])

    def test_reapo_prep_rejects_regression_train_sample(self):
        eval_sample = self.root / "eval" / "samples" / "S-2.yaml"
        eval_sample.write_text(SAMPLE.replace("id: S-1", "id: S-2").replace(
            "purpose: regression", "purpose: evaluation").replace(
            "github/example/repo#1", "github/example/repo#2"), encoding="utf-8")
        draft = self.draft(loop="reapo", recipe="reapo-default",
                           samples={"train": ["S-1"], "eval": ["S-2"]},
                           override={"params": {}, "budget": {"target_runs": 3},
                                     "seed": 0})
        result = prep.action_generate(self.root, self.base, {"draft": draft})
        self.assertFalse(result["ok"])
        self.assertTrue(any("regression" in item or "隔离" in item
                            for item in result["errors"]))

    def test_generate_policy_snapshot_commands_and_no_overwrite(self):
        first = prep.action_generate(self.root, self.base, {"draft": self.draft()})
        self.assertTrue(first["ok"], first.get("errors"))
        bundle = self.root / first["dir"]
        self.assertTrue((bundle / "policy.yaml").is_file())
        self.assertIn("--policy", first["commands"]["init"])
        self.assertIn("--kind reflect", first["commands"]["applyReflect"])
        self.assertIn("--kind merge", first["commands"]["applyMerge"])
        self.assertIn("--actor", first["commands"]["handoff"])
        self.assertIn("--samples <样本文件路径>", first["commands"]["handoff"])
        again = prep.action_generate(self.root, self.base, {"draft": self.draft()})
        self.assertTrue(again["ok"], again.get("errors"))
        self.assertTrue(again.get("reused"))
        self.assertEqual(again["id"], first["id"])
        different = prep.action_generate(self.root, self.base, {
            "draft": self.draft(goal="另一个目标")})
        self.assertFalse(different["ok"])
        self.assertTrue(different.get("exists"))
        (bundle / "state.json").write_text("{}", encoding="utf-8")
        forced = prep.action_generate(self.root, self.base, {
            "draft": self.draft(overwrite=True)})
        self.assertTrue(forced["ok"], forced.get("errors"))
        self.assertFalse((bundle / "state.json").exists())

    def test_generate_rejects_test_purpose_sample(self):
        path = self.root / "eval" / "samples" / "T-9.yaml"
        path.write_text(SAMPLE.replace("id: S-1", "id: T-9")
                        .replace("purpose: regression", "purpose: test"),
                        encoding="utf-8")
        draft = self.draft(samples={"eval": ["T-9"]})
        result = prep.action_generate(self.root, self.base, {"draft": draft})
        self.assertFalse(result["ok"])
        self.assertTrue(any("test" in item for item in result["errors"]))

    def test_generate_non_native_policy_card(self):
        scenario = {
            "target_kind": "skill",
            "samples": ["S-1"],
            "candidates": [{
                "draft": {
                    "target_kind": "skill",
                    "target_component": "diagnose.routing_hints",
                    "summary": "candidate",
                    "expected": "路由命中",
                    "risk": "无",
                    "rollback": "恢复原文",
                    "change": {"files": ["skills/diagnose/SKILL.md"],
                               "diff": "+ 路由提示"},
                },
                "scores": {"S-1": 1, "objective": 1, "correct": 1},
            }],
        }
        (self.root / "scenario.json").write_text(
            json.dumps(scenario), encoding="utf-8")
        draft = self.draft(algorithmKind="policy", policyId="alphaevolve",
                           scenarioPath="scenario.json", loop="", recipe="",
                           seed={}, samples={})
        generated = prep.action_generate(self.root, self.base, {"draft": draft})
        self.assertTrue(generated["ok"], generated.get("errors"))
        self.assertEqual(generated["kind"], "policy")
        self.assertIn("scenario.json", generated["files"]["scenario"])
        self.assertIn("--policy alphaevolve", generated["commands"]["run"])
        self.assertIn("AGENT-TASK", generated["files"]["task"])

    def test_generate_rejects_control_recipe_as_primary(self):
        data = prep.action_generate(self.root, self.base, {
            "draft": self.draft(loop="baseline", recipe="control")})
        self.assertFalse(data["ok"])
        self.assertTrue(any("control" in item for item in data["errors"]))

    def test_generate_rejects_missing_materials(self):
        data = prep.action_generate(self.root, self.base, {
            "draft": self.draft(seed={}, samples={})})
        self.assertFalse(data["ok"])
        self.assertTrue(any("样本" in item or "候选文本" in item
                            for item in data["errors"]))

    def test_generate_and_record_chain(self):
        """从生成的 spec 建状态、确定性驱动、写搜索记录，再经 open_store 读出。"""
        generated = prep.action_generate(self.root, self.base, {"draft": self.draft()})
        self.assertTrue(generated["ok"], generated.get("errors"))
        spec_path = self.root / generated["files"]["experiment"]
        state = self.root / "chain-state.json"
        policy_path = self.root / generated["files"]["policy"]
        init = run_cli("experiment", "arms", "init", "--spec", str(spec_path),
                       "--state", str(state), "--root", str(self.root),
                       "--policy", str(policy_path))
        self.assertEqual(init.returncode, 0, init.stderr)
        data = json.loads(state.read_text(encoding="utf-8"))
        session = ExperimentSession.from_dict(data)

        def scorer(action):
            if action["kind"] == "evaluate":
                return {"score": 0.2, "feedback": "", "memory_disabled": True, "memory_used": False}
            if action["kind"] == "reflect":
                return {"text": "better routing text"}
            if action["kind"] == "merge":
                return {"text": action["proposals"][0]}
            raise AssertionError(action["kind"])

        for _ in range(500):
            pending = session.next_action()
            if pending.get("kind") == "stop":
                break
            reply = scorer(pending["action"])
            if pending.get("eval") and pending["action"].get("kind") == "evaluate":
                reply = dict(reply, candidate=dict(pending.get("candidate") or {}))
            session.apply(pending, reply)
        state.write_text(json.dumps(session.to_dict(), ensure_ascii=False, indent=2),
                         encoding="utf-8")
        result = run_cli("experiment", "arms", "result", "--state", str(state),
                         "--root", str(self.root))
        self.assertEqual(result.returncode, 0, result.stderr)
        store = open_store(self.base)
        events = [row for row in store.read("experiment")
                  if (row.get("data") or {}).get("phase") == "search"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["experiment_id"], "prep-gepa-test")
        self.assertTrue(events[0]["data"]["candidates"])

    def test_runs_lists_in_progress_prepared_run(self):
        generated = prep.action_generate(self.root, self.base, {"draft": self.draft()})
        self.assertTrue(generated["ok"], generated.get("errors"))
        bundle = self.root / generated["dir"]
        spec_path = self.root / generated["files"]["experiment"]
        policy_path = self.root / generated["files"]["policy"]
        state = bundle / "state.json"
        init = run_cli("experiment", "arms", "init", "--spec", str(spec_path),
                       "--state", str(state), "--root", str(self.root),
                       "--policy", str(policy_path), "--actor", "alice",
                       "--purpose", "跑一轮 gepa")
        self.assertEqual(init.returncode, 0, init.stderr)
        run = json.loads((bundle / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(run["schema"], "rsi-run-registration-v1")
        self.assertEqual(run["prep_id"], "prep-gepa-test")
        self.assertEqual(json.loads(state.read_text(encoding="utf-8"))["prep"]["id"],
                         "prep-gepa-test")

        # 走两步再留一个 pending：面板据此区分正在跑哪一臂、等的是哪类动作。
        session = ExperimentSession.from_dict(
            json.loads(state.read_text(encoding="utf-8")))
        for _ in range(2):
            pending = session.next_action()
            if pending.get("kind") == "stop":
                break
            action = pending["action"]
            result = ({"score": 0.2, "feedback": "", "memory_disabled": True, "memory_used": False}
                      if action["kind"] == "evaluate" else {"text": "更好的路由提示"})
            session.apply(pending, result)
        self.assertTrue(session.next_action().get("action"))
        state.write_text(json.dumps(session.to_dict(), ensure_ascii=False, indent=2),
                         encoding="utf-8")

        data = prep.action_runs(self.root, self.base)
        self.assertEqual(data["source"]["base"], str(self.base))
        self.assertTrue(data["generated_at"].endswith("+00:00"))
        self.assertEqual(len(data["runs"]), 1)
        row = data["runs"][0]
        self.assertEqual(row["prepId"], "prep-gepa-test")
        self.assertEqual(Path(row["state"]), state.resolve())
        self.assertEqual(row["phase"], "arm")
        self.assertEqual(row["arm"], "gepa")
        self.assertEqual(row["loop"], "gepa")
        self.assertEqual(row["armIndex"], 0)
        self.assertEqual(row["armCount"], 1)
        self.assertEqual(row["pendingKind"], "evaluate")
        self.assertGreaterEqual(row["decisions"], 1)
        self.assertEqual(row["budget"],
                         {"gepa": {"target_runs": 4, "worker_calls": None, "tokens": None,
                                   "used": {"target_runs": 1, "worker_calls": 1}}})
        self.assertEqual(row["datasetRoles"], {"eval": ["S-1"]})
        self.assertEqual(row["target"], "skill")
        self.assertEqual(row["component"], "diagnose.routing_hints")
        self.assertIsInstance(row["startedEpoch"], float)
        self.assertIsNone(row["stateError"])
        self.assertIsNone(row["finishedAt"])
        self.assertIsNone(row["eventId"])

    def test_run_session_bind_records_agent_session(self):
        generated = prep.action_generate(self.root, self.base, {"draft": self.draft()})
        self.assertTrue(generated["ok"], generated.get("errors"))
        bundle = self.root / generated["dir"]
        state = bundle / "state.json"
        init = run_cli("experiment", "arms", "init",
                       "--spec", str(self.root / generated["files"]["experiment"]),
                       "--state", str(state), "--root", str(self.root),
                       "--policy", str(self.root / generated["files"]["policy"]))
        self.assertEqual(init.returncode, 0, init.stderr)
        session_id = "01a2831a-6217-70e0-b084-2a1216ef0482"
        bound = prep.action_run_session_bind(self.root, self.base, {
            "prepId": "prep-gepa-test", "agentSessionId": session_id})
        self.assertTrue(bound["ok"])
        self.assertEqual(bound["run"]["agentSessionId"], session_id)
        self.assertIsNotNone(bound["run"]["agentSessionBoundAt"])
        runs = prep.action_runs(self.root, self.base)
        self.assertEqual(runs["runs"][0]["agentSessionId"], session_id)
        bad = prep.action_run_session_bind(self.root, self.base, {
            "prepId": "prep-gepa-test", "agentSessionId": "bad/id"})
        self.assertFalse(bad["ok"])
        missing = prep.action_run_session_bind(self.root, self.base, {
            "prepId": "missing", "agentSessionId": session_id})
        self.assertFalse(missing["ok"])

    def test_runs_reports_state_outside_checkout_and_skips_broken_run(self):
        generated = prep.action_generate(self.root, self.base, {"draft": self.draft()})
        self.assertTrue(generated["ok"], generated.get("errors"))
        bundle = self.root / generated["dir"]
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        run = {
            "schema": "rsi-run-registration-v1",
            "prep_id": "prep-gepa-test",
            "spec": str((bundle / "experiment.yaml").resolve()),
            "state": str(Path(outside.name) / "state.json"),
            "decisions": "",
            "root": str(self.root),
            "started_at": "2026-12-09T01:02:03+00:00",
            "finished_at": None,
            "event_id": None,
            "stop_reason": None,
        }
        (bundle / "run.json").write_text(json.dumps(run), encoding="utf-8")
        broken = self.base / "workspace" / "prep" / "prep-broken"
        broken.mkdir(parents=True)
        (broken / "run.json").write_text("{not json", encoding="utf-8")

        data = prep.action_runs(self.root, self.base)
        self.assertEqual(len(data["runs"]), 1)
        row = data["runs"][0]
        self.assertEqual(row["phase"], "unknown")
        self.assertIn("不在检出", row["stateError"])
        self.assertEqual(row["decisions"], 0)

    def test_run_monitor_returns_candidate_tree_events_and_increments(self):
        generated = prep.action_generate(self.root, self.base, {"draft": self.draft()})
        self.assertTrue(generated["ok"], generated.get("errors"))
        bundle = self.root / generated["dir"]
        state = bundle / "state.json"
        init = run_cli("experiment", "arms", "init",
                       "--spec", str(self.root / generated["files"]["experiment"]),
                       "--state", str(state), "--root", str(self.root),
                       "--policy", str(self.root / generated["files"]["policy"]),
                       "--actor", "alice", "--purpose", "monitor test")
        self.assertEqual(init.returncode, 0, init.stderr)

        text_file = self.root / "reflect.txt"
        text_file.write_text("improved routing text", encoding="utf-8")
        applied = 0
        while applied < 2:
            pending = json.loads(run_cli("experiment", "arms", "next",
                                         "--state", str(state)).stdout)
            if pending.get("kind") == "stop":
                break
            action = pending["action"]
            if action["kind"] == "evaluate":
                result = run_cli("experiment", "arms", "apply", "--state", str(state),
                                 "--kind", "evaluate", "--memory-disabled", "--score", "0.25",
                                 "--feedback", "missing route", "--tokens", "50")
            elif action["kind"] == "reflect":
                result = run_cli("experiment", "arms", "apply", "--state", str(state),
                                 "--kind", "reflect", "--text-file", str(text_file))
            else:
                self.fail(f"unexpected action {action!r}")
            self.assertEqual(result.returncode, 0, result.stderr)
            applied += 1
        self.assertEqual(applied, 2)

        first = prep.action_run_monitor(self.root, self.base, {
            "prepId": "prep-gepa-test", "runId": "prep-gepa-test"})
        self.assertTrue(first["ok"], first)
        self.assertEqual(first["experimentId"], "prep-gepa-test")
        self.assertEqual(first["runId"], "prep-gepa-test")
        self.assertTrue(first["full"])
        self.assertTrue(first["candidates"])
        seed = next(item for item in first["candidates"] if item["candidateId"] == "seed")
        child = next(item for item in first["candidates"] if item["candidateId"] != "seed")
        self.assertEqual(seed["parentIds"], [])
        self.assertEqual(child["parentIds"], ["seed"])
        self.assertTrue(any(item["isBest"] for item in first["candidates"]))
        self.assertIn("totals", first["budget"])
        self.assertIn("target_runs", first["budget"]["totals"])
        self.assertTrue(first["events"])
        kinds = [item["kind"] for item in first["events"]]
        self.assertIn("run_started", kinds)
        self.assertIn("evaluate", kinds)
        self.assertIn("reflect", kinds)
        self.assertTrue(first["evaluations"])
        self.assertTrue(first["nextCursor"].isdigit())

        # 再做一个动作，再用旧游标查询：只返回新事件。
        pending = json.loads(run_cli("experiment", "arms", "next",
                                     "--state", str(state)).stdout)
        if pending.get("kind") != "stop":
            self.assertEqual(pending["action"]["kind"], "evaluate")
            result = run_cli("experiment", "arms", "apply", "--state", str(state),
                             "--kind", "evaluate", "--memory-disabled", "--score", "0.5")
            self.assertEqual(result.returncode, 0, result.stderr)
        second = prep.action_run_monitor(self.root, self.base, {
            "prepId": "prep-gepa-test", "runId": "prep-gepa-test",
            "cursor": first["nextCursor"]})
        self.assertTrue(second["ok"], second)
        self.assertFalse(second["full"])
        self.assertFalse(second["cursorReset"])
        old_seqs = {item["seq"] for item in first["events"]}
        self.assertTrue(second["events"], "新动作应产生新事件")
        self.assertTrue(all(item["seq"] not in old_seqs for item in second["events"]))
        self.assertGreater(int(second["nextCursor"]), int(first["nextCursor"]))

    def test_run_monitor_resets_stale_cursor_and_reads_partial_last_line(self):
        path = self.root / "decisions.jsonl"
        path.write_text('{"loop":"gepa","kind":"evaluate","at":"2026-12-18T00:00:00+00:00"}\n'
                        '{"loop":"gepa","kind":"reflect"}\n'
                        '{"loop":"gepa"', encoding="utf-8")
        data = prep._read_decisions_cursor(path)
        self.assertEqual(len(data["records"]), 2)
        self.assertTrue(data["incomplete"])
        self.assertEqual(data["next"], 2)
        path.write_text(path.read_text(encoding="utf-8") + ',"kind":"control"}\n',
                        encoding="utf-8")
        data = prep._read_decisions_cursor(path)
        self.assertEqual(len(data["records"]), 3)
        self.assertEqual(data["next"], 3)

        generated = prep.action_generate(self.root, self.base, {"draft": self.draft()})
        self.assertTrue(generated["ok"], generated.get("errors"))
        bundle = self.root / generated["dir"]
        state = bundle / "state.json"
        init = run_cli("experiment", "arms", "init",
                       "--spec", str(self.root / generated["files"]["experiment"]),
                       "--state", str(state), "--root", str(self.root),
                       "--policy", str(self.root / generated["files"]["policy"]))
        self.assertEqual(init.returncode, 0, init.stderr)
        reset = prep.action_run_monitor(self.root, self.base, {
            "prepId": "prep-gepa-test", "runId": "prep-gepa-test", "cursor": "999999"})
        self.assertTrue(reset["ok"], reset)
        self.assertTrue(reset["full"])
        self.assertTrue(reset["cursorReset"])
        bad = prep.action_run_monitor(self.root, self.base, {
            "prepId": "missing", "runId": "missing"})
        self.assertFalse(bad["ok"])

    def test_monitor_evaluations_keep_search_and_post_arm_eval_apart(self):
        rows = prep._monitor_evaluations([
            {"seq": 1, "kind": "evaluate", "arm": "gepa", "candidateId": "seed",
             "sampleId": "S-1", "score": 0.0, "eval": False},
            {"seq": 2, "kind": "evaluate", "arm": "gepa", "candidateId": "seed",
             "sampleId": "S-1", "score": 1.0, "eval": True},
        ])
        self.assertEqual(len(rows), 2)
        self.assertEqual({row["scope"] for row in rows}, {"search", "eval"})
        self.assertEqual(len({row["evaluationId"] for row in rows}), 2)

    def test_monitor_status_keeps_last_phase_while_waiting_for_result(self):
        row = {
            "pendingKind": "evaluate", "automationMode": "assisted",
            "agentSessionId": "session-1", "stateError": None,
            "finishedAt": None, "stopReason": None, "waitingApproval": False,
            "paused": False,
        }
        state = {"phase": "arm", "paused": False}
        self.assertEqual(prep._monitor_status(row, state), "waiting_result")
        row["pendingKind"] = None
        self.assertEqual(prep._monitor_status(row, state), "waiting_agent")
        state.update({"phase": "done", "stop_reason": "complete"})
        self.assertEqual(prep._monitor_status(row, state), "completed")

    def test_environment_and_preferences_survive_bundle_restore(self):
        options = {"maxRounds": 4, "tokenTolerance": 0, "tokens": True}
        generated = prep.action_generate(self.root, self.base, {
            "draft": self.draft(optimization=options)})
        self.assertTrue(generated["ok"], generated)
        manifest = json.loads((self.root / generated["dir"] / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["optimization"], options)
        self.assertIn("summary", manifest["environment"]["knowledge"])
        restored = prep.action_prep_load(self.root, self.base, {"id": generated["id"]})
        self.assertTrue(restored["ok"], restored)
        self.assertEqual(restored["draft"]["optimization"], options)

    def test_generate_rejects_candidate_sample(self):
        path = self.root / "eval" / "samples" / "C-1.yaml"
        path.write_text(SAMPLE.replace("id: S-1", "id: C-1")
                        .replace("purpose: regression", "purpose: evaluation")
                        .replace("status: active", "status: candidate"), encoding="utf-8")
        result = prep.action_generate(self.root, self.base, {
            "draft": self.draft(samples={"eval": ["C-1"]})})
        self.assertFalse(result["ok"])
        self.assertTrue(any("不是 active" in item for item in result["errors"]), result["errors"])

    def test_generate_rejects_traversal_and_excluded_explicit_seed_files(self):
        bad = prep.action_generate(self.root, self.base, {"draft": self.draft(
            seed={"kind": "files", "files": {
                "skills/diagnose/SKILL.md/../../eval/holdout.yaml": "x"}})})
        self.assertFalse(bad["ok"])
        self.assertTrue(any("路径不合法" in item for item in bad["errors"]), bad["errors"])
        excluded = prep.action_generate(self.root, self.base, {"draft": self.draft(
            seed={"kind": "files", "files": {"skills/diagnose/SKILL.md": SKILL}},
            scopeExclude=["skills/diagnose/SKILL.md"])})
        self.assertFalse(excluded["ok"])
        self.assertTrue(any("排除规则" in item for item in excluded["errors"]), excluded["errors"])

    def test_run_start_repairs_missing_registration_and_reattaches(self):
        generated = prep.action_generate(self.root, self.base, {"draft": self.draft()})
        self.assertTrue(generated["ok"], generated.get("errors"))
        bundle = self.root / generated["dir"]
        started = prep.action_run_start(self.root, self.base, {
            "prepId": "prep-gepa-test", "mode": "manual"})
        self.assertTrue(started["ok"], started)
        run_path = bundle / "run.json"
        self.assertTrue(run_path.is_file())
        run_path.unlink()
        repaired = prep.action_run_start(self.root, self.base, {
            "prepId": "prep-gepa-test", "mode": "manual"})
        self.assertTrue(repaired["ok"], repaired)
        self.assertTrue(repaired.get("repairedRegistration"))
        self.assertTrue(run_path.is_file())
        again = prep.action_run_start(self.root, self.base, {
            "prepId": "prep-gepa-test", "mode": "manual"})
        self.assertTrue(again["ok"], again)
        self.assertTrue(again.get("alreadyStarted"))

    def test_run_start_rejects_non_active_sample_from_manifest(self):
        generated = prep.action_generate(self.root, self.base, {"draft": self.draft()})
        self.assertTrue(generated["ok"], generated.get("errors"))
        manifest_path = self.root / generated["dir"] / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["sampleEligibility"]["S-1"] = ["evaluation", "candidate"]
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
        result = prep.action_run_start(self.root, self.base, {
            "prepId": "prep-gepa-test", "mode": "manual"})
        self.assertFalse(result["ok"])
        self.assertTrue(any("active" in item for item in result["errors"]), result["errors"])

    def test_runs_and_mount_tolerate_broken_decision_lines(self):
        generated = prep.action_generate(self.root, self.base, {"draft": self.draft()})
        self.assertTrue(generated["ok"], generated.get("errors"))
        started = prep.action_run_start(self.root, self.base, {
            "prepId": "prep-gepa-test", "mode": "manual"})
        self.assertTrue(started["ok"], started)
        bundle = self.root / generated["dir"]
        decisions = bundle / "state.json.decisions.jsonl"
        with decisions.open("a", encoding="utf-8") as handle:
            handle.write('{"kind":"candidate"\n')
            handle.write('{"broken"')
        data = prep.action_runs(self.root, self.base)
        self.assertEqual(len(data["runs"]), 1)
        row = data["runs"][0]
        self.assertTrue(row.get("decisionLogIncomplete"))
        self.assertGreaterEqual(row.get("decisionLogSkipped") or 0, 1)
        mount = prep.action_mount(self.root, self.base, {})
        self.assertTrue(mount["ok"])
        self.assertEqual(len(mount["runs"]), 1)

    def test_run_arm_row_falls_back_to_last_result_and_monitor_has_started_at(self):
        state = {
            "spec": {"arms": [{"name": "gepa", "loop": "gepa"}]},
            "arm_index": 1, "pending": {}, "arm_results": [
                {"arm": "gepa", "loop": "gepa"}],
        }
        arm, loop, _, _ = prep._run_arm_row(state)
        self.assertEqual((arm, loop), ("gepa", "gepa"))
        generated = prep.action_generate(self.root, self.base, {"draft": self.draft()})
        self.assertTrue(generated["ok"], generated.get("errors"))
        started = prep.action_run_start(self.root, self.base, {
            "prepId": "prep-gepa-test", "mode": "manual"})
        self.assertTrue(started["ok"], started)
        monitor = prep.action_run_monitor(self.root, self.base, {
            "prepId": "prep-gepa-test", "runId": "prep-gepa-test"})
        self.assertTrue(monitor["ok"], monitor)
        self.assertIsNotNone(monitor.get("startedAt"))

    def test_monitor_budget_includes_arm_after_eval_tokens(self):
        state = {
            "spec": {"arms": [{"name": "gepa", "loop": "gepa",
                               "budget": {"target_runs": 4}}]},
            "arm_results": [],
            "loop": {"state": {"budget": {"used": {
                "target_runs": 2, "worker_calls": 1, "tokens": 1204}}}},
            "eval_loop": {"state": {"budget": {"used": {
                "target_runs": 1, "worker_calls": 0, "tokens": 756}}}},
        }
        budget = prep._monitor_budget(state)
        self.assertEqual(budget["totals"]["tokens"]["used"], 1960)
        self.assertEqual(budget["totals"]["target_runs"]["used"], 3)

    def test_prep_load_restores_scope_and_run_limits(self):
        draft = self.draft(scopeInclude=["skills/diagnose/SKILL.md"],
                           scopeExclude=["scripts/unused.py"],
                           maxSeconds=3600, targetScore=0.85)
        generated = prep.action_generate(self.root, self.base, {"draft": draft})
        self.assertTrue(generated["ok"], generated.get("errors"))
        manifest = json.loads((self.root / generated["dir"] / "manifest.json")
                              .read_text(encoding="utf-8"))
        self.assertEqual(manifest["scopeInclude"], ["skills/diagnose/SKILL.md"])
        self.assertEqual(manifest["scopeExclude"], ["scripts/unused.py"])
        self.assertEqual(manifest["maxSeconds"], 3600)
        self.assertEqual(manifest["targetScore"], 0.85)
        loaded = prep.action_prep_load(self.root, self.base, {"id": "prep-gepa-test"})
        self.assertTrue(loaded["ok"], loaded)
        restored = loaded["draft"]
        self.assertEqual(restored["scopeInclude"], ["skills/diagnose/SKILL.md"])
        self.assertEqual(restored["scopeExclude"], ["scripts/unused.py"])
        self.assertEqual(restored["maxSeconds"], 3600)
        self.assertEqual(restored["targetScore"], 0.85)

    def test_run_control_writes_control_event(self):
        generated = prep.action_generate(self.root, self.base, {"draft": self.draft()})
        self.assertTrue(generated["ok"], generated.get("errors"))
        started = prep.action_run_start(self.root, self.base, {
            "prepId": "prep-gepa-test", "mode": "manual"})
        self.assertTrue(started["ok"], started)
        decisions = self.root / generated["dir"] / "state.json.decisions.jsonl"
        paused = prep.action_run_control(self.root, self.base, {
            "prepId": "prep-gepa-test", "command": "pause"})
        self.assertTrue(paused["ok"], paused)
        rows = [json.loads(line) for line in decisions.read_text(encoding="utf-8")
                .splitlines() if line.strip()]
        self.assertTrue(any(row.get("kind") == "control" and row.get("control") == "pause"
                            for row in rows), rows)
        resumed = prep.action_run_control(self.root, self.base, {
            "prepId": "prep-gepa-test", "command": "resume"})
        self.assertTrue(resumed["ok"], resumed)

    def test_config_backups_list_and_restore(self):
        current = prep.action_read(self.root, self.base, {"kind": "global"})
        updated = current["text"] + "\n# backup test\n"
        saved = prep.action_save(self.root, self.base, {
            "kind": "global", "text": updated, "expectedSha": current["sha256"]})
        self.assertTrue(saved["ok"], saved)
        backups = prep.action_config_backups(self.root, self.base, {"kind": "global"})
        self.assertTrue(backups["ok"])
        self.assertTrue(backups["backups"])
        restored = prep.action_config_restore(self.root, self.base, {
            "kind": "global", "name": backups["backups"][0]["name"]})
        self.assertTrue(restored["ok"], restored)
        self.assertEqual(restored["text"], prep.normalize_newlines(current["text"]))


class ValidationPrepTest(PrepTest):
    def test_candidate_proposal_builds_requirements_and_keeps_parent(self):
        candidate = {"ok": True, "candidateId": "c1", "target": "skill",
                     "component": "diagnose.routing_hints", "source": {"candidate_id": "c1"}}
        for extra in ("", "保留现有接口"):
            with self.subTest(extra=extra), mock.patch.object(prep, "action_candidate_read", return_value=candidate), \
                    mock.patch.object(prep, "action_proposal_task", return_value={"ok": True}) as task:
                prep.action_candidate_proposal(self.root, self.base, {"requirement": extra, "proposalId": "parent"})
                payload = task.call_args.args[2]
                self.assertIn("根据原始搜索候选确定修改方案", payload["requirement"])
                self.assertEqual(payload["proposalId"], "parent")
                self.assertEqual(payload["component"], candidate["component"])
                self.assertEqual(payload["source"], candidate["source"])
                if extra:
                    self.assertIn(extra, payload["requirement"])

    def test_candidate_proposal_preserves_source_error(self):
        error = {"ok": False, "reason": "state_missing", "errors": ["缺少状态文件"]}
        with mock.patch.object(prep, "action_candidate_read", return_value=error), \
                mock.patch.object(prep, "action_proposal_task") as task:
            self.assertEqual(prep.action_candidate_proposal(self.root, self.base, {}), error)
            task.assert_not_called()

    def test_candidate_proposal_skips_initial_version_and_duplicate_end_event(self):
        seed = {"ok": True, "candidateId": "seed", "target": "skill",
                "component": "diagnose.routing_hints",
                "source": {"experiment_id": "exp", "run_id": "run", "candidate_id": "seed"}}
        with mock.patch.object(prep, "action_candidate_read", return_value=seed), \
                mock.patch.object(prep, "action_proposal_task") as task:
            result = prep.action_candidate_proposal(self.root, self.base, {})
            self.assertFalse(result["ok"])
            self.assertIn("没有可提案的变更", result["errors"][0])
            task.assert_not_called()
        candidate = dict(seed, candidateId="c1",
                         source={"experiment_id": "exp", "run_id": "run", "candidate_id": "c1"})
        with mock.patch.object(prep, "action_candidate_read", return_value=candidate), \
                mock.patch.object(prep, "_candidate_proposals",
                                  return_value=[{"id": "P-1", "summary": "已有"}]):
            duplicate = prep.action_candidate_proposal(self.root, self.base, {})
            self.assertTrue(duplicate["ok"])
            self.assertTrue(duplicate["alreadyGenerated"])
            self.assertEqual(duplicate["proposalId"], "P-1")

    def test_default_candidate_names_distinguish_search_sources(self):
        names = []
        for experiment in ("exp-A", "exp-B", "exp-A"):
            candidate = {"ok": True, "candidateId": "c1", "target": "skill",
                         "component": "diagnose.routing_hints",
                         "source": {"experiment_id": experiment, "run_id": "run", "candidate_id": "c1"}}
            with mock.patch.object(prep, "action_candidate_read", return_value=candidate), \
                    mock.patch.object(prep, "action_proposal_task", return_value={"ok": True}) as task:
                prep.action_candidate_proposal(self.root, self.base, {})
                names.append(task.call_args.args[2]["name"])
        self.assertNotEqual(prep._proposal_id_for(names[0], ""), prep._proposal_id_for(names[1], ""))
        self.assertEqual(names[0], names[2])

    def _state(self, candidate_id="c1", text=None):
        bundle = self.base / "workspace" / "prep" / "demo"
        bundle.mkdir(parents=True, exist_ok=True)
        (bundle / "manifest.json").write_text(json.dumps({"id": "demo"}), encoding="utf-8")
        state = {
            "candidates": [
                {"id": "seed", "text": SKILL},
                {"id": candidate_id, "text": text or SKILL},
            ]
        }
        (bundle / "state.json").write_text(json.dumps(state), encoding="utf-8")
        return bundle

    def test_candidate_read_finds_state_text_and_target_file(self):
        self._state(text=SKILL)
        with mock.patch.object(prep, "_git_show", return_value=SKILL):
            data = prep.action_candidate_read(self.root, self.base, {
                "experimentId": "demo", "candidateId": "c1",
                "target": "skill", "component": "diagnose.routing_hints",
                "sourceRevision": "abc123", "textDigest": prep.sha256_text(SKILL),
            })
        self.assertTrue(data["ok"])
        self.assertEqual(data["text"], SKILL)
        self.assertTrue(data["digestMatch"])
        self.assertEqual(data["textKind"], "hint")
        self.assertEqual(data["file"], "skills/diagnose/SKILL.md")
        self.assertIn("workspace/prep/demo/state.json", data["statePath"])

    def test_candidate_read_classifies_full_text(self):
        self._state(text=BIG_SKILL)
        with mock.patch.object(prep, "_git_show", return_value=BIG_SKILL):
            data = prep.action_candidate_read(self.root, self.base, {
                "experimentId": "demo", "candidateId": "c1",
                "target": "skill", "component": "diagnose.routing_hints",
                "sourceRevision": "abc123", "textDigest": prep.sha256_text(BIG_SKILL),
            })
        self.assertTrue(data["ok"])
        self.assertEqual(data["textKind"], "full")

    def test_candidate_read_flags_digest_mismatch_and_missing_state(self):
        self._state(text=SKILL)
        bad = prep.action_candidate_read(self.root, self.base, {
            "experimentId": "demo", "candidateId": "c1",
            "target": "skill", "component": "diagnose.routing_hints",
            "textDigest": "deadbeef",
        })
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["reason"], "digest_mismatch")
        missing = prep.action_candidate_read(self.root, self.base, {
            "experimentId": "no-such", "candidateId": "c1",
        })
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["reason"], "state_missing")

    def test_candidate_read_parent_and_initial_text_diffs(self):
        bundle = self.base / "workspace" / "prep" / "demo"
        bundle.mkdir(parents=True, exist_ok=True)
        (bundle / "manifest.json").write_text(json.dumps({"id": "demo"}), encoding="utf-8")
        seed = "旧路由提示\n"
        changed = "新路由提示\n"
        state = {
            "candidates": [
                {"id": "seed", "text": seed, "parent": None},
                {"id": "c1", "text": changed, "parent": "seed"},
            ]
        }
        (bundle / "state.json").write_text(json.dumps(state), encoding="utf-8")
        with mock.patch.object(prep, "_git_show", return_value=seed):
            data = prep.action_candidate_read(self.root, self.base, {
                "experimentId": "demo", "candidateId": "c1",
                "target": "skill", "component": "diagnose.routing_hints",
                "textDigest": prep.sha256_text(changed),
            })
        self.assertTrue(data["ok"])
        diffs = data["diffs"]
        self.assertEqual(diffs["label"], "候选文本差异")
        self.assertTrue(diffs["parent"]["available"])
        self.assertTrue(diffs["initial"]["available"])
        self.assertEqual(diffs["parent"]["files"][0]["path"], "skills/diagnose/SKILL.md")
        self.assertIn("-旧路由提示", diffs["parent"]["files"][0]["diff"])
        self.assertIn("+新路由提示", diffs["parent"]["files"][0]["diff"])
        self.assertIn("content", data)

    def test_candidate_read_multifile_diff_and_missing_parent_is_explicit(self):
        bundle = self.base / "workspace" / "prep" / "demo"
        bundle.mkdir(parents=True, exist_ok=True)
        (bundle / "manifest.json").write_text(json.dumps({"id": "demo"}), encoding="utf-8")
        seed = {
            "skills/diagnose/SKILL.md": "旧提示\n",
            "scripts/src_fetch.py": "timeout = 30\n",
        }
        changed = {
            "skills/diagnose/SKILL.md": "新提示\n",
            "scripts/src_fetch.py": "timeout = 10\n",
        }
        state = {
            "spec": {"scope_regions": ["diagnose.routing_hints", "tooling.source_fetch"]},
            "candidates": [
                {"id": "seed", "files": seed, "parent": None},
                {"id": "c1", "files": changed, "parent": "seed"},
                {"id": "c2", "files": changed, "parent": "missing"},
            ],
        }
        (bundle / "state.json").write_text(json.dumps(state), encoding="utf-8")
        data = prep.action_candidate_read(self.root, self.base, {
            "experimentId": "demo", "candidateId": "c1",
            "target": "skill", "component": "diagnose.routing_hints",
            "textDigest": prep.content_digest(changed),
        })
        self.assertTrue(data["ok"])
        self.assertEqual(data["textKind"], "files")
        self.assertEqual(set(data["content"]["files"]), set(changed))
        self.assertEqual(data["diffs"]["basis"], "files")
        self.assertEqual(data["diffs"]["parent"]["fileCount"], 2)
        self.assertEqual(data["diffs"]["initial"]["fileCount"], 2)
        self.assertEqual(data["scopeRegions"], ["diagnose.routing_hints", "tooling.source_fetch"])
        missing = prep.action_candidate_read(self.root, self.base, {
            "experimentId": "demo", "candidateId": "c2",
            "target": "skill", "component": "diagnose.routing_hints",
            "textDigest": prep.content_digest(changed),
        })
        self.assertTrue(missing["ok"])
        self.assertFalse(missing["diffs"]["parent"]["available"])
        self.assertFalse(missing["diffs"]["initial"]["available"])
        self.assertEqual(missing["diffs"]["parent"]["files"], [])

    def test_validation_save_writes_proposal_and_instruction(self):
        self._state(text=BIG_SKILL)
        with mock.patch.object(prep, "_git_show", return_value=BIG_SKILL):
            data = prep.action_validation_save(self.root, self.base, {
                "experimentId": "demo", "candidateId": "c1",
                "candidateText": BIG_SKILL + "\n# candidate\n",
                "target": "skill", "component": "diagnose.routing_hints",
                "sourceRevision": "abc123", "confirmFull": True,
                "summary": "验证路由提示改动", "expected": "路由命中提升",
                "risk": "低", "rollback": "恢复原 skill",
                "samples": ["eval/samples/S-1.yaml"],
            })
        self.assertTrue(data["ok"], data)
        bundle = self.root / data["dir"]
        proposal = json.loads((bundle / "proposal.json").read_text(encoding="utf-8"))
        self.assertEqual(proposal["candidate"]["old_text"], BIG_SKILL)
        self.assertEqual(proposal["candidate"]["file"], "skills/diagnose/SKILL.md")
        self.assertTrue((bundle / "validation.json").is_file())
        self.assertTrue((bundle / "AGENT-TASK.md").is_file())
        self.assertIn("experiment flow", data["command"])
        self.assertIn("--source-experiment-id", data["command"])

    def test_validation_task_read_and_finalize_round_trip(self):
        self._state(text=SKILL)
        with mock.patch.object(prep, "_git_show", return_value=SKILL):
            task = prep.action_validation_task(self.root, self.base, {
                "id": "hint-demo",
                "experimentId": "demo", "runId": "demo/gepa", "candidateId": "c1",
                "text": SKILL, "textDigest": prep.sha256_text(SKILL),
                "target": "skill", "component": "diagnose.routing_hints",
                "sourceRevision": "abc123",
                "samples": ["eval/samples/S-1.yaml"],
            })
        self.assertTrue(task["ok"], task)
        bundle = self.root / task["dir"]
        self.assertTrue((bundle / "hint.json").is_file())
        self.assertTrue((bundle / "AGENT-TASK.md").is_file())
        proposal = {
            "target_kind": "skill",
            "target_component": "diagnose.routing_hints",
            "summary": "扩写后的路由候选",
            "expected": "路由命中提升",
            "risk": "低",
            "rollback": "恢复原文件",
            "candidate": {
                "candidate_id": "hint-c1",
                "target_kind": "skill",
                "target_component": "diagnose.routing_hints",
                "region": "diagnose.routing_hints",
                "skill": "diagnose",
                "file": "skills/diagnose/SKILL.md",
                "action": "modify",
                "old_text": BIG_SKILL,
                "new_text": BIG_SKILL + "\n# derived candidate\n",
                "base_rev": "abc123",
            },
        }
        (bundle / "proposal.json").write_text(
            json.dumps(proposal, ensure_ascii=False), encoding="utf-8")
        read = prep.action_validation_read(self.root, self.base, {"id": "hint-demo"})
        self.assertTrue(read["ok"], read)
        self.assertEqual(read["candidate"]["candidate_id"], "hint-c1")
        final = prep.action_validation_finalize(self.root, self.base, {
            "id": "hint-demo", "samples": ["eval/samples/S-1.yaml"],
        })
        self.assertTrue(final["ok"], final)
        self.assertTrue((bundle / "validation.json").is_file())
        self.assertIn("experiment flow", final["command"])
        stored = json.loads((bundle / "validation.json").read_text(encoding="utf-8"))
        self.assertIn("derivedFromHint", stored)

    def test_validation_save_rejects_hint_text(self):
        self._state(text=SKILL)
        with mock.patch.object(prep, "_git_show", return_value=SKILL):
            data = prep.action_validation_save(self.root, self.base, {
                "experimentId": "demo", "candidateId": "c1",
                "candidateText": SKILL, "target": "skill",
                "component": "diagnose.routing_hints", "sourceRevision": "abc123",
                "summary": "s", "expected": "e", "risk": "r", "rollback": "b",
                "samples": ["eval/samples/S-1.yaml"], "confirmFull": True,
            })
        self.assertFalse(data["ok"])
        self.assertEqual(data["reason"], "candidate_text_not_full")


class WorkbenchProposalTest(PrepTest):
    def setUp(self):
        super().setUp()
        from evolve.candidate import git
        (self.root / ".gitignore").write_text(".s2-replay/\n__pycache__/\n", encoding="utf-8")
        (self.root / "eval/holdout.yaml").write_text("entries: []\n", encoding="utf-8")
        git(self.root, "init", "-q")
        git(self.root, "config", "user.email", "test@example.com")
        git(self.root, "config", "user.name", "Test")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "base")

    def _task(self, name="路由提示验收提案", requirement="把路由提示按现象分组", parent=None):
        return prep.action_proposal_task(self.root, self.base, {
            "name": name, "requirement": requirement, "proposalId": parent,
            "target": "skill", "component": "diagnose.routing_hints",
        })

    def _write_draft(self, task, summary, diff="+路由提示\n"):
        work = Path(task["task"]["workspace"])
        (work / "skills/diagnose/SKILL.md").write_text(SKILL + "\n路由：" + summary + "\n", encoding="utf-8")
        draft = {
            "target_kind": "skill",
            "target_component": "diagnose.routing_hints",
            "summary": summary,
            "change": {"files": ["skills/diagnose/SKILL.md"], "diff": diff},
            "expected": "路由命中提升",
            "risk": "低",
            "rollback": "恢复原文件",
            "evidence": ["验收测试"],
        }
        Path(task["outputPath"]).write_text(
            json.dumps(draft, ensure_ascii=False), encoding="utf-8")
        return draft

    def test_proposal_task_and_import_gives_same_id_and_new_versions(self):
        first = self._task()
        self.assertTrue(first["ok"], first)
        self.assertTrue(first["instruction"].find("proposal.json") >= 0)
        self.assertIn("对应区域", first["instruction"])
        draft = self._write_draft(first, "路由提示按现象分组")
        imported = prep.action_proposal_import(self.root, self.base, {"taskId": first["taskId"]})
        self.assertTrue(imported["ok"], imported)
        self.assertTrue(imported["proposalId"].startswith(first["proposalId"]))

        tasks = prep.action_proposal_tasks(self.root, self.base)
        self.assertTrue(tasks["tasks"][0]["imported"])

        second = self._task(parent=imported["proposalId"])
        self.assertEqual(second["proposalId"], imported["proposalId"])
        self.assertEqual(second["parentEventId"], imported["eventId"])
        self._write_draft(second, "路由提示按现象分组（第二版）", diff="+路由提示\n+补充\n")
        again = prep.action_proposal_import(self.root, self.base, {"taskId": second["taskId"]})
        self.assertTrue(again["ok"], again)
        self.assertNotEqual(again["eventId"], imported["eventId"])

        rows = [row for row in prep._store_rows(self.base)
                if row.get("kind") == "proposal"]
        self.assertEqual(len(rows), 2)
        proposals = prep._proposal_rows(self.base)
        self.assertEqual(len(proposals), 2)
        self.assertEqual(rows[0]["data"]["proposal"]["id"], imported["proposalId"])
        self.assertNotEqual(rows[0]["proposal_id"], rows[1]["proposal_id"])
        self.assertEqual(rows[1]["data"]["proposal"]["parent"], imported["proposalId"])

    def test_proposal_task_requires_known_target_and_region(self):
        bad = prep.action_proposal_task(self.root, self.base, {
            "name": "x", "requirement": "y", "target": "skill", "component": "no.such.region",
        })
        self.assertFalse(bad["ok"])
        mismatch = prep.action_proposal_task(self.root, self.base, {
            "name": "x", "requirement": "y", "target": "knowledge",
            "component": "diagnose.routing_hints",
        })
        self.assertFalse(mismatch["ok"])

    def test_proposal_pr_task_is_scoped_and_reuses_pending_session(self):
        first = self._task()
        self._write_draft(first, "路由提示按现象分组")
        imported = prep.action_proposal_import(self.root, self.base,
                                               {"taskId": first["taskId"]})
        self.assertTrue(imported["ok"], imported)
        items = [{"proposalEventId": imported["eventId"]}]
        task = prep.action_proposal_pr_task(self.root, self.base, {"items": items})
        self.assertTrue(task["ok"], task)
        self.assertFalse(task["alreadySubmitted"])
        self.assertIn("proposal-pr-", task["instruction"])
        self.assertTrue((self.base / "workspace" / "proposal-pr-sessions").is_dir())
        bound = prep.action_proposal_pr_bind(self.root, self.base, {
            "pendingKey": task["pendingKey"], "agentSessionId": "session-1"})
        self.assertTrue(bound["ok"], bound)
        repeated = prep.action_proposal_pr_task(self.root, self.base, {"items": items})
        self.assertEqual(repeated["existingSessionId"], "session-1")
        self.assertTrue(repeated["sessionBound"])
        self.assertRaises(prep.PrepError, prep.action_proposal_pr_task, self.root,
                          self.base, {"items": [{"proposalEventId": "missing"}]})

    def test_derive_without_requirements_reads_parent_snapshot(self):
        first = self._task()
        self._write_draft(first, "路由提示按现象分组")
        imported = prep.action_proposal_import(self.root, self.base, {"taskId": first["taskId"]})
        self.assertTrue(imported["ok"], imported)
        task = prep.action_proposal_task(self.root, self.base, {
            "derive": True, "proposalId": imported["proposalId"],
            "requirement": "", "target": "knowledge", "component": "wrong.region",
        })
        self.assertTrue(task["ok"], task)
        self.assertEqual(task["task"]["target"], "skill")
        self.assertEqual(task["task"]["component"], "diagnose.routing_hints")
        previous = Path(task["task"]["previousPath"])
        self.assertTrue(previous.is_file())
        self.assertIn(str(previous), task["instruction"])
        self.assertIn("没有修改依据时说明原因", task["instruction"])
        self.assertEqual(task["parentEventId"], imported["eventId"])

    def test_derive_requires_parent_and_manual_still_requires_goal(self):
        missing = prep.action_proposal_task(self.root, self.base, {"derive": True, "proposalId": "missing"})
        self.assertFalse(missing["ok"])
        self.assertIn("父提案不存在", missing["errors"][0])
        manual = self._task(requirement="")
        self.assertFalse(manual["ok"])
        self.assertIn("请填写改动要求", manual["errors"])

    def test_proposal_import_reports_missing_and_invalid_draft(self):
        task = self._task()
        missing = prep.action_proposal_import(self.root, self.base, {"taskId": task["taskId"]})
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["reason"], "not_written")
        Path(task["outputPath"]).write_text("not json", encoding="utf-8")
        bad = prep.action_proposal_import(self.root, self.base, {"taskId": task["taskId"]})
        self.assertFalse(bad["ok"])

    def test_validation_package_uses_recorded_proposal_and_evaluation_sample(self):
        (self.root / "eval" / "samples" / "S-2.yaml").write_text(
            SAMPLE.replace("id: S-1", "id: S-2").replace(
                "purpose: regression", "purpose: evaluation"), encoding="utf-8")
        task = self._task()
        draft = self._write_draft(task, "验证路由提示改动")
        draft["candidate"] = {
            "candidate_id": "acceptance-c1",
            "target_kind": "skill",
            "target_component": "diagnose.routing_hints",
            "region": "diagnose.routing_hints",
            "skill": "diagnose",
            "file": "skills/diagnose/SKILL.md",
            "action": "modify",
            "old_text": SKILL,
            "new_text": SKILL + "\n# 验收候选\n",
            "base_rev": "abc123",
        }
        Path(task["outputPath"]).write_text(
            json.dumps(draft, ensure_ascii=False), encoding="utf-8")
        imported = prep.action_proposal_import(self.root, self.base, {"taskId": task["taskId"]})
        self.assertTrue(imported["ok"], imported)
        stored = [row for row in prep._store_rows(self.base)
                  if row.get("proposal_id") == imported["proposalId"]][0]
        artifact = stored["data"]["proposal"]["artifact"]
        self.assertIn("@@", artifact["diff"])
        self.assertTrue(artifact["sha256"])
        package = prep.action_validation_package(self.root, self.base, {
            "proposalId": imported["proposalId"], "samples": ["S-2"],
        })
        self.assertTrue(package["ok"], package)
        bundle = self.root / package["dir"]
        validation = json.loads((bundle / "validation.json").read_text(encoding="utf-8"))
        self.assertEqual(validation["proposalId"], imported["proposalId"])
        self.assertEqual(validation["sampleIds"], ["S-2"])
        self.assertEqual(validation["sample_purposes"], {"S-2": "evaluation"})
        draft = json.loads((bundle / "proposal.json").read_text(encoding="utf-8"))
        self.assertEqual(draft["target"], "skill")
        self.assertEqual(draft["artifact"]["sha256"], artifact["sha256"])
        self.assertNotIn("candidate", draft)
        self.assertIn("--proposal-id", package["command"])
        self.assertIn("experiment flow", package["command"])
        self.assertIn("不生成新提案", package["instruction"])
        listed = prep.action_validation_packages(self.root, self.base)
        self.assertEqual([item["id"] for item in listed["packages"]], [package["id"]])
        loaded = prep.action_validation_package_load(self.root, self.base, {"id": package["id"]})
        self.assertTrue(loaded["ok"], loaded)
        self.assertIn("proposal", loaded)

    def test_validation_package_status_and_broken_packages(self):
        (self.root / "eval" / "samples" / "S-2.yaml").write_text(
            SAMPLE.replace("id: S-1", "id: S-2").replace(
                "purpose: regression", "purpose: evaluation"), encoding="utf-8")
        task = self._task()
        draft = self._write_draft(task, "验证包状态测试")
        draft["candidate"] = {
            "candidate_id": "acceptance-c1",
            "target_kind": "skill",
            "target_component": "diagnose.routing_hints",
            "region": "diagnose.routing_hints",
            "skill": "diagnose",
            "file": "skills/diagnose/SKILL.md",
            "action": "modify",
            "old_text": SKILL,
            "new_text": SKILL + "\n# 状态测试候选\n",
            "base_rev": "abc123",
        }
        Path(task["outputPath"]).write_text(
            json.dumps(draft, ensure_ascii=False), encoding="utf-8")
        imported = prep.action_proposal_import(self.root, self.base, {"taskId": task["taskId"]})
        self.assertTrue(imported["ok"], imported)

        def package(package_id, **extra):
            made = prep.action_validation_package(self.root, self.base, {
                "proposalId": imported["proposalId"], "samples": ["S-2"],
                "id": package_id, **extra})
            self.assertTrue(made["ok"], made)
            return made, self.root / made["dir"]

        def row(package_id):
            listed = prep.action_validation_packages(self.root, self.base)
            return next(item for item in listed["packages"] if item["id"] == package_id)

        def record_run(package_id, run_id, decision="accept"):
            from evolve.store import RSIStore
            bundle = prep._validation_bundle_root(self.base) / package_id
            validation = json.loads((bundle / "validation.json").read_text(encoding="utf-8"))
            RSIStore(self.base).append("experiment", {
                "phase": "validation", "run_id": run_id,
                "proposal_ref": validation["proposal_ref"],
                "conclusion": {"decision": decision},
                "experiment": {
                    "decision": decision,
                    "proposal_ref": validation["proposal_ref"],
                    "validation": {"input": validation},
                },
            }, proposal_id=validation["proposalId"], experiment_id="EX-" + package_id)

        repeat, _ = package("smoke-repeat", repetitions=2)
        output = Path(repeat["output"])
        self.assertEqual(row("smoke-repeat")["status"], "new")
        self.assertEqual(row("smoke-repeat")["expectedRuns"], 2)
        output.mkdir(parents=True)
        (output / "experiments.jsonl").write_text("", encoding="utf-8")
        self.assertEqual(row("smoke-repeat")["status"], "unconfirmed")
        record_run("smoke-repeat", "run-1")
        partial = row("smoke-repeat")
        self.assertEqual(partial["status"], "unconfirmed")
        self.assertEqual((partial["completedRuns"], partial["expectedRuns"]), (1, 2))
        record_run("smoke-repeat", "run-2", decision="insufficient")
        complete = row("smoke-repeat")
        self.assertEqual(complete["status"], "done")
        self.assertEqual((complete["completedRuns"], complete["expectedRuns"]), (2, 2))

        custom, _ = package("smoke-custom", output=str(self.root / "custom" / "run"))
        record_run("smoke-custom", "custom-1")
        self.assertEqual(row("smoke-custom")["status"], "done")

        bad_files, bad_files_dir = package("smoke-bad-files")
        bad_samples, bad_samples_dir = package("smoke-bad-samples")
        wrong, wrong_dir = package("smoke-wrong")
        wrong_sha, wrong_sha_dir = package("smoke-wrong-sha")
        good, _ = package("smoke-good")
        (bad_files_dir / "proposal.json").write_text("{不完整", encoding="utf-8")
        (bad_files_dir / "AGENT-TASK.md").unlink()
        validation = json.loads((bad_samples_dir / "validation.json").read_text(encoding="utf-8"))
        validation["samples"] = 5
        (bad_samples_dir / "validation.json").write_text(
            json.dumps(validation, ensure_ascii=False), encoding="utf-8")
        wrong_proposal = json.loads((wrong_dir / "proposal.json").read_text(encoding="utf-8"))
        wrong_proposal["id"] = "P-unrelated"
        (wrong_dir / "proposal.json").write_text(
            json.dumps(wrong_proposal, ensure_ascii=False), encoding="utf-8")
        wrong_sha_proposal = json.loads(
            (wrong_sha_dir / "proposal.json").read_text(encoding="utf-8"))
        wrong_sha_proposal["artifact"]["sha256"] = "0" * 64
        (wrong_sha_dir / "proposal.json").write_text(
            json.dumps(wrong_sha_proposal, ensure_ascii=False), encoding="utf-8")
        listed = prep.action_validation_packages(self.root, self.base)
        ids = {item["id"] for item in listed["packages"]}
        self.assertTrue({"smoke-bad-files", "smoke-bad-samples", "smoke-wrong",
                         "smoke-wrong-sha", "smoke-good"} <= ids, ids)
        self.assertTrue(any("proposal.json" in item for item
                            in row("smoke-bad-files")["errors"]),
                        row("smoke-bad-files")["errors"])
        self.assertTrue(any("AGENT-TASK.md" in item for item
                            in row("smoke-bad-files")["errors"]))
        self.assertTrue(any("samples" in item for item in row("smoke-bad-samples")["errors"]))
        self.assertEqual(row("smoke-wrong")["status"], "broken")
        self.assertTrue(any("proposalId" in item for item
                            in row("smoke-wrong")["errors"]))
        self.assertEqual(row("smoke-wrong-sha")["status"], "broken")
        self.assertTrue(any("patch_sha256" in item for item
                            in row("smoke-wrong-sha")["errors"]))
        broken = prep.action_validation_package_load(
            self.root, self.base, {"id": "smoke-bad-files"})
        self.assertFalse(broken["ok"])
        self.assertTrue(broken["broken"])
        self.assertIn("validation", broken)
        bad_type = prep.action_validation_package_load(
            self.root, self.base, {"id": "smoke-bad-samples"})
        self.assertFalse(bad_type["ok"])
        self.assertTrue(bad_type["broken"])
        wrong_loaded = prep.action_validation_package_load(
            self.root, self.base, {"id": "smoke-wrong"})
        self.assertFalse(wrong_loaded["ok"])
        self.assertTrue(wrong_loaded["broken"])
        self.assertTrue(any("proposalId" in item for item in wrong_loaded["errors"]))
        loaded = prep.action_validation_package_load(
            self.root, self.base, {"id": "smoke-good"})
        self.assertTrue(loaded["ok"], loaded)

    def test_validation_path_cannot_bypass_sample_purpose(self):
        path = self.root / "eval" / "samples" / "S-3.yaml"
        path.write_text(SAMPLE.replace("id: S-1", "id: S-3"), encoding="utf-8")
        paths, ids, warnings, errors = prep._resolve_validation_samples(
            self.root, self.base, ["eval/samples/S-3.yaml"])
        self.assertEqual(paths, [])
        self.assertEqual(ids, [])
        self.assertTrue(errors)
        self.assertIn("regression", errors[0])

    def test_legacy_proposal_without_verified_patch_is_rejected(self):
        from evolve.store import RSIStore
        RSIStore(self.base).append("proposal", {"proposal": {
            "id": "P-legacy", "target": "skill", "component": "diagnose.routing_hints",
            "summary": "legacy suggestion", "artifact": {"diff": "suggestion only"}}},
            proposal_id="P-legacy")
        package = prep.action_validation_package(self.root, self.base, {
            "proposalId": "P-legacy", "samples": ["eval/samples/S-1.yaml"]})
        self.assertFalse(package["ok"])
        self.assertEqual(package["reason"], "no_candidate")

    def test_legacy_proposal_export_and_pr_point_at_derive(self):
        from evolve.store import RSIStore
        RSIStore(self.base).append("proposal", {"proposal": {
            "id": "P-legacy-out", "target": "skill", "component": "diagnose.routing_hints",
            "summary": "legacy suggestion", "artifact": {"diff": "suggestion only"}}},
            proposal_id="P-legacy-out")
        exported = prep.action_proposal_export(self.root, self.base, {"proposalId": "P-legacy-out"})
        self.assertEqual(exported["reason"], "no_candidate", exported)
        self.assertIn("派生新提案", exported["errors"][0])
        preview = prep._delivery_action(self.root, self.base, {"proposalId": "P-legacy-out"}, "preview")
        self.assertEqual(preview["reason"], "no_candidate", preview)
        self.assertIn("派生新提案", preview["errors"][0])

    def test_generate_records_readable_trace_name(self):
        bundle = prep.action_generate(self.root, self.base, {"draft": self.draft(experimentName="")})
        self.assertTrue(bundle["ok"], bundle)
        self.assertEqual(bundle["id"], "skill-routing-hints-gepa")
        self.assertTrue(bundle["traceName"])
        self.assertNotIn("GEPA", bundle["traceName"])
        manifest = json.loads((self.root / bundle["dir"] / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["traceName"], bundle["traceName"])
        self.assertEqual(manifest["traceId"], bundle["id"])
        rows = prep.action_preps(self.root, self.base)["preps"]
        row = next(item for item in rows if item["id"] == bundle["id"])
        self.assertEqual(row["traceName"], bundle["traceName"])


if __name__ == "__main__":
    unittest.main()
