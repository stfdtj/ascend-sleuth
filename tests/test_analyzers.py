#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""内置分析器的端到端测试：开关、失败路径、合成输入到报告输出。

所有测试数据在临时目录现造，不读主检出的 traces/ 或客户数据，不访问外网。
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CLI = REPO / "scripts" / "analyzers" / "cli.py"
BASE_ENV = {
    **os.environ,
    "PYTHONIOENCODING": "utf-8",
    "PYTHONUTF8": "1",
}


def run_cli(args, enabled: bool | None = True, extra_env: dict | None = None,
            timeout: int = 300, cli: Path = CLI):
    env = dict(BASE_ENV)
    if enabled is None:
        env.pop("SLEUTH_ANALYZERS", None)
    else:
        env["SLEUTH_ANALYZERS"] = "on" if enabled else "off"
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, str(cli), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=timeout,
    )


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def read_result(out_dir: Path) -> dict:
    return json.loads((out_dir / "result.json").read_text(encoding="utf-8"))


class AnalyzerTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Windows TEMP may use 8.3 aliases; the CLI returns resolved paths.
        cls.tmp = Path(tempfile.mkdtemp(prefix="sleuth-analyzers-")).resolve()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def out(self, name: str) -> Path:
        return self.tmp / "out" / name

    def assert_structured_only(self, out):
        self.assertFalse([path for path in out.rglob("*") if path.suffix in (".md", ".html")])
        result = read_result(out)
        self.assertFalse([path for path in result["artifacts"] if Path(path).suffix in (".md", ".html")])


class GateTests(AnalyzerTestBase):
    def test_status_reports_environment_override(self):
        proc = run_cli(["status", "--json"], enabled=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertFalse(payload["enabled"])
        names = {item["name"] for item in payload["analyzers"]}
        self.assertIn("ibmc_analyzer", names)
        self.assertIn("prof-compare", names)
        self.assertNotIn("vllm-ascend-tuning", names)
        self.assertEqual(len(names), 7)

    def test_analyzer_can_be_enabled_and_disabled_without_environment_variable(self):
        checkout = self.tmp / "isolated-checkout"
        for relative in (
            "_fs.py", "exec_log_path.py", "analyzers/cli.py", "analyzers/_lib.py",
            "analyzers/registry.py", "analyzers/issue-analyzer/run.py",
            "analyzers/issue-analyzer/scripts/log_analyzer.py",
        ):
            target = checkout / "scripts" / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO / "scripts" / relative, target)
        cli = checkout / "scripts" / "analyzers" / "cli.py"
        preference = checkout / ".local" / "analyzers.enabled"
        log = checkout / "host-0.log"
        write_text(log, "2026-08-28 10:00:02 ERROR collective timeout rank 5\n")
        out = self.out("locally-enabled")
        analysis = ["run", "issue-analyzer", "--inputs", str(log), "--out-dir", str(out)]

        status = run_cli(["status"], enabled=None, cli=cli)
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn("analyzers: disabled", status.stdout)
        self.assertRegex(status.stdout, r"issue-analyzer\s+installed")
        self.assertIn("scripts/analyzers/cli.py enable", status.stdout)
        self.assertFalse(preference.exists())
        refused = run_cli(analysis, enabled=None, cli=cli)
        self.assertEqual(refused.returncode, 3, refused.stderr)
        self.assertFalse(out.exists())

        enabled = run_cli(["enable"], enabled=None, cli=cli)
        self.assertEqual(enabled.returncode, 0, enabled.stderr)
        self.assertEqual(preference.read_text(encoding="utf-8").strip(), "on")
        status = run_cli(["status", "--json"], enabled=None, cli=cli)
        payload = json.loads(status.stdout)
        self.assertTrue(payload["enabled"])
        self.assertEqual(payload["source"], str(preference))
        analyzed = run_cli(analysis, enabled=None, cli=cli)
        self.assertEqual(analyzed.returncode, 0, analyzed.stdout + analyzed.stderr)
        self.assertIn("collective timeout", read_result(out)["findings"][0]["claim"])
        invocation = json.loads((out / "invocation.json").read_text(encoding="utf-8"))
        self.assertEqual(invocation["enabled_by"], str(preference))

        overridden = run_cli(["status", "--json"], enabled=False, cli=cli)
        self.assertFalse(json.loads(overridden.stdout)["enabled"])
        self.assertEqual(preference.read_text(encoding="utf-8").strip(), "on")
        disabled = run_cli(["disable"], enabled=None, cli=cli)
        self.assertEqual(disabled.returncode, 0, disabled.stderr)
        self.assertEqual(preference.read_text(encoding="utf-8").strip(), "off")
        status = run_cli(["status", "--json"], enabled=None, cli=cli)
        self.assertFalse(json.loads(status.stdout)["enabled"])

    def test_disabled_run_does_not_create_output(self):
        out = self.out("must-not-exist")
        proc = run_cli(
            ["run", "ibmc_analyzer", "--inputs", json.dumps([str(self.tmp)]), "--out-dir", str(out)],
            enabled=False,
        )
        self.assertEqual(proc.returncode, 3)
        self.assertFalse(out.exists(), "禁用时不应创建输出目录，更不应启动分析器")
        self.assertIn("SLEUTH_ANALYZERS", proc.stderr)

    def test_disabled_adapter_also_refuses(self):
        out = self.out("adapter-must-not-exist")
        adapter = REPO / "scripts" / "analyzers" / "ibmc_analyzer" / "run.py"
        env = dict(BASE_ENV)
        env["SLEUTH_ANALYZERS"] = "off"
        proc = subprocess.run(
            [sys.executable, str(adapter), "--inputs", json.dumps([str(self.tmp)]), "--out-dir", str(out)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        self.assertEqual(proc.returncode, 3)
        self.assertFalse(out.exists())

    def test_no_input_prompts_for_required_data(self):
        out = self.out("no-input")
        proc = run_cli(["run", "ibmc_analyzer", "--inputs", "", "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 1)
        result = read_result(out)
        self.assertEqual(result["reason"], "no-input")
        self.assertEqual(result["structured"], {}, "未执行时不能有读数")
        self.assertTrue(result["data_needed"])
        self.assertIn("dump_info", result["data_needed"][0])
        self.assertIn("需要的数据", proc.stdout)

    def test_bad_input_is_blocked_with_result(self):
        out = self.out("bad-input")
        missing = self.tmp / "does-not-exist.log"
        proc = run_cli(["run", "issue-analyzer", "--inputs", json.dumps([str(missing)]), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 1)
        result = read_result(out)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["reason"], "bad-input")
        self.assertEqual(result["structured"], {}, "坏输入不应产生读数")
        self.assertTrue((out / "result.json").is_file())
        self.assertTrue(result["data_needed"])
        self.assertIn("日志", result["data_needed"][0])
        self.assertEqual(list((out).glob("logs/*")), [], "坏路径不应启动上游脚本")


class IbmcTests(AnalyzerTestBase):
    def _fixture(self) -> Path:
        root = self.tmp / "ibmc" / self._testMethodName / "dump_info"
        write_text(root / "AppDump" / "sensor_alarm" / "current_event.txt", "")
        write_text(root / "AppDump" / "BMC" / "psu_info.txt", "PSU1 present Vin=220V Vout=12V\n")
        return root

    def test_synthetic_dump_info(self):
        out = self.out("ibmc")
        root = self._fixture()
        pram = root / "OptPme" / "pram"
        write_text(pram / "env_web_view.dat", "2026/08/28 10:00:00#24\n2026/08/28 10:10:00#bad\n")
        write_text(pram / "NPU-0_hbm_webview.dat", "2026/08/28 10:00:00#40\n")
        write_text(pram / "NPU-1_hbm_webview.dat", "2026/08/28 10:00:00#42\n")
        args = ["run", "ibmc_analyzer", "--inputs", str(root), "--out-dir", str(out)]
        proc = run_cli(args)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        self.assertIn(result["status"], ("ok", "partial"))
        self.assertTrue(result["missing"])
        self.assertIn("RESULT_JSON=", proc.stdout)
        self.assert_structured_only(out)
        machine = Path(next(path for path in result["artifacts"] if path.endswith("_bmc.json")))
        raw_machine = json.loads(machine.read_text(encoding="utf-8"))
        telemetry = raw_machine["utilization_series"]
        self.assertEqual(telemetry["inlet_c"], [["2026/08/28 10:00:00", 24.0], ["2026/08/28 10:10:00", None]])
        self.assertEqual(telemetry["hbm_max_c_by_timestamp"], [["2026/08/28 10:00:00", 42.0]])
        structured = result["structured"]
        self.assertEqual(
            structured["coverage"],
            {"machine_jsons": 1, "machines_parsed": 1, "parse_failed": []},
        )
        record = structured["machines"][0]
        self.assertEqual(record["npu_inventory"]["state"], "missing")
        self.assertIsNone(record["npu_inventory"]["count"])
        self.assertIsNone(record["npu_inventory"]["expected"])
        self.assertEqual(record["ecc"]["state"], "missing")
        rendered = run_cli([*args, "--report"])
        self.assertEqual(rendered.returncode, 0, rendered.stdout + rendered.stderr)
        html_text = next(out.glob("*.html")).read_text(encoding="utf-8")
        self.assertIn("进风/环境温度趋势", html_text)
        self.assertIn("本报告只回答这一台机器实际采集到的项与异常线索", html_text)
        self.assertIn(
            f'本次解析到关键文件 {raw_machine["parsed_files"]["found_count"]} 个，'
            f'缺 {raw_machine["parsed_files"]["missing_count"]} 个',
            html_text,
        )
        self.assertEqual(read_result(out)["structured"], structured)
        self.assertEqual(telemetry, json.loads(machine.read_text(encoding="utf-8"))["utilization_series"])
        rerun = run_cli(args)
        self.assertEqual(rerun.returncode, 0, rerun.stdout + rerun.stderr)
        self.assertFalse([path for path in read_result(out)["artifacts"] if path.endswith(".html")])

    def test_partial_gap_stays_in_missing_not_data_needed(self):
        """可选缺口不能写进 data_needed：那会让 agent 去要本次不需要的材料。"""
        out = self.out("ibmc-partial")
        proc = run_cli(["run", "ibmc_analyzer", "--inputs", json.dumps([str(self._fixture())]), "--out-dir", str(out)])
        result = read_result(out)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["missing"], "缺采集时间等可选缺口应留在 missing")
        self.assertEqual(result["data_needed"], [], "partial 不应向用户索要材料")

    def test_cli_status_survives_cp1252_console(self):
        """Windows 默认代码页下打印中文不能崩：输出统一转 UTF-8。"""
        proc = run_cli(["status"], extra_env={"PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"})
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("analyzers:", proc.stdout)

    def test_npu_info_missing_is_unknown_not_zero(self):
        """缺 npu_info 时在位情况是未知：不能生成「疑似丢卡」，但原始判定要可追溯。"""
        out = self.out("ibmc-npu-missing")
        proc = run_cli(["run", "ibmc_analyzer", "--inputs", json.dumps([str(self._fixture())]), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        claims = " ".join(item["claim"] for item in result["findings"])
        self.assertNotIn("疑似丢卡", claims, "缺文件不能推出丢卡")
        self.assertNotIn("NPU 数量 0", claims)
        self.assertTrue(
            any("NPU 在位未知" in item for item in result["missing"]),
            "缺文件要作为未知项如实报出",
        )
        self.assertTrue(result.get("suppressed"), "被移除的判定要能追溯")
        self.assertEqual(result["suppressed"][0]["reason"], "npu-info-missing")
        raw = "".join(
            Path(item).read_text(encoding="utf-8-sig", errors="replace")
            for item in result["artifacts"]
            if item.endswith("_bmc.json")
        )
        self.assertIn("疑似丢卡", raw, "原始 JSON 必须保留上游判定，供追溯")

    def test_npu_info_collection_failure_is_unknown_not_zero(self):
        """文件在但内容是采集报错：在位数量未知，不能推出零卡。"""
        root = self._fixture()
        write_text(
            root / "AppDump" / "CpuMem" / "npu_info",
            "Unable to read device inventory: permission denied\n",
        )
        out = self.out("ibmc-npu-collection-failed")
        proc = run_cli(["run", "ibmc_analyzer", "--inputs", json.dumps([str(root)]), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        claims = " ".join(item["claim"] for item in result["findings"])
        self.assertNotIn("疑似丢卡", claims, "采集失败不能推出丢卡")
        self.assertNotIn("NPU 数量 0", claims)
        self.assertTrue(
            any("NPU 在位未知" in item and "采集失败" in item for item in result["missing"]),
            "采集失败要作为未知项如实报出",
        )
        self.assertTrue(result.get("suppressed"))
        self.assertEqual(result["suppressed"][0]["reason"], "npu-info-collection-failed")
        raw = "".join(
            Path(item).read_text(encoding="utf-8-sig", errors="replace")
            for item in result["artifacts"]
            if item.endswith("_bmc.json")
        )
        self.assertIn("疑似丢卡", raw, "原始 JSON 必须保留上游判定，供追溯")

    def test_npu_info_unrecognized_format_is_unknown(self):
        """文件在但格式无法识别：同样按未知处理，不当成零卡。"""
        root = self._fixture()
        write_text(root / "AppDump" / "CpuMem" / "npu_info", "some vendor dump\n")
        out = self.out("ibmc-npu-unrecognized")
        proc = run_cli(["run", "ibmc_analyzer", "--inputs", json.dumps([str(root)]), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        claims = " ".join(item["claim"] for item in result["findings"])
        self.assertNotIn("疑似丢卡", claims)
        self.assertTrue(any("格式无法识别" in item for item in result["missing"]))
        self.assertEqual(result["suppressed"][0]["reason"], "npu-info-format-unrecognized")

    def test_npu_info_header_only_is_unknown_not_zero(self):
        """只有表头没有设备行：不能把文件存在当作真实零卡。"""
        root = self._fixture()
        write_text(
            root / "AppDump" / "CpuMem" / "npu_info",
            "Name|Board|Power|WorkMode|SingleEcc|DoubleEcc|Diversification\n",
        )
        out = self.out("ibmc-npu-header-only")
        proc = run_cli(["run", "ibmc_analyzer", "--inputs", json.dumps([str(root)]), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        claims = " ".join(item["claim"] for item in result["findings"])
        self.assertNotIn("NPU 数量 0", claims, "只有表头不能当零卡")
        self.assertNotIn("疑似丢卡", claims)
        self.assertTrue(any("只有表头" in item for item in result["missing"]))
        self.assertEqual(result["suppressed"][0]["reason"], "npu-info-empty")

    def test_npu_info_known_model_reports_shortage_against_model_expectation(self):
        """解析成功才按机型预期核对；4 张对 Atlas 800I A2 是有效异常。"""
        root = self._fixture()
        write_text(
            root / "AppDump" / "FruData" / "fruinfo.txt",
            "Product Name: Atlas 800I A2\nProduct Serial Number: SN-TEST-001\n",
        )
        rows = ["Name|Board|Power|WorkMode|SingleEcc|DoubleEcc|Diversification|FW|SW"]
        rows += [f"NPU{i}|Board|150W|Normal|0|0|NA|1.0|1.0" for i in range(1, 5)]
        write_text(root / "AppDump" / "CpuMem" / "npu_info", "\n".join(rows) + "\n")
        out = self.out("ibmc-npu-shortage")
        proc = run_cli(["run", "ibmc_analyzer", "--inputs", json.dumps([str(root)]), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        claims = " ".join(item["claim"] for item in result["findings"])
        self.assertIn("npu_info 解析到 4 张", claims)
        self.assertIn("Atlas 800I A2 预期 8 张", claims, "预期卡数要有适用机型依据")
        self.assertIn("疑似丢卡", claims)
        self.assertEqual(result["findings"][0]["kind"], "fact")
        self.assertEqual(result["suppressed"][0]["reason"], "npu-count-recomputed")
        inventory = result["structured"]["machines"][0]["npu_inventory"]
        self.assertEqual(inventory["state"], "ok")
        self.assertEqual(inventory["count"], 4)
        self.assertEqual(inventory["expected"], 8)
        self.assertEqual(result["structured"]["machines"][0]["counts"]["P0"], 1)

    def test_npu_info_unknown_model_does_not_claim_shortage(self):
        """机型未登记预期卡数时只报数量，不把少于 8 张写成丢卡。"""
        root = self._fixture()
        rows = ["Name|Board|Power|WorkMode|SingleEcc|DoubleEcc|Diversification|FW|SW"]
        rows += [f"NPU{i}|Board|150W|Normal|0|0|NA|1.0|1.0" for i in range(1, 5)]
        write_text(root / "AppDump" / "CpuMem" / "npu_info", "\n".join(rows) + "\n")
        out = self.out("ibmc-npu-unknown-model")
        proc = run_cli(["run", "ibmc_analyzer", "--inputs", json.dumps([str(root)]), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        claims = " ".join(item["claim"] for item in result["findings"])
        self.assertNotIn("疑似丢卡", claims, "机型未知时不做数量判定")
        self.assertNotIn("NPU 数量 0", claims)
        self.assertTrue(any("未登记预期卡数" in item for item in result["missing"]))
        self.assertEqual(result["suppressed"][0]["reason"], "npu-count-recomputed")
        inventory = result["structured"]["machines"][0]["npu_inventory"]
        self.assertEqual(inventory["count"], 4)
        self.assertIsNone(inventory["expected"], "未登记机型不能给出预期卡数")

    def test_npu_info_with_eight_cards_reports_no_npu_issue(self):
        """正常 8 卡不应出现任何在位异常，也不应被记为缺失。"""
        root = self._fixture()
        rows = ["Name|Board|Power|WorkMode|SingleEcc|DoubleEcc|Diversification|FW|SW"]
        rows += [f"NPU{i}|Board|150W|Normal|0|0|NA|1.0|1.0" for i in range(1, 9)]
        write_text(root / "AppDump" / "CpuMem" / "npu_info", "\n".join(rows) + "\n")
        out = self.out("ibmc-npu-ok")
        proc = run_cli(["run", "ibmc_analyzer", "--inputs", json.dumps([str(root)]), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        claims = " ".join(item["claim"] for item in result["findings"])
        self.assertNotIn("NPU 数量", claims)
        self.assertFalse(any("NPU 在位未知" in item for item in result["missing"]))
        self.assertFalse(result.get("suppressed"))

    def test_upstream_verdict_without_p0_is_observation_not_fact(self):
        """上游判「不正常」但没有保留 P0/P1 时，只作未复核观察。"""
        root = self._fixture()
        write_text(
            root / "AppDump" / "CpuMem" / "npu_info",
            "Unable to read device inventory: permission denied\n",
        )
        out = self.out("ibmc-upstream-verdict")
        proc = run_cli(["run", "ibmc_analyzer", "--inputs", json.dumps([str(root)]), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        claims = " ".join(item["claim"] for item in result["findings"])
        self.assertNotIn("判定 不正常", claims, "未保留 P0/P1 时不能把上游 verdict 写成事实")
        topics = " ".join(str(item.get("topic") or "") for item in (result.get("observations") or []))
        self.assertIn("上游判定", topics)

    def test_healthy_verdict_keeps_a_finding(self):
        """上游判基本正常且没有 P0/P1 时，保留一条总体结论，不写「未复核」。"""
        root = REPO / "tests" / "fixtures" / "analyzers" / "bmc-dump-03-healthy" / "dump_info"
        out = self.out("ibmc-healthy-verdict")
        proc = run_cli(["run", "ibmc_analyzer", "--inputs", json.dumps([str(root)]), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        claims = " ".join(item["claim"] for item in result["findings"])
        self.assertIn("判定 基本正常（存在需关注项）", claims)
        self.assertNotIn("未复核", result["summary"])

    def test_p2_items_go_to_observations_with_raw_values(self):
        """P2 不进 findings，但要作为观察项露出原始读数与等级。"""
        out = self.out("ibmc-p2")
        root = REPO / "tests" / "fixtures" / "analyzers" / "bmc-dump-02-ecc" / "dump_info"
        proc = run_cli(["run", "ibmc_analyzer", "--inputs", json.dumps([str(root)]), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        claims = " ".join(item["claim"] for item in result["findings"])
        self.assertNotIn("逻辑盘", claims, "P2 不能混进 findings")
        observations = result.get("observations") or []
        self.assertTrue(observations, "P2 要以观察项形式交给 agent")
        self.assertTrue(any(item.get("level") == "P2" for item in observations))
        self.assertTrue(all(item.get("evidence") for item in observations), "观察项要带证据位置")

    def test_sensor_observation_keeps_raw_value_and_marks_threshold_unverified(self):
        """温度读数按原样露出，阈值不给确定性结论。"""
        out = self.out("ibmc-temp")
        root = REPO / "tests" / "fixtures" / "analyzers" / "bmc-dump-04-temp" / "dump_info"
        proc = run_cli(["run", "ibmc_analyzer", "--inputs", json.dumps([str(root)]), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        observations = result.get("observations") or []
        text = " ".join(f"{item.get('topic')} {item.get('detail')}" for item in observations)
        self.assertIn("99", text, "原始读数要保留")
        self.assertIn("阈值归属未核", text, "未经验证的阈值不能写成结论")
        self.assertNotIn("超过", text, "不能替 agent 判超限")
        self.assertNotIn("95", text, "未核的阈值数值不该出现在观察项里")
        claims = " ".join(item["claim"] for item in result["findings"])
        self.assertNotIn("传感器", claims)

    def test_ecc_with_bom_is_reconciled_not_silently_zero(self):
        """真实输入带 BOM 时上游读不出 ECC：适配层要复读补上，不能静默报 0。"""
        root = self._fixture()
        ecc = root / "AppDump" / "CpuMem" / "npu_ecc_info.json"
        ecc.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {"EccInfo": [{"Name": "NPU1", "SingleBitEcc": {"Count": 0}, "MultiBitEcc": {"Count": 5}}]}
        )
        ecc.write_text(payload, encoding="utf-8-sig")  # 带 BOM 写出，模拟真实采集
        out = self.out("ibmc-ecc-bom")
        proc = run_cli(["run", "ibmc_analyzer", "--inputs", json.dumps([str(root)]), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        claims = " ".join(item["claim"] for item in result["findings"])
        self.assertIn("适配层复读", claims, "BOM 导致的漏读要补上")
        self.assertIn("多bit=5", claims)
        self.assertTrue(result.get("reconciled"), "补读要记下来源")
        ecc = result["structured"]["machines"][0]["ecc"]
        self.assertEqual(ecc["state"], "ok")
        self.assertEqual(ecc["source"], "adapter")
        self.assertEqual(ecc["counts"]["NPU1"]["multi"], 5)

    def test_ecc_unparsable_is_reported_as_missing(self):
        """文件在但解析不了：写进 missing，不写成 0。"""
        root = self._fixture()
        ecc = root / "AppDump" / "CpuMem" / "npu_ecc_info.json"
        ecc.parent.mkdir(parents=True, exist_ok=True)
        ecc.write_text("{not-json", encoding="utf-8")
        out = self.out("ibmc-ecc-bad")
        proc = run_cli(["run", "ibmc_analyzer", "--inputs", json.dumps([str(root)]), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        self.assertTrue(any("npu_ecc_info.json 存在但解析失败" in item for item in result["missing"]))
        claims = " ".join(item["claim"] for item in result["findings"])
        self.assertNotIn("多bit=", claims)

    def test_zip_slip_is_rejected(self):
        archive = self.tmp / "ibmc" / "evil.zip"
        archive.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("../escape.txt", "escaped")
        out = self.out("ibmc-zip")
        proc = run_cli(["run", "ibmc_analyzer", "--inputs", json.dumps([str(archive)]), "--out-dir", str(out)])
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(list(self.tmp.rglob("escape.txt")), [], "越界条目不应被写出")

    def _evil_tar(self, name: str, member: tarfile.TarInfo, payload: bytes = b"escaped") -> Path:
        archive = self.tmp / "ibmc" / name
        archive.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(archive, "w") as tf:
            if member.isreg():
                member.size = len(payload)
                tf.addfile(member, io.BytesIO(payload))
            else:
                tf.addfile(member)
        return archive

    def test_tar_path_traversal_is_rejected(self):
        member = tarfile.TarInfo("../../../escaped.txt")
        archive = self._evil_tar("evil-traversal.tar", member)
        out = self.out("ibmc-tar-traversal")
        proc = run_cli(["run", "ibmc_analyzer", "--inputs", json.dumps([str(archive)]), "--out-dir", str(out)])
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(list(self.tmp.rglob("escaped.txt")), [], "越界成员不应被写出")
        self.assertEqual(
            [item for item in (out / "_extracted").rglob("*") if item.is_file()],
            [],
            "拒绝时不应先写出前面几个成员",
        )
        self.assertIn("解压失败", read_result(out)["detail"])

    def test_tar_absolute_path_is_rejected(self):
        member = tarfile.TarInfo("/tmp/absolute-escape.txt")
        archive = self._evil_tar("evil-absolute.tar", member)
        out = self.out("ibmc-tar-absolute")
        proc = run_cli(["run", "ibmc_analyzer", "--inputs", json.dumps([str(archive)]), "--out-dir", str(out)])
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse((self.tmp / "ibmc" / "tmp" / "absolute-escape.txt").exists())

    def test_tar_symlink_is_rejected(self):
        member = tarfile.TarInfo("link")
        member.type = tarfile.SYMTYPE
        member.linkname = "../../outside"
        archive = self._evil_tar("evil-link.tar", member)
        out = self.out("ibmc-tar-link")
        proc = run_cli(["run", "ibmc_analyzer", "--inputs", json.dumps([str(archive)]), "--out-dir", str(out)])
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("解压失败", read_result(out)["detail"])
        self.assertFalse((out / "_extracted" / "evil-link" / "link").exists())

    def test_reused_out_dir_does_not_mix_previous_archive_extraction(self):
        """同名压缩包换内容复用输出目录：不能读到上一次解包留下的 npu_info。"""
        first_root = self.tmp / "archives" / "first" / "dump_info"
        write_text(first_root / "AppDump" / "sensor_alarm" / "current_event.txt", "")
        rows = ["Name|Board|Power|WorkMode|SingleEcc|DoubleEcc|Diversification|FW|SW"]
        rows += [f"NPU{i}|Board|150W|Normal|0|0|NA|1.0|1.0" for i in range(1, 9)]
        write_text(first_root / "AppDump" / "CpuMem" / "npu_info", "\n".join(rows) + "\n")
        first_archive = self.tmp / "archives" / "first" / "same-name.tar.gz"
        with tarfile.open(first_archive, "w:gz") as tf:
            tf.add(first_root, arcname="dump_info")

        second_root = self.tmp / "archives" / "second" / "dump_info"
        write_text(second_root / "AppDump" / "sensor_alarm" / "current_event.txt", "")
        second_archive = self.tmp / "archives" / "second" / "same-name.tar.gz"
        with tarfile.open(second_archive, "w:gz") as tf:
            tf.add(second_root, arcname="dump_info")

        out = self.out("ibmc-archive-reuse")
        first = run_cli(["run", "ibmc_analyzer", "--inputs", json.dumps([str(first_archive)]), "--out-dir", str(out)])
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        first_result = read_result(out)
        first_json = next(Path(item) for item in first_result["artifacts"] if item.endswith("_bmc.json"))
        first_machine = json.loads(first_json.read_text(encoding="utf-8-sig"))
        self.assertEqual(len(first_machine["npu"]), 8)
        self.assertEqual(first_machine["machine_tag"], "same-name", "机器标签不应带随机解包后缀")

        second = run_cli(["run", "ibmc_analyzer", "--inputs", json.dumps([str(second_archive)]), "--out-dir", str(out)])
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        second_result = read_result(out)
        self.assertTrue(any("NPU 在位未知" in item for item in second_result["missing"]))
        self.assertEqual(second_result["suppressed"][0]["reason"], "npu-info-missing")
        second_json = next(Path(item) for item in second_result["artifacts"] if item.endswith("_bmc.json"))
        second_machine = json.loads(second_json.read_text(encoding="utf-8-sig"))
        self.assertEqual(second_machine["npu"], [])
        self.assertEqual(second_machine["machine_tag"], "same-name")

    def test_two_same_name_archives_with_different_sn_keep_both_machines(self):
        """一次传入两个同名包、不同 SN：每台机器都要有自己的 JSON 和报告。"""
        def make_archive(folder: str, serial: str) -> Path:
            root = self.tmp / "archives" / folder / "customer" / "dump_info"
            write_text(
                root / "AppDump" / "FruData" / "fruinfo.txt",
                f"Product Name: Atlas 800I A2\nProduct Serial Number: {serial}\n",
            )
            write_text(root / "AppDump" / "sensor_alarm" / "current_event.txt", "")
            archive = self.tmp / "archives" / folder / "customer.tar"
            with tarfile.open(archive, "w") as tf:
                tf.add(root, arcname="dump_info")
            return archive

        archive_a = make_archive("sn-a", "SN-A")
        archive_b = make_archive("sn-b", "SN-B")
        out = self.out("ibmc-same-name-two-machines")
        proc = run_cli(
            [
                "run", "ibmc_analyzer",
                "--inputs", json.dumps([str(archive_a), str(archive_b)]),
                "--out-dir", str(out), "--report",
            ]
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        self.assertIn("解析 2 台机器", result["summary"])
        labels = {item["label"] for item in result["structured"]["machines"]}
        self.assertEqual(len(labels), 2, "逐机标识不能串")
        self.assertTrue(any("SN-A" in label for label in labels))
        self.assertTrue(any("SN-B" in label for label in labels))
        jsons = [Path(item) for item in result["artifacts"] if item.endswith("_bmc.json")
                 and Path(item).name != "all_machines_bmc.json"]
        self.assertIn(str(out / "all_machines_bmc.json"), result["artifacts"])
        self.assertEqual(len(jsons), 2, "两台机器必须各有一份 JSON，不能互相覆盖")
        serials = {
            json.loads(path.read_text(encoding="utf-8-sig"))["identity"]["product_sn"]
            for path in jsons
        }
        self.assertEqual(serials, {"SN-A", "SN-B"})
        html = next(Path(item) for item in result["artifacts"] if item.endswith(".html"))
        html_text = html.read_text(encoding="utf-8")
        self.assertIn("SN-A", html_text)
        self.assertIn("SN-B", html_text)
        self.assertIn("不代表整个集群规模", html_text)
        self.assertIn("参与机器", html_text)
        self.assertTrue((out / "all_machines_bmc.json").is_file())

    def test_normal_tar_is_extracted_and_analyzed(self):
        """安全校验不能误伤正常归档。"""
        root = self.tmp / "ibmc" / "normal" / "dump_info"
        write_text(root / "AppDump" / "sensor_alarm" / "current_event.txt", "")
        archive = self.tmp / "ibmc" / "normal-dump.tar.gz"
        with tarfile.open(archive, "w:gz") as tf:
            tf.add(root, arcname="dump_info")
        out = self.out("ibmc-tar-normal")
        proc = run_cli(["run", "ibmc_analyzer", "--inputs", json.dumps([str(archive)]), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        self.assertIn(result["status"], ("ok", "partial"))
        extracted = list((out / "_extracted").glob("normal-dump-*"))
        self.assertEqual(len(extracted), 1, "每个压缩包应有独立的解包目录")
        self.assertTrue((extracted[0] / "normal-dump" / "dump_info").is_dir())


class IbmcPilotFixtureTests(AnalyzerTestBase):
    """试点用的合成包（tests/fixtures/analyzers/bmc-dump-01）要保持可跑。"""

    def _fixture(self) -> Path:
        return REPO / "tests" / "fixtures" / "analyzers" / "bmc-dump-01" / "dump_info"

    def test_pilot_fixture_end_to_end(self):
        out = self.out("ibmc-pilot")
        proc = run_cli(["run", "ibmc_analyzer", "--inputs", json.dumps([str(self._fixture())]), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        self.assertIn(result["status"], ("ok", "partial"))
        claims = " ".join(item["claim"] for item in result["findings"])
        self.assertIn("Power Supply input lost", claims, "当前告警要出现在发现里")
        self.assertIn("PSU1 Vin=0", claims, "电源输入为 0 要单独成为一条发现")
        self.assertTrue(result["missing"], "合成包缺 npu_info 等文件，必须如实报缺")
        self.assertTrue((out / "result.json").is_file())


class IssueTests(AnalyzerTestBase):
    def test_synthetic_logs(self):
        logs = self.tmp / "issue" / "plog"
        write_text(logs / "device-0.log", "[2026-08-28 10:00:02.200] [ERROR] HCCL execute failed\n")
        write_text(logs / "host-0.log", "2026-08-28 10:00:02 ERROR collective timeout rank 5\n")
        out = self.out("issue")
        proc = run_cli(["run", "issue-analyzer", "--inputs", json.dumps([str(logs.parent)]), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["findings"])
        self.assert_structured_only(out)
        stats_path = out / "logs" / "stats.json"
        hits_path = out / "logs" / "hits.json"
        stats = json.loads(stats_path.read_text(encoding="utf-8"))
        hits = json.loads(hits_path.read_text(encoding="utf-8"))
        self.assertEqual(stats["files_per_pattern"]["error"], 2)
        self.assertEqual(stats["top_patterns_per_file"]["plog/host-0.log"], [["error", 1], ["timeout", 1]])
        structured = result["structured"]
        self.assertEqual(structured["coverage"]["files_scanned"], hits["files_scanned"])
        self.assertEqual(structured["coverage"]["files_with_hits"], hits["files_with_hits"])
        self.assertEqual(structured["coverage"]["binary_skipped"], hits["binary_skipped"])
        self.assertEqual(structured["coverage"]["truncated"], hits["truncated"])
        self.assertEqual(structured["coverage"]["patterns_used"], hits["patterns_used"])
        self.assertEqual(structured["total_hits"], hits["total_hits"])
        self.assertEqual(structured["by_pattern"], stats["by_pattern"])
        report = run_cli(["run", "issue-analyzer", "--inputs", str(logs.parent), "--out-dir", str(out), "--report"])
        self.assertEqual(report.returncode, 0, report.stdout + report.stderr)
        self.assertEqual(len(list((out / "logs").glob("*.md"))), 3)
        rendered_stats = json.loads(stats_path.read_text(encoding="utf-8"))
        self.assertEqual({k: v for k, v in stats.items() if k != "generated_at"},
                         {k: v for k, v in rendered_stats.items() if k != "generated_at"})
        hits = json.loads(hits_path.read_text(encoding="utf-8"))
        self.assertGreaterEqual(hits["total_hits"], 2)
        self.assertEqual(read_result(out)["structured"], structured)
        manifest_md = (out / "logs" / "manifest.md").read_text(encoding="utf-8")
        self.assertIn("本报告只盘点日志文件与类型，不检查错误内容。", manifest_md)
        self.assertIn(f"文件总数: {hits['files_scanned']}（二进制 {hits['binary_skipped']} 个）", manifest_md)
        hits_md = (out / "logs" / "hits.md").read_text(encoding="utf-8")
        self.assertIn(
            f"实际扫描 {hits['files_scanned']} 个文件，跳过 {hits['binary_skipped']} 个二进制文件，"
            f"{hits['files_with_hits']} 个文件有命中，共 {hits['total_hits']} 条",
            hits_md,
        )
        stats_md = (out / "logs" / "stats.md").read_text(encoding="utf-8")
        self.assertIn("本报告只聚合已有的命中结果，不重新扫描日志。", stats_md)
        self.assertIn("命中来源", stats_md)

    def test_zero_hits_is_distinct_from_no_scanned_files(self):
        clean = self.tmp / "issue-zero" / "clean"
        write_text(clean / "host-0.log", "2026-08-28 10:00:02 all schedulers idle\n")
        out = self.out("issue-zero")
        proc = run_cli(["run", "issue-analyzer", "--inputs", json.dumps([str(clean)]), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["findings"], "零命中也要有说明性发现")
        structured = result["structured"]
        self.assertEqual(structured["coverage"]["files_scanned"], 1)
        self.assertEqual(structured["total_hits"], 0)
        self.assertEqual(structured["by_pattern"], {})

        empty = self.tmp / "issue-zero" / "empty"
        empty.mkdir(parents=True)
        out_empty = self.out("issue-zero-empty")
        proc = run_cli(["run", "issue-analyzer", "--inputs", json.dumps([str(empty)]), "--out-dir", str(out_empty)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        empty_result = read_result(out_empty)
        self.assertEqual(empty_result["status"], "partial")
        self.assertTrue(any("没有可读的日志文件" in item for item in empty_result["missing"]))
        self.assertEqual(empty_result["structured"]["coverage"]["files_scanned"], 0)
        self.assertEqual(empty_result["structured"]["total_hits"], 0)

    def test_extract_limit_marks_truncated(self):
        logs = self.tmp / "issue-limit" / "logs"
        write_text(
            logs / "host-0.log",
            "".join(f"2026-08-28 10:00:02 ERROR limit line {index}\n" for index in range(501)),
        )
        out = self.out("issue-limit")
        proc = run_cli(["run", "issue-analyzer", "--inputs", json.dumps([str(logs)]), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["structured"]["coverage"]["truncated"], "达到单文件上限要标记受限")
        self.assertEqual(result["structured"]["total_hits"], 500)
        hits = json.loads((out / "logs" / "hits.json").read_text(encoding="utf-8"))
        self.assertTrue(hits["truncated"])
        self.assertEqual(len(hits["hits"]), 500, "保留已有命中，不因截断丢弃")

    def test_report_failure_keeps_structured_readings(self):
        logs = self.tmp / "issue-report-failure" / "logs"
        write_text(logs / "host-0.log", "2026-08-28 10:00:02 ERROR collective timeout rank 5\n")
        out = self.out("issue-report-failure")
        (out / "logs" / "hits.md").mkdir(parents=True)
        proc = run_cli([
            "run", "issue-analyzer", "--inputs", str(logs),
            "--out-dir", str(out), "--report",
        ])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        self.assertEqual(result["status"], "partial")
        self.assertTrue(any("hits Markdown 生成失败" in item for item in result["missing"]))
        self.assertEqual(result["structured"]["coverage"]["files_scanned"], 1)
        self.assertGreaterEqual(result["structured"]["total_hits"], 1)

    def test_log_archive_requires_unpacking(self):
        raw = self.tmp / "archived-logs" / "host-0.log"
        write_text(raw, "2026-08-28 10:00:02 ERROR collective timeout rank 5\n")
        archive = raw.with_name("plog_window.tar.gz")
        with tarfile.open(archive, "w:gz") as bundle:
            bundle.add(raw, arcname=raw.name)
        out = self.out("issue-archive")
        proc = run_cli(["run", "issue-analyzer", "--inputs", str(archive), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        result = read_result(out)
        self.assertEqual(result["status"], "blocked")
        self.assertTrue(any("先解包" in item for item in result["data_needed"]))
        self.assertIn(archive.name, result["detail"])
        self.assertFalse((out / "logs" / "hits.json").exists())


class DumpTests(AnalyzerTestBase):
    def _fixture(self):
        base = self.tmp / "dump"
        a = base / "a.json"
        b = base / "b.json"
        write_json(a, {"ascend": {"driver": {"version": "23.0.3"}}, "system": {"hostname": "a"}})
        write_json(b, {"ascend": {"driver": {"version": "23.0.4"}}, "system": {"hostname": "b"}})
        return a, b

    def test_compare(self):
        a, b = self._fixture()
        out = self.out("dump-compare")
        proc = run_cli(["run", "ascend-dump-analyzer", "--inputs", json.dumps([str(a), str(b)]), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        self.assertEqual(result["status"], "ok")
        self.assertTrue(any(item.endswith("diff.json") for item in result["artifacts"]))
        diff = json.loads((out / "diff.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(diff["status"], "success")
        self.assertGreaterEqual(diff["summary"]["diff_count"], 2)
        self.assert_structured_only(out)
        structured = result["structured"]
        self.assertEqual(structured["summary"]["diff_count"], diff["summary"]["diff_count"])
        self.assertEqual(structured["summary"]["similarity"], diff["summary"]["similarity"])
        self.assertEqual(structured["summary"]["total_paths"], diff["summary"]["total_paths"])
        self.assertEqual(structured["coverage"]["files_compared"], len(diff["files"]))
        self.assertEqual(structured["coverage"]["skipped_files"], diff["skipped_files"])
        self.assertEqual(
            [item["name"] for item in structured["coverage"]["compatibility"]],
            ["a.json", "b.json"],
        )
        report = run_cli(["run", "ascend-dump-analyzer", "--inputs", f"{a}\n{b}", "--out-dir", str(out), "--report"])
        self.assertEqual(report.returncode, 0, report.stdout + report.stderr)
        self.assertTrue((out / "diff.html").is_file())
        self.assertEqual(diff, json.loads((out / "diff.json").read_text(encoding="utf-8-sig")))
        self.assertEqual(read_result(out)["structured"], structured)
        html_text = (out / "diff.html").read_text(encoding="utf-8")
        self.assertIn(
            f'本报告只比较 {len(diff["files"])} 份快照中已采集的 '
            f'{diff["summary"]["total_paths"]} 个字段路径',
            html_text,
        )

    def test_single_snapshot_uses_compatibility_not_diff(self):
        a, _ = self._fixture()
        out = self.out("dump-single")
        proc = run_cli(["run", "ascend-dump-analyzer", "--inputs", str(a), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        self.assertEqual(result["status"], "ok")
        self.assertTrue(any(path.endswith("compatibility.json") for path in result["artifacts"]))
        self.assertFalse((out / "diff.json").exists(), "单份快照不走比对路径")

    def test_compare_preserves_partial_results(self):
        a, b = self._fixture()
        shutil.copyfile(a, b)
        damaged = a.parent / "damaged.json"
        write_text(damaged, "{invalid}")
        out = self.out("dump-partial")
        inputs = json.dumps([str(a), str(b), str(damaged)])
        proc = run_cli(["run", "ascend-dump-analyzer", "--inputs", inputs, "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        self.assertEqual(result["status"], "partial")
        self.assertIn("2 份已比对的快照未发现差异", result["findings"][0]["claim"])
        self.assertTrue(any(damaged.name in item for item in result["missing"]))
        self.assertEqual(result["data_needed"], [])
        self.assertIn(str(out / "diff.json"), result["artifacts"])
        structured = result["structured"]
        self.assertEqual(structured["coverage"]["files_compared"], 2)
        self.assertEqual(len(structured["coverage"]["skipped_files"]), 1)
        self.assertIn(damaged.name, json.dumps(structured["coverage"]["skipped_files"]))
        self.assertIn(
            "unreadable",
            [item["status"] for item in structured["coverage"]["compatibility"]],
        )


class DumpSingleTests(AnalyzerTestBase):
    """单份环境快照：看版本配套，不要求第二份。"""

    def _snapshot(self, name: str, toolkit: str = "9.2.0") -> Path:
        path = self.tmp / "dump-single" / name
        write_json(
            path,
            {
                "_meta": {"schema_version": "1.2", "status": "success"},
                "system": {"os_release": "Kylin V10", "machine": "aarch64", "release": "5.10.0"},
                "runtime": {
                    "python_version": "3.10.1",
                    "packages": {
                        "pip_list_raw": ["torch==2.7.1", "torch_npu==2.7.1.post11"]
                    },
                },
                "ascend": {
                    "toolkit": {"version": toolkit, "collection_status": "success"},
                    "driver": {"version": "24.1.0"},
                },
                "npu": {
                    "devices": [
                        {
                            "device_id": 0,
                            "name": "910B",
                            "chip_type": "Ascend910B",
                            "compatibility": "OK",
                        }
                    ]
                },
            },
        )
        return path

    def test_compatibility_facts(self):
        snapshot = self._snapshot("ok.json")
        out = self.out("dump-single-ok")
        proc = run_cli(
            ["run", "ascend-dump-analyzer", "--inputs", str(snapshot), "--out-dir", str(out)]
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        self.assertEqual(result["status"], "ok")
        claims = " ".join(item["claim"] for item in result["findings"])
        self.assertIn("torch_npu = 2.7.1.post11", claims)
        self.assertIn("软件配套匹配", claims)
        self.assertTrue(any(path.endswith("compatibility.json") for path in result["artifacts"]))
        self.assertFalse((out / "diff.json").exists(), "单份不应走比对路径")
        data = json.loads((out / "compatibility.json").read_text(encoding="utf-8"))
        structured = result["structured"]
        self.assertEqual(structured["software"]["status"], data["software"]["status"])
        self.assertEqual(structured["software"]["rule"], data["software"]["rule"])
        self.assertEqual(structured["software"]["deviation_count"], 0)
        self.assertEqual(structured["scene"], data.get("scene") or "unknown")
        self.assertTrue(
            any(row["component"] == "torch_npu" and row["version"] for row in structured["versions"])
        )

    def test_incomplete_snapshot_keeps_workload_and_collection_evidence(self):
        path = self._snapshot("collection-gap.json")
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        del snapshot["npu"]
        snapshot["_meta"].update(
            status="partial",
            timestamp="2026-08-28 10:00:02",
            collection={
                "npu": {"status": "failed", "errors": ["npu-smi unavailable"]},
                "ping": {"status": "skipped", "reason": "probes disabled"},
            },
        )
        loaded = "/opt/cann/8.3.RC1/lib/libascendcl.so"
        snapshot["workload"] = {"targets": {"worker-0": {
            "pid": 42,
            "start_time_ticks": 1234,
            "libraries": {"source": "proc_maps", "paths": [loaded]},
        }}}
        write_json(path, snapshot)
        out = self.out("dump-collection-gap")
        proc = run_cli(["run", "ascend-dump-analyzer", "--inputs", str(path), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        self.assertEqual(result["status"], "partial")
        self.assertTrue(any("npu-smi unavailable" in item for item in result["missing"]))
        self.assertTrue(any("业务进程配套未核对" in item for item in result["missing"]))
        self.assertFalse(any("ping" in item for item in result["missing"]))
        data = json.loads((out / "compatibility.json").read_text(encoding="utf-8"))
        self.assertEqual(data["software"]["status"], "matched")
        evidence = data["snapshot_evidence"]
        self.assertEqual(evidence["software_scope"], "collector_environment")
        self.assertEqual(evidence["collection"], snapshot["_meta"]["collection"])
        self.assertEqual(evidence["targets"]["worker-0"]["libraries"]["paths"], [loaded])
        gaps = result["structured"]["coverage"]["snapshot"]["gaps"]
        self.assertTrue(any("npu-smi unavailable" in item for item in gaps))
        self.assertTrue(any("业务进程配套未核对" in item for item in gaps))
        self.assertFalse(any("ping" in item for item in gaps))

    def test_deviation_keeps_raw_version(self):
        snapshot = self._snapshot("deviation.json", toolkit="8.3.RC1")
        out = self.out("dump-single-deviation")
        proc = run_cli(
            ["run", "ascend-dump-analyzer", "--inputs", str(snapshot), "--out-dir", str(out)]
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        claims = " ".join(item["claim"] for item in result["findings"])
        self.assertIn("软件配套偏离", claims)
        self.assertIn("8.3.RC1", claims, "报原值，不报小写归一后的值")
        self.assertIn("9.2.0", claims)
        self.assertFalse(result["data_needed"], "单份成功时不该向用户要第二份")
        data = json.loads((out / "compatibility.json").read_text(encoding="utf-8"))
        deviations = sum(
            check.get("status") == "deviation"
            for check in (data["software"].get("checks") or {}).values()
        )
        self.assertEqual(result["structured"]["software"]["deviation_count"], deviations)

    def test_compare_also_checks_each_snapshot(self):
        a = self._snapshot("compare-a.json", toolkit="9.2.0")
        b = self._snapshot("compare-b.json", toolkit="8.3.RC1")
        out = self.out("dump-compare-compat")
        proc = run_cli(
            [
                "run",
                "ascend-dump-analyzer",
                "--inputs",
                f"{a}\n{b}",
                "--out-dir",
                str(out),
            ]
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        claims = " ".join(item["claim"] for item in result["findings"])
        self.assertIn("配套偏离（compare-b.json", claims)
        self.assertIn("8.3.RC1", claims, "配套事实也要保留原始版本串")
        self.assertTrue(
            any(path.endswith("compatibility-02-compare-b.json") for path in result["artifacts"]),
            "每份快照的兼容性结果要作为产物登记",
        )
        expected = {}
        for index, name in enumerate(("compare-a.json", "compare-b.json"), 1):
            raw = json.loads(
                (out / f"compatibility-{index:02d}-{Path(name).stem}.json").read_text(encoding="utf-8")
            )
            expected[name] = raw["software"].get("status")
        actual = {
            item["name"]: item["status"]
            for item in result["structured"]["coverage"]["compatibility"]
        }
        self.assertEqual(actual, expected)

    def test_invalid_json_is_blocked_not_crashed(self):
        path = self.tmp / "dump-single" / "bad.json"
        write_text(path, "{not-json")
        out = self.out("dump-single-bad")
        proc = run_cli(
            ["run", "ascend-dump-analyzer", "--inputs", str(path), "--out-dir", str(out)]
        )
        self.assertEqual(proc.returncode, 1)
        result = read_result(out)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["reason"], "bad-input")
        self.assertIn("JSON", result["detail"])


class ProfCompareTests(AnalyzerTestBase):
    """两份单卡 NPU 文本导出：Host/Device 热点对比，不依赖第三方包。"""

    HEADER = (
        "Type,Accelerator Core,Name,Duration(us),Start Time(us),Stream ID,Device_id,"
        "Input Shapes,Output Shapes,Input Data Types,Output Data Types"
    )

    def _export(self, name: str, duration: int) -> Path:
        root = self.tmp / "prof" / name
        output = root / "ASCEND_PROFILER_OUTPUT"
        rows = [self.HEADER]
        for offset in (0, 2000):
            rows.append(
                f'MatMul,AI_CORE,aclnnMatmul,{duration},{100000 + offset},1,0,'
                f'"1024;1024","1024;1024","DT_BF16;DT_BF16","DT_BF16"'
            )
        rows.append(
            f'Vector,AI_VECTOR,aclnnAdd,{duration // 2},{105000},2,0,'
            f'"1024","1024","DT_BF16","DT_BF16"'
        )
        write_text(output / "kernel_details.csv", "\n".join(rows) + "\n")
        return root

    def test_two_single_card_exports(self):
        a = self._export("A", 1000)
        b = self._export("B", 1200)
        out = self.out("prof-compare")
        proc = run_cli(
            [
                "run",
                "prof-compare",
                "--inputs",
                f"{a}\n{b}",
                "--out-dir",
                str(out),
            ]
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        self.assertIn(result["status"], ("ok", "partial"))
        claims = " ".join(item["claim"] for item in result["findings"])
        self.assertIn("Device MatMul/AI_CORE", claims)
        self.assertIn("慢", claims)
        self.assertIn("0.400", claims)
        self.assertTrue((out / "prof_compare.json").is_file())
        self.assert_structured_only(out)
        detail = json.loads((out / "prof_compare.json").read_text(encoding="utf-8"))
        self.assertTrue(all("delta_self_ms" in row for row in detail["host"]))
        structured = result["structured"]
        expected_mode = detail.get("mode") or ("npu_gpu" if detail.get("gpu_path") else "npu_npu")
        self.assertEqual(structured["coverage"]["mode"], expected_mode)
        self.assertEqual(
            structured["coverage"]["base_path"],
            detail.get("base_path") or detail.get("gpu_path"),
        )
        self.assertEqual(structured["coverage"]["compare_path"], detail.get("npu_path"))
        self.assertEqual(structured["coverage"]["device_groups"], len(detail["device"]))
        self.assertEqual(structured["coverage"]["host_items"], len(detail["host"]))
        top = structured["device"]["degraded"][0]
        raw = next(
            row for row in detail["device"]
            if row["op"] == top["op"] and row["core"] == top["core"]
        )
        self.assertEqual(top["delta_ms"], raw["diff"]["delta_ms"])
        self.assertEqual(
            top["base_ms"],
            (raw.get("base") or raw.get("gpu") or {}).get("total_ms"),
        )
        report = run_cli(["run", "prof-compare", "--inputs", f"{a}\n{b}", "--out-dir", str(out), "--report"])
        self.assertEqual(report.returncode, 0, report.stdout + report.stderr)
        self.assertTrue((out / "prof_compare.md").is_file())
        self.assertEqual(detail, json.loads((out / "prof_compare.json").read_text(encoding="utf-8")))
        self.assertEqual(read_result(out)["structured"], structured)
        md_text = (out / "prof_compare.md").read_text(encoding="utf-8")
        self.assertIn(
            f"Device {len(detail['device'])} 组，Host {len(detail['host'])} 项",
            md_text,
        )
        self.assertIn("缺失耗时不按 0 计", md_text)

    def test_failed_rerun_does_not_reuse_previous_result(self):
        """先成功、再以坏输入复用同一输出目录：不能读回上一次的耗时差。"""
        a = self._export("stale-A", 1000)
        b = self._export("stale-B", 1200)
        bad = self.tmp / "prof" / "not-prof.json"
        write_json(bad, {"traceEvents": []})
        out = self.out("prof-compare-stale")
        first = run_cli(["run", "prof-compare", "--inputs", f"{a}\n{b}", "--out-dir", str(out)])
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        first_diff = json.loads((out / "prof_compare.json").read_text(encoding="utf-8"))
        first_structured = read_result(out)["structured"]

        second = run_cli(["run", "prof-compare", "--inputs", f"{bad}\n{b}", "--out-dir", str(out)])
        self.assertEqual(second.returncode, 1, second.stdout + second.stderr)
        result = read_result(out)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["reason"], "bad-input")
        self.assertEqual(result["inputs"][0]["path"], str(bad))
        self.assertIn("没有生成新的 prof_compare.json", result["detail"])
        self.assertEqual(result["findings"], [], "本次失败不能把旧结果标成新输入的 fact")
        self.assertEqual(result["structured"], {}, "失败不能沿用上一次读数")
        self.assertNotEqual(result["structured"], first_structured)
        self.assertEqual(
            json.loads((out / "prof_compare.json").read_text(encoding="utf-8")),
            first_diff,
            "旧结果文件要保留，但只属于上一次调用",
        )

    def test_mixed_pair_requires_gpu_baseline(self):
        npu = self._export("mixed", 1000)
        gpu = npu.parent / "rank.pt.trace.json"
        write_json(gpu, {"traceEvents": [
            {"name": "aten::matmul", "cat": "cpu_op", "ph": "X", "pid": 12,
             "tid": 12, "dur": 150, "ts": 100000},
            {"name": "MatMul", "cat": "kernel", "ph": "X", "pid": 0,
             "tid": 1, "dur": 600, "ts": 100200, "args": {"device": 0}},
        ]})
        out = self.out("mixed-gpu-first")
        proc = run_cli(["run", "prof-compare", "--inputs", f"{gpu}\n{npu}", "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        detail = json.loads((out / "prof_compare.json").read_text(encoding="utf-8"))
        matmul = next(row for row in detail["device"] if row["op"] == "MatMul")
        self.assertAlmostEqual(matmul["diff"]["delta_ms"], 1.4)
        self.assertEqual(detail["identity"]["base"]["device_type"], "GPU")
        self.assertEqual(detail["identity"]["compare"]["device_type"], "NPU")
        self.assertEqual(read_result(out)["structured"]["coverage"]["mode"], "npu_gpu")

        out = self.out("mixed-npu-first")
        proc = run_cli(["run", "prof-compare", "--inputs", f"{npu}\n{gpu}", "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        result = read_result(out)
        self.assertEqual(result["reason"], "bad-input")
        self.assertTrue(any("GPU trace 基准" in item for item in result["data_needed"]))
        self.assertIn("按顺序", result["detail"])
        self.assertFalse((out / "prof_compare.json").exists())

    def test_requires_two_sides(self):
        a = self._export("A", 1000)
        out = self.out("prof-compare-single")
        proc = run_cli(
            ["run", "prof-compare", "--inputs", str(a), "--out-dir", str(out)]
        )
        self.assertEqual(proc.returncode, 1)
        result = read_result(out)
        self.assertEqual(result["reason"], "bad-input")
        self.assertIn("两份", result["data_needed"][0])


class ClusterCompareTests(AnalyzerTestBase):
    HEADER = (
        "Step,Type,Index,Computing,Communication(Not Overlapped),Overlapped,Communication,"
        "Free,Stage,Bubble,Communication(Not Overlapped and Exclude Receive),Preparing"
    )

    def _cluster(self, name: str, stage: int) -> Path:
        root = self.tmp / "clusters" / name / "cluster_analysis_output"
        write_text(
            root / "cluster_step_trace_time.csv",
            "\n".join(
                [
                    self.HEADER,
                    f"1,rank,0,100000,20000,5000,25000,30000,{stage},0,20000,5000",
                    f"1,rank,1,110000,21000,5000,26000,31000,{stage + 1000},0,21000,6000",
                ]
            ),
        )
        write_json(root / "communication_group.json", {"collective": [[0, 1]], "p2p": [], "comm_group_parallel_info": []})
        return root.parent

    def test_compare(self):
        a = self._cluster("A", 155000)
        b = self._cluster("B", 215000)
        out = self.out("cluster-compare")
        proc = run_cli(["run", "cluster-compare", "--inputs", json.dumps([str(a), str(b)]), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        self.assertIn(result["status"], ("ok", "partial"))
        self.assert_structured_only(out)
        comparison_path = out / "comparison.json"
        comparison = json.loads(comparison_path.read_text(encoding="utf-8"))
        self.assertEqual(comparison["step_timing"]["stage_ms"], 60)
        self.assertEqual(comparison["rank_stage"][0]["delta_ms"], 60)
        self.assertIn(str(comparison_path), result["artifacts"])
        structured = result["structured"]
        self.assertEqual(structured["coverage"]["a"]["format"], "text")
        self.assertEqual(structured["coverage"]["a"]["steps"], 1)
        self.assertEqual(structured["coverage"]["a"]["ranks"], 2)
        self.assertEqual(structured["coverage"]["b"]["steps"], 1)
        self.assertEqual(structured["coverage"]["step_pairs"], comparison["step_timing"]["steps"])
        self.assertEqual(
            structured["coverage"]["matching_rank_pairs"],
            comparison["step_timing"]["matching_rank_pairs"],
        )
        self.assertEqual(structured["step_timing"]["stage_ms"], comparison["step_timing"]["stage_ms"])
        self.assertEqual(structured["communication"], comparison["communication"])

    def test_communication_ranking_and_unknown_timing_with_and_without_report(self):
        a = self._cluster("comm-A", 155000)
        b = self._cluster("comm-B", 215000)
        for root, elapsed in ((a, 0.007), (b, 0.01)):
            export = root / "cluster_analysis_output"
            sample = {"transit_time_ms": elapsed, "wait_time_ms": 0, "synchronization_time_ms": 0}
            incomplete = dict(sample)
            if root == a:
                incomplete.pop("transit_time_ms")
            write_json(export / "cluster_communication.json", {"(0,1)": {"1": {
                "AllReduce_0@group": {"communication_time_info": sample},
                "AllReduce_missing@group": {"communication_time_info": incomplete},
            }}})
        csv_path = b / "cluster_analysis_output" / "cluster_step_trace_time.csv"
        csv_text = csv_path.read_text(encoding="utf-8").replace("0,100000,", "0,,")
        write_text(csv_path, csv_text)
        out = self.out("communication-ranking")
        args = ["run", "cluster-compare", "--inputs", f"{a}\n{b}", "--out-dir", str(out)]
        proc = run_cli(args)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assert_structured_only(out)
        result = read_result(out)
        structured = result["structured"]
        self.assertIsNone(structured["step_timing"]["compute_ms"])
        self.assertEqual(structured["step_timing"]["coverage"]["compute"], 0)
        self.assertEqual(structured["communication"]["unit"], "μs")
        self.assertEqual(
            structured["communication"]["groups"]["AllReduce"],
            [{"name": "AllReduce_0", "a": 7.0, "b": 10.0, "delta": 3.0}],
        )
        comparison_path = out / "comparison.json"
        facts = json.loads(comparison_path.read_text(encoding="utf-8"))
        timing = facts["step_timing"]
        self.assertEqual(timing["stage_ms"], 60)
        self.assertIsNone(timing["compute_ms"])
        self.assertEqual(timing["coverage"]["compute"], 0)
        groups = facts["communication"]["groups"]
        self.assertEqual(facts["communication"]["unit"], "μs")
        self.assertEqual(groups["AllReduce"], [{"name": "AllReduce_0", "a": 7.0, "b": 10.0, "delta": 3.0}])
        self.assertIn("AllReduce_0", proc.stdout)
        self.assertNotIn("AllReduce_missing", proc.stdout)
        self.assertTrue(any("缺失的耗时样本" in note for note in facts["communication"]["notes"]))
        self.assertIn("计算 未采到", proc.stdout)
        rendered = run_cli([*args, "--report"])
        self.assertEqual(rendered.returncode, 0, rendered.stdout + rendered.stderr)
        for suffix in (".html", ".md"):
            report = (out / f"cluster_compare_report{suffix}").read_text(encoding="utf-8")
            self.assertIn("AllReduce_0", report)
            self.assertIn("未知", report)
            self.assertIn("A 侧 2 个 rank、1 个 step", report)
        self.assertEqual(facts, json.loads(comparison_path.read_text(encoding="utf-8")))
        self.assertEqual(read_result(out)["structured"], structured)

    def test_rank_coverage_mismatch_is_descriptive(self):
        a = self._cluster("coverage-A", 155000)
        b = self._cluster("coverage-B", 255000)
        csv_path = b / "cluster_analysis_output" / "cluster_step_trace_time.csv"
        lines = csv_path.read_text(encoding="utf-8").splitlines()
        write_text(csv_path, "\n".join([lines[0], lines[2]]))
        out = self.out("rank-coverage")
        proc = run_cli(["run", "cluster-compare", "--inputs", f"{a}\n{b}", "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        timing = json.loads((out / "comparison.json").read_text(encoding="utf-8"))["step_timing"]
        self.assertEqual(timing["pairs"][0]["rank_coverage"], {"a": 2, "b": 1, "common": 1, "match": False})
        self.assertEqual(timing["stage_ms"], 100.5)
        self.assertEqual(result["findings"][0]["kind"], "candidate")
        self.assertTrue(any("rank 集合不一致" in gap for gap in result["missing"]))
        self.assertEqual(result["structured"]["coverage"]["matching_rank_pairs"], 0)
        self.assertEqual(result["structured"]["coverage"]["step_pairs"], timing["steps"])
        self.assertEqual(result["structured"]["step_timing"]["stage_ms"], timing["stage_ms"])

    def test_nonoverlapping_steps_keep_shape_comparison(self):
        a = self._cluster("shape-A", 155000)
        b = self._cluster("shape-B", 215000)
        csv = b / "cluster_analysis_output" / "cluster_step_trace_time.csv"
        text = csv.read_text(encoding="utf-8").replace("\n1,rank,", "\n11,rank,")
        write_text(csv, text)
        out = self.out("shape-compare")
        proc = run_cli(["run", "cluster-compare", "--inputs", f"{a}\n{b}", "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        self.assertEqual(result["status"], "partial")
        self.assertIn("按采集顺序配对", result["summary"])
        self.assertTrue(any("仅用于形态比较" in gap for gap in result["missing"]))
        self.assertEqual(result["findings"][0]["kind"], "candidate")
        self.assert_structured_only(out)
        self.assertTrue(result["structured"]["coverage"]["shape_only"])


class ClusterAnalysisTests(AnalyzerTestBase):
    def test_report_assets_only_affect_report_cache(self):
        state_path = REPO / "scripts" / "analyzers" / "cluster-analysis" / "scripts" / "lib" / "workflow_state.py"
        spec = importlib.util.spec_from_file_location("cluster_workflow_state", state_path)
        state = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(state)
        source = self.tmp / "cache" / "source"
        source.mkdir(parents=True)
        skill = self.tmp / "cache" / "skill"
        output = self.out("workflow-cache")
        asset = skill / "scripts" / "report_assets" / "template.html"
        write_text(asset, "first")
        before = [state.cache_key(source, output, skill, {"skip_report": flag}) for flag in (True, False)]
        write_text(asset, "second")
        after = [state.cache_key(source, output, skill, {"skip_report": flag}) for flag in (True, False)]
        self.assertEqual(before[0], after[0])
        self.assertNotEqual(before[1], after[1])

    def test_two_cards_keep_json_comparison_after_upstream_update(self):
        root = self.tmp / "multi-card"
        for rank in (0, 1):
            card = root / f"rank{rank}_ascend_pt"
            write_json(card / f"profiler_info_{rank}.json", {"rank_id": rank})
            write_text(
                card / "ASCEND_PROFILER_OUTPUT" / "step_trace_time.csv",
                "Step,Computing,Communication(Not Overlapped),Overlapped,Communication,Free,Stage,Bubble\n"
                f"1,100000,{20000 + rank * 10000},5000,{25000 + rank * 10000},30000,{155000 + rank * 10000},0\n",
            )
        out = self.out("multi-card")
        proc = run_cli(["run", "cluster-analysis", "--inputs", str(root), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        state = json.loads((out / "workflow_status.json").read_text(encoding="utf-8"))
        self.assertNotEqual(state["stages"]["compare_fallback"]["status"], "failed")
        self.assertTrue((out / "compare" / "compare_analysis_result.json").is_file())
        self.assert_structured_only(out)
        timing = json.loads((out / "step_timing.json").read_text(encoding="utf-8"))
        self.assertEqual(timing["longest_step"]["slowest_rank"], 1)
        self.assertEqual(timing["widest_step"]["rank_spread_ms"], 10)
        detail = json.loads((out / "compare" / "compare_details.json").read_text(encoding="utf-8"))
        self.assertIn("communication", detail)
        structured = read_result(out)["structured"]
        self.assertEqual(set(structured["coverage"]["observed_ranks"]), {0, 1})
        self.assertEqual(structured["coverage"]["unique_step_count"], 1)
        self.assertEqual(structured["timing"]["longest_step"], timing["longest_step"])
        self.assertEqual(structured["timing"]["widest_step"], timing["widest_step"])

    def test_mixed_prof_scope_does_not_rank_whole_prof_as_step(self):
        root = self.tmp / "mixed-scope"
        for rank, step, stage in ((0, "1", 155000), (1, "", 955000)):
            card = root / f"rank{rank}_ascend_pt"
            write_json(card / f"profiler_info_{rank}.json", {"rank_id": rank})
            write_text(card / "ASCEND_PROFILER_OUTPUT" / "step_trace_time.csv",
                       "Step,Computing,Communication(Not Overlapped),Free,Stage\n"
                       f"{step},100000,20000,35000,{stage}\n")
        out = self.out("mixed-scope")
        proc = run_cli(["run", "cluster-analysis", "--inputs", str(root), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        timing = json.loads((out / "step_timing.json").read_text(encoding="utf-8"))
        self.assertTrue(timing["mixed_scope"])
        self.assertEqual({row["step"] for row in timing["steps"]}, {"1", "prof"})
        self.assertIsNone(timing["longest_step"])
        self.assertIsNone(timing["widest_step"])
        self.assertNotIn("Stage 耗时最长", proc.stdout)
        result = read_result(out)
        self.assertTrue(result["structured"]["coverage"]["mixed_scope"])
        self.assertEqual(result["structured"]["coverage"]["scope"], timing["scope"])
        self.assertIsNone(result["structured"]["timing"]["longest_step"])
        self.assertIsNone(result["structured"]["timing"]["widest_step"])

    def test_single_card(self):
        card = self.tmp / "ca" / "card0_ascend_pt" / "ASCEND_PROFILER_OUTPUT"
        write_text(
            card / "step_trace_time.csv",
            "Step,Computing,Communication(Not Overlapped),Overlapped,Communication,Free,Stage,Bubble\n"
            "1,100000,20000,5000,25000,30000,155000,0\n"
            "2,110000,21000,5000,26000,31000,167000,0\n",
        )
        write_json(self.tmp / "ca" / "card0_ascend_pt" / "profiler_info_0.json", {"rank_id": 0})
        out = self.out("cluster-analysis")
        proc = run_cli(
            ["run", "cluster-analysis", "--inputs", json.dumps([str(self.tmp / "ca")]), "--out-dir", str(out)],
            timeout=300,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        self.assertIn(result["status"], ("ok", "partial"))
        self.assert_structured_only(out)
        timing_path = out / "step_timing.json"
        timing = json.loads(timing_path.read_text(encoding="utf-8"))
        self.assertEqual(timing["longest_step"]["step"], "2")
        self.assertEqual(timing["longest_step"]["stage_mean_ms"], 167)
        self.assertIsNone(timing["widest_step"])
        state = json.loads((out / "workflow_status.json").read_text(encoding="utf-8"))
        structured = result["structured"]
        self.assertEqual(
            structured["coverage"]["observed_ranks"],
            state["coverage"]["observed_ranks"],
        )
        self.assertEqual(
            structured["coverage"]["stages"],
            {
                str(name): (item or {}).get("status")
                for name, item in state["stages"].items()
                if isinstance(item, dict)
            },
        )
        self.assertEqual(structured["coverage"]["mixed_scope"], timing["mixed_scope"])
        self.assertEqual(structured["coverage"]["scope"], timing["scope"])
        self.assertEqual(structured["timing"]["longest_step"], timing["longest_step"])
        self.assertEqual(structured["timing"]["widest_step"], timing["widest_step"])
        report = run_cli(["run", "cluster-analysis", "--inputs", str(self.tmp / "ca"), "--out-dir", str(out), "--report"])
        self.assertEqual(report.returncode, 0, report.stdout + report.stderr)
        self.assertTrue((out / "performance_report.html").is_file())
        self.assertEqual(timing, json.loads(timing_path.read_text(encoding="utf-8")))
        self.assertEqual(read_result(out)["structured"], structured)
        detect = json.loads((out / "detect_result.json").read_text(encoding="utf-8"))
        coverage = detect.get("coverage") or {}
        html_text = (out / "performance_report.html").read_text(encoding="utf-8")
        self.assertIn("结论只覆盖本次提供的采集范围", html_text)
        self.assertIn(
            f"覆盖 {len(coverage.get('observed_ranks') or [])} 个 rank、"
            f"{coverage.get('unique_step_count', '未知')} 个 step",
            html_text,
        )
        self.assertFalse((self.tmp / "ca" / "cluster_analysis_output").exists(), "单卡分析不应写输入目录")


class CpuHostTests(AnalyzerTestBase):
    def test_synthetic_trace(self):
        generated = self.tmp / "cpu" / "case"
        generator = REPO / "tests" / "fixtures" / "analyzers" / "generate_cpu_trace.py"
        proc = subprocess.run(
            [sys.executable, str(generator), "--output", str(generated)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=BASE_ENV,
            timeout=180,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        trace = generated / "synthetic_256_capture.tar.gz"
        self.assertTrue(trace.is_file())
        out = self.out("cpu")
        proc = run_cli(["run", "cpu-host-performance", "--inputs", json.dumps([str(trace)]), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = read_result(out)
        self.assertEqual(result["status"], "ok")
        self.assert_structured_only(out)
        original = json.loads((out / "report_data.json").read_text(encoding="utf-8"))
        self.assertIn("runtime_sec", original["metrics"]["ai_rankings"]["top"])
        self.assertTrue(all(item["kind"] == "candidate" for item in result["findings"]
                            if "diagnosis" in item["evidence"]))
        structured = result["structured"]
        metrics = original["metrics"]
        self.assertEqual(structured["coverage"]["events_ok"], metrics["events_ok"])
        self.assertEqual(structured["coverage"]["available"], sorted(metrics["available"]))
        self.assertEqual(
            structured["coverage"]["cpu_observation_coverage"],
            metrics["cpu_observation_coverage"],
        )
        self.assertEqual(structured["scheduling"]["lat_p99"], metrics["sched"]["lat_p99"])
        self.assertEqual(structured["scheduling"]["lat_count"], metrics["sched"]["lat_count"])
        self.assertEqual(
            structured["ai_rankings"]["duration_sec"],
            metrics["ai_rankings"]["duration_sec"],
        )
        self.assertEqual(
            structured["ai_rankings"]["top_runtime_sec"],
            metrics["ai_rankings"]["top"]["runtime_sec"]["processes"][:5],
        )
        self.assertEqual(
            structured["diagnosis"]["host_status"],
            original["diagnosis"]["host_status"],
        )
        self.assertTrue(structured["coverage"]["bind_design_available"])
        report = run_cli(["run", "cpu-host-performance", "--inputs", str(trace), "--out-dir", str(out), "--report"])
        self.assertEqual(report.returncode, 0, report.stdout + report.stderr)
        self.assertTrue((out / "hostbound_report.html").is_file())
        new = json.loads((out / "report_data.json").read_text(encoding="utf-8"))
        self.assertEqual(original["metrics"]["ai_rankings"], new["metrics"]["ai_rankings"])
        self.assertEqual(original["diagnosis"], new["diagnosis"])
        self.assertEqual(read_result(out)["structured"], structured)
        html_text = (out / "hostbound_report.html").read_text(encoding="utf-8")
        cov = metrics["cpu_observation_coverage"]
        self.assertIn(
            f"{cov['cores_with_utilization']}/{cov['total_cores']} CPU 有有效观测",
            html_text,
        )
        self.assertIn(f"调度配对样本 {metrics['sched']['lat_count']} 个", html_text)
        self.assertTrue(any("cpu_binder_simple.py" in item for item in result["artifacts"]))
        self.assertTrue(any("bind_design.json" in item for item in result["artifacts"]))


class UnsupportedInputTests(AnalyzerTestBase):
    def test_cluster_compare_requires_two_dirs(self):
        one = self.tmp / "clusters" / "only" / "cluster_analysis_output"
        one.mkdir(parents=True, exist_ok=True)
        out = self.out("unsupported")
        proc = run_cli(["run", "cluster-compare", "--inputs", json.dumps([str(one.parent)]), "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(read_result(out)["reason"], "bad-input")


class PythonVersionTests(unittest.TestCase):
    PYTHON39_RUNTIME_APIS = (
        "removeprefix(",
        "removesuffix(",
        "functools.cache(",
        "math.lcm(",
        "itertools.pairwise(",
        ".bit_count(",
        "zoneinfo",
        "graphlib",
        "asyncio.to_thread(",
        "ast.unparse(",
    )

    def test_analyzer_sources_keep_python38_string_api(self):
        """README 声明分析器可在 Python 3.8 运行：不得用 3.9+ 才有的运行时 API。"""
        offenders = []
        for path in (REPO / "scripts" / "analyzers").rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            hits = [api for api in self.PYTHON39_RUNTIME_APIS if api in text]
            if hits:
                offenders.append(f"{path.relative_to(REPO)}: {', '.join(hits)}")
        self.assertEqual(offenders, [])


class PluginRemovalTests(AnalyzerTestBase):
    def test_plugin_package_is_gone(self):
        self.assertFalse((REPO / "dsh-plugins" / "dsh-sleuth-analyzers").exists())

    def test_diagnose_uses_builtin_cli(self):
        skill = (REPO / "skills" / "diagnose" / "SKILL.md").read_text(encoding="utf-8")
        self.assertNotIn("sleuth_analyze", skill)
        deep = (
            REPO / "skills" / "diagnose" / "references" / "steps" / "5-deep-dive.md"
        ).read_text(encoding="utf-8")
        self.assertIn("scripts/analyzers/cli.py", deep, "深度排查步骤要给出分析器入口")
        self.assertIn("analyzer-dispatch.md", deep)
        dispatch = (REPO / "skills" / "diagnose" / "references" / "analyzer-dispatch.md").read_text(encoding="utf-8")
        self.assertIn("scripts/analyzers/cli.py", dispatch)
        self.assertIn("SLEUTH_ANALYZERS", dispatch)
        collect = (REPO / "skills" / "diagnose" / "references" / "collector-dispatch.md").read_text(encoding="utf-8")
        self.assertIn("scripts/collectors/", collect)


class CallChainTests(AnalyzerTestBase):
    """Agent 的调用链路：发现（list）→ 选择（dispatch 表）→ 调用（CLI）三处必须对得上。"""

    def _registry(self) -> set:
        proc = run_cli(["list", "--json"], enabled=False)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return {item["name"] for item in json.loads(proc.stdout)}

    def test_dispatch_table_and_registry_agree(self):
        dispatch = (REPO / "skills" / "diagnose" / "references" / "analyzer-dispatch.md").read_text(encoding="utf-8")
        named = set(re.findall(r"^\|\s*[^|]+\|\s*`([a-z0-9][a-z0-9_-]+)`\s*\|", dispatch, re.MULTILINE))
        registry = self._registry()
        self.assertTrue(named, "选择表里没有解析出任何分析器名")
        self.assertEqual(named - registry, set(), "选择表提到了不存在的分析器")
        self.assertEqual(registry - named, set(), "有分析器没进选择表，Agent 选不到它")

    def test_list_json_gives_inputs_and_purpose(self):
        proc = run_cli(["list", "--json"], enabled=False)
        items = {item["name"]: item for item in json.loads(proc.stdout)}
        self.assertIn("ibmc_analyzer", items)
        self.assertIn("dump_info", items["ibmc_analyzer"]["inputs"])
        self.assertTrue(items["ibmc_analyzer"]["purpose"])

    def test_status_reports_source_and_installed(self):
        proc = run_cli(["status", "--json"], enabled=False)
        payload = json.loads(proc.stdout)
        self.assertIn("source", payload)
        self.assertTrue(any(item["name"] == "ibmc_analyzer" and item["installed"] for item in payload["analyzers"]))



if __name__ == "__main__":
    unittest.main()
