#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""客户现场采集器的清单、交付说明与打包测试。

打包只复制文件，不执行采集、不访问网络；测试也不运行任何采集脚本。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path, PurePosixPath

REPO = Path(__file__).resolve().parent.parent
CLI = REPO / "scripts" / "collectors" / "cli.py"
BASE_ENV = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}


def run_cli(args, timeout: int = 120, cli: Path = CLI):
    return subprocess.run(
        [sys.executable, str(cli), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=BASE_ENV,
        timeout=timeout,
    )


class CollectorTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="sleuth-collectors-")).resolve()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def bundle(self, name: str) -> Path:
        out = self.tmp / "bundles" / name
        proc = run_cli(["bundle", name, "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return out

    def base_context(self, **overrides) -> dict:
        context = {
            "purpose": "确认 Host 调度是否拖慢 NPU",
            "hypothesis": "业务核被其他进程抢占，step 时间周期性抖动",
            "evidence_gap": "缺少业务窗口内 CPU 调度切换与频率证据",
            "target": "训练节点 8（宿主机，非容器）",
            "environment": "Linux 宿主机，root 已授权",
            "time_window": "2026-12-07 14:00-14:10",
            "existing_evidence": ["plog 已覆盖同一时间窗"],
        }
        context.update(overrides)
        return context

    def write_context(self, label: str, context: dict) -> Path:
        path = self.tmp / "contexts" / f"{label}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(context, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def package_zip(self, label: str, names: list[str], context: dict) -> tuple[Path, dict]:
        out = self.tmp / "packages" / label
        ctx = self.write_context(label, context)
        proc = run_cli(
            ["bundle", *names, "--out-dir", str(out), "--context", str(ctx), "--zip", "--json"]
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return out, json.loads(proc.stdout)

    def extract_package(self, label: str, zip_path: Path) -> Path:
        root = self.tmp / "extracted" / label
        with zipfile.ZipFile(zip_path) as archive:
            archive.extractall(root)
        return root

    def read_manifest(self, root: Path) -> dict:
        return json.loads((root / "collector.json").read_text(encoding="utf-8"))


class RegistryTests(CollectorTestBase):
    def test_list_json_has_expected_collectors(self):
        proc = run_cli(["list", "--json"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        items = {item["name"]: item for item in json.loads(proc.stdout)}
        for name in (
            "env-snapshot",
            "cpu-trace",
            "network-evidence",
            "cpu-power-audit",
            "ibmc-dump",
            "ascend-logs",
        ):
            self.assertIn(name, items)
            self.assertTrue(items[name]["purpose"])
            self.assertTrue(items[name]["outputs"])
            self.assertIn(items[name]["kind"], ("script", "manual"))

    def test_show_gives_delivery_fields(self):
        proc = run_cli(["show", "env-snapshot", "--json"])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        for key in ("purpose", "environments", "privilege", "impact", "outputs", "consumer", "verification"):
            self.assertTrue(payload[key], key)
        self.assertTrue(payload["source_command"].startswith("python3 "))
        self.assertTrue(payload["installed"])
        self.assertEqual(payload["consumer"], "ascend-dump-analyzer")
        entry, = payload["files"]
        source = Path(entry["source_absolute"])
        self.assertTrue(source.is_absolute())
        self.assertTrue(source.is_file())
        self.assertEqual(entry["target"], source.name)
        customer = payload["customer_instructions"]
        self.assertIn(payload["bundle_command"], customer)
        self.assertIn("snapshot-<host>.json", customer)
        self.assertIn("发回报错或终端输出", customer)
        self.assertNotIn(entry["source"], customer)
        self.assertNotIn(str(source), customer)
        self.assertNotIn(payload["consumer"], customer)
        human = run_cli(["show", "env-snapshot"])
        self.assertEqual(human.returncode, 0, human.stderr)
        self.assertIn(str(source), human.stdout)

    def test_missing_dependency_has_no_customer_instructions_or_bundle(self):
        # Simulate a partial checkout with a readable entry and one missing import.
        root = self.tmp / "partial checkout"
        cli = root / "scripts" / "collectors" / "cli.py"
        cli.parent.mkdir(parents=True)
        for name in ("cli.py", "registry.py"):
            shutil.copyfile(CLI.with_name(name), cli.with_name(name))
        scripts = [
            "scripts/collectors/cpu-host/scripts/collect_network_evidence.py",
            "scripts/collectors/cpu-host/hostbind/__init__.py",
        ]
        for path in scripts:
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO / path, target)

        show = run_cli(["show", "network-evidence", "--json"], cli=cli)
        self.assertEqual(show.returncode, 1)
        payload = json.loads(show.stdout)
        self.assertFalse(payload["installed"])
        self.assertIsNone(payload["customer_instructions"])
        absent, = [item for item in payload["files"] if not item["exists"]]
        self.assertEqual(absent["target"], "hostbind/network.py")
        self.assertTrue(Path(absent["source_absolute"]).is_absolute())
        out = self.tmp / "must-not-exist"
        bundle = run_cli(["bundle", "network-evidence", "--out-dir", str(out), "--json"], cli=cli)
        self.assertEqual(bundle.returncode, 1)
        self.assertIn(absent["source_absolute"], bundle.stderr)
        self.assertFalse(out.exists())

    def test_show_high_cost_does_not_present_executable_command(self):
        proc = run_cli(["show", "cpu-trace"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("高成本采集", proc.stdout)
        self.assertIn("清单里不直接给可执行命令", proc.stdout)

    def test_unknown_name_is_rejected(self):
        proc = run_cli(["show", "does-not-exist"])
        self.assertEqual(proc.returncode, 2)

    def test_every_collector_is_in_dispatch_doc(self):
        doc = (REPO / "skills" / "diagnose" / "references" / "collector-dispatch.md").read_text(
            encoding="utf-8"
        )
        for name in (
            "env-snapshot",
            "cpu-trace",
            "network-evidence",
            "cpu-power-audit",
            "ibmc-dump",
            "ascend-logs",
        ):
            self.assertIn(f"`{name}`", doc, f"采集器 {name} 没有进推荐表，Agent 选不到")

    def test_gate_binds_collector_reference(self):
        gates = (REPO / "skills" / "diagnose" / "references" / "collect-gates.yaml").read_text(
            encoding="utf-8"
        )
        self.assertIn("id: collector-tooling", gates)
        self.assertIn("sleuth-collectors", gates)
        self.assertTrue((REPO / "references" / "tools" / "sleuth-collectors.yaml").is_file())


class BundleTests(CollectorTestBase):
    def test_script_bundle_contains_files_readme_and_hashes(self):
        out = self.bundle("env-snapshot")
        self.assertTrue((out / "msprechecker_dump.py").is_file())
        self.assertTrue((out / "README.md").is_file())
        manifest = json.loads((out / "collector.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["name"], "env-snapshot")
        self.assertTrue(manifest["files"])
        for item in manifest["files"]:
            digest = hashlib.sha256((out / item["path"]).read_bytes()).hexdigest()
            self.assertEqual(digest, item["sha256"])
        self.assertIn("--no-probes", manifest["command"])
        customer = (out / "README.md").read_text(encoding="utf-8")
        show = json.loads(run_cli(["show", "env-snapshot", "--json"]).stdout)
        self.assertEqual(customer, show["customer_instructions"])
        self.assertIn("snapshot-<host>.json", customer)
        self.assertNotIn("ascend-dump-analyzer", customer)
        audit = json.loads((out / "collector-audit.json").read_text(encoding="utf-8"))
        self.assertEqual(audit["collectors"][0]["consumer"], "ascend-dump-analyzer")
        self.assertNotIn("consumer", manifest)
        self.assertIn("authorization", audit["provenance"])
        self.assertNotIn("authorization", manifest["upstream"])
        self.assertEqual(audit["context"], {})
        self.assertEqual(audit["package"]["excluded"], [])
        self.assertEqual(audit["package"]["decisions"], [])
        self.assertEqual(audit["package"]["warnings"], [])

    def test_network_bundle_keeps_import_layout(self):
        out = self.tmp / "bundles" / "network with spaces"
        proc = run_cli(["bundle", "network-evidence", "--out-dir", str(out), "--json"])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        bundle = json.loads(proc.stdout)
        expected = {
            "scripts/collect_network_evidence.py",
            "hostbind/__init__.py",
            "hostbind/network.py",
            "collector.json",
            "README.md",
        }
        self.assertEqual({item["path"] for item in bundle["delivery_files"]}, expected)
        for item in bundle["delivery_files"]:
            path = Path(item["absolute_path"])
            self.assertEqual(path, out / item["path"])
            self.assertTrue(path.is_file())
        self.assertEqual(Path(bundle["internal_audit"]), out / "collector-audit.json")
        customer = (out / "README.md").read_text(encoding="utf-8")
        self.assertIn("sudo python3 scripts/collect_network_evidence.py --interval 10 --output network-window.json", customer)
        self.assertIn("hostbind/network.py", customer)
        self.assertNotIn(str(out), customer)
        self.assertIn("collector.json", customer)
        self.assertNotIn("collector-audit.json", customer)
        self.assertTrue((out / "scripts" / "collect_network_evidence.py").is_file())
        self.assertTrue((out / "hostbind" / "network.py").is_file())
        code = "import sys; sys.path.insert(0, 'scripts'); import hostbind.network; print('ok')"
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(out),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=BASE_ENV,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("ok", proc.stdout)

    def test_manual_bundle_copies_instruction(self):
        out = self.bundle("ibmc-dump")
        self.assertTrue((out / "ibmc-dump.md").is_file())
        self.assertTrue((out / "README.md").is_file())
        manifest = json.loads((out / "collector.json").read_text(encoding="utf-8"))
        self.assertIsNone(manifest["command"])
        self.assertTrue(manifest["steps"])
        for filename in ("ibmc-dump.md", "README.md"):
            customer = (out / filename).read_text(encoding="utf-8")
            self.assertIn("浏览器下载目录", customer)
            self.assertIn("dump_info/", customer)
            self.assertNotIn("ibmc_analyzer", customer)
            self.assertNotIn("scripts/analyzers/", customer)

    def test_cpu_trace_bundle_recommends_scoped_capture(self):
        context = self.base_context(
            params={"cpu-trace": {"cpu_list": "0-7,16"}},
            justifications={"cpu-trace": "只有 Host 调度证据能区分抢占与算子耗时"},
            approvals={"cpu-trace": "工程师已确认 14:00-14:10 窗口，root 已授权"},
        )
        _, payload = self.package_zip("cpu-trace-scoped", ["cpu-trace"], context)
        root = self.extract_package("cpu-trace-scoped", Path(payload["zip"]))
        manifest = self.read_manifest(root)
        command = manifest["command"]
        for option in (
            "--minimal", "--no-hostbound", "--no-ascend-dump", "--duration 5",
            "--buffer-size 1024", "--cpu-list '0-7,16'",
        ):
            self.assertIn(option, command)
        self.assertNotIn("<业务CPU列表>", command)
        self.assertNotIn(" -p ", command)
        self.assertIn("每 CPU 请求 1 MiB", manifest["impact"])
        customer = (root / "README.md").read_text(encoding="utf-8")
        for expected in ("root", "获批的采集窗口", "逻辑 CPU 编号", "当前目录", ".tar.gz"):
            self.assertIn(expected, customer)

    def test_high_cost_legacy_bundle_is_refused(self):
        out = self.tmp / "bundles" / "cpu-trace-legacy"
        proc = run_cli(["bundle", "cpu-trace", "--out-dir", str(out)])
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("--context", proc.stderr)
        self.assertFalse(out.exists())

    def test_bundle_does_not_run_collection(self):
        out = self.tmp / "bundles" / "no-run"
        proc = run_cli(["bundle", "env-snapshot", "--out-dir", str(out), "--json"])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(list(out.glob("snapshot*.json")), [], "打包不应执行采集")
        self.assertFalse((out / "result.json").exists())

    def test_bundle_refuses_non_empty_dir(self):
        out = self.tmp / "bundles" / "occupied"
        out.mkdir(parents=True)
        (out / "keep.txt").write_text("keep", encoding="utf-8")
        proc = run_cli(["bundle", "env-snapshot", "--out-dir", str(out)])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("拒绝覆盖", proc.stderr)
        self.assertTrue((out / "keep.txt").is_file(), "拒绝时不应改动已有文件")


class PackageTests(CollectorTestBase):
    def test_zip_extracts_with_scripts_and_dependencies(self):
        context = self.base_context()
        out, payload = self.package_zip(
            "multi", ["env-snapshot", "network-evidence", "cpu-power-audit"], context
        )
        zip_path = Path(payload["zip"])
        self.assertTrue(zip_path.is_file())
        self.assertEqual({item["kind"] for item in payload["delivery_files"]}, {"zip"})
        root = self.extract_package("multi", zip_path)
        self.assertTrue((root / "README.md").is_file())
        manifest = self.read_manifest(root)
        self.assertEqual(manifest["schema_version"], 3)
        self.assertEqual(
            [collector["name"] for collector in manifest["collectors"]],
            ["env-snapshot", "network-evidence", "cpu-power-audit"],
        )
        audit = json.loads((out / "collector-audit.json").read_text(encoding="utf-8"))
        with zipfile.ZipFile(zip_path) as archive:
            self.assertNotIn("collector-audit.json", archive.namelist())
        self.assertEqual(Path(payload["internal_audit"]), out / "collector-audit.json")
        self.assertTrue(audit["collectors"][0]["files"][0]["source_absolute"])
        for collector in manifest["collectors"]:
            for file_entry in collector["files"]:
                path = root / file_entry["path"]
                self.assertTrue(path.is_file(), file_entry["path"])
                self.assertEqual(
                    hashlib.sha256(path.read_bytes()).hexdigest(), file_entry["sha256"]
                )
        self.assertTrue((root / "collectors" / "network-evidence" / "hostbind" / "network.py").is_file())
        code = (
            "import sys; sys.path.insert(0, 'collectors/network-evidence'); "
            "import hostbind.network; print('ok')"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=BASE_ENV,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("ok", proc.stdout)

    def test_readme_commands_match_package_paths(self):
        context = self.base_context()
        out, payload = self.package_zip(
            "commands", ["env-snapshot", "network-evidence", "cpu-power-audit"], context
        )
        root = self.extract_package("commands", Path(payload["zip"]))
        readme = (root / "README.md").read_text(encoding="utf-8")
        manifest = self.read_manifest(root)
        for collector in manifest["collectors"]:
            self.assertEqual(collector["status"], "ready")
            self.assertIn(collector["entry"], readme)
            self.assertIn(collector["command"], readme)
            self.assertTrue((root / collector["entry"]).is_file())
            paths = re.findall(r"(?<![\w/])([A-Za-z0-9_./-]+\.(?:py|sh))", collector["command"])
            self.assertTrue(any((root / path).is_file() for path in paths), paths)
        self.assertNotIn("source_absolute", readme)

    def test_multi_collector_paths_do_not_collide(self):
        context = self.base_context(
            params={"cpu-trace": {"cpu_list": "0-7,16"}},
            justifications={"cpu-trace": "只有 Host 调度证据能区分抢占与算子耗时"},
            approvals={"cpu-trace": "工程师已确认采集窗口与 root 权限"},
        )
        names = ["env-snapshot", "cpu-trace", "network-evidence", "cpu-power-audit"]
        out, payload = self.package_zip("collision", names, context)
        root = self.extract_package("collision", Path(payload["zip"]))
        manifest = self.read_manifest(root)
        paths = [
            file_entry["path"]
            for collector in manifest["collectors"]
            for file_entry in collector["files"]
        ]
        self.assertEqual(len(paths), len(set(paths)))
        for collector in manifest["collectors"]:
            for file_entry in collector["files"]:
                self.assertTrue(
                    file_entry["path"].startswith(f"collectors/{collector['name']}/"),
                    file_entry["path"],
                )
        with zipfile.ZipFile(Path(payload["zip"])) as archive:
            names_in_zip = archive.namelist()
        self.assertEqual(len(names_in_zip), len(set(names_in_zip)))
        for name in names_in_zip:
            self.assertNotIn("..", name)
            self.assertFalse(PurePosixPath(name).is_absolute())

    def test_existing_evidence_is_not_repackaged(self):
        context = self.base_context(already_collected=["env-snapshot"])
        out, payload = self.package_zip(
            "no-repeat", ["env-snapshot", "network-evidence"], context
        )
        self.assertEqual([item["collector"] for item in payload["excluded"]], ["env-snapshot"])
        root = self.extract_package("no-repeat", Path(payload["zip"]))
        manifest = self.read_manifest(root)
        self.assertNotIn("env-snapshot", [collector["name"] for collector in manifest["collectors"]])
        readme = (root / "README.md").read_text(encoding="utf-8")
        self.assertIn("不重复采集", readme)
        with zipfile.ZipFile(Path(payload["zip"])) as archive:
            self.assertFalse(
                any(name.startswith("collectors/env-snapshot/") for name in archive.namelist())
            )

        only = self.tmp / "packages" / "no-repeat-only"
        ctx = self.write_context("no-repeat-only", context)
        proc = run_cli(
            ["bundle", "env-snapshot", "--out-dir", str(only), "--context", str(ctx), "--zip"]
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("没有可打包的采集器", proc.stderr)

    def test_customer_manifest_and_audit_are_separated(self):
        context = self.base_context(
            params={"cpu-trace": {"cpu_list": "0-7,16"}},
            justifications={"cpu-trace": "只有 Host 调度证据能区分抢占与算子耗时"},
            approvals={"cpu-trace": "工程师已确认采集窗口与 root 权限"},
            decisions=[{"collector": "ascend-logs", "decision": "skipped", "reason": "已有同时间窗日志"}],
        )
        _, payload = self.package_zip(
            "separated", ["env-snapshot", "cpu-trace", "ascend-logs"], context
        )
        out = Path(payload["bundle_dir"])
        root = self.extract_package("separated", Path(payload["zip"]))
        customer = self.read_manifest(root)
        audit = json.loads((out / "collector-audit.json").read_text(encoding="utf-8"))
        with zipfile.ZipFile(Path(payload["zip"])) as archive:
            self.assertNotIn("collector-audit.json", archive.namelist())
        self.assertEqual(Path(payload["internal_audit"]), out / "collector-audit.json")
        self.assertNotIn("warnings", customer)
        self.assertNotIn("excluded", customer["package"])
        self.assertNotIn("decisions", customer["package"])
        self.assertNotIn("authorization", customer["provenance"])
        for collector in customer["collectors"]:
            for key in ("consumer", "verification", "notes", "sensitive", "justification", "approval"):
                self.assertNotIn(key, collector)
            for file_entry in collector["files"]:
                self.assertNotIn("source_absolute", file_entry)
        self.assertEqual(
            [decision["collector"] for decision in audit["package"]["decisions"]], ["ascend-logs"]
        )
        self.assertIn("已有同时间窗日志", audit["package"]["warnings"][-1])
        self.assertEqual(
            audit["context"]["justifications"]["cpu-trace"],
            "只有 Host 调度证据能区分抢占与算子耗时",
        )
        self.assertTrue(audit["collectors"][0]["files"][0]["source_absolute"])
        self.assertIn("authorization", audit["provenance"])
        self.assertEqual(audit["collectors"][0]["consumer"], "ascend-dump-analyzer")
        by_name = {collector["name"]: collector for collector in audit["collectors"]}
        self.assertTrue(by_name["env-snapshot"]["verification"])
        self.assertTrue(by_name["env-snapshot"]["notes"])
        self.assertTrue(by_name["env-snapshot"]["sensitive"])
        self.assertEqual(
            by_name["cpu-trace"]["justification"], "只有 Host 调度证据能区分抢占与算子耗时"
        )
        self.assertEqual(by_name["cpu-trace"]["approval"], "工程师已确认采集窗口与 root 权限")
        self.assertEqual(
            [item["collector"] for item in audit["package"]["excluded"]], ["ascend-logs"]
        )
        self.assertNotIn("回传后核对", (root / "README.md").read_text(encoding="utf-8"))

    def test_context_without_zip_separates_delivery_and_audit(self):
        context = self.base_context()
        out = self.tmp / "packages" / "no-zip"
        ctx = self.write_context("no-zip", context)
        proc = run_cli(
            [
                "bundle",
                "env-snapshot",
                "network-evidence",
                "--out-dir",
                str(out),
                "--context",
                str(ctx),
                "--json",
            ]
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertIsNone(payload["zip"])
        delivery = {item["path"] for item in payload["delivery_files"]}
        self.assertIn("collector.json", delivery)
        self.assertIn("README.md", delivery)
        self.assertNotIn("collector-audit.json", delivery)
        customer = json.loads((out / "collector.json").read_text(encoding="utf-8"))
        audit = json.loads((out / "collector-audit.json").read_text(encoding="utf-8"))
        self.assertNotIn("consumer", customer["collectors"][0])
        self.assertEqual(audit["collectors"][0]["consumer"], "ascend-dump-analyzer")
        self.assertEqual(Path(payload["internal_audit"]), out / "collector-audit.json")
        self.assertTrue((out / "collector-audit.json").is_file())

    def test_decisions_skip_and_defer_are_recorded(self):
        context = self.base_context(
            decisions=[
                {"collector": "cpu-trace", "decision": "deferred", "reason": "先看网卡证据"},
                {"collector": "ascend-logs", "decision": "skipped", "reason": "同时间窗日志已有"},
            ]
        )
        _, payload = self.package_zip(
            "decisions", ["env-snapshot", "cpu-trace", "ascend-logs"], context
        )
        self.assertEqual(
            [item["collector"] for item in payload["excluded"]], ["cpu-trace", "ascend-logs"]
        )
        root = self.extract_package("decisions", Path(payload["zip"]))
        manifest = self.read_manifest(root)
        self.assertEqual([collector["name"] for collector in manifest["collectors"]], ["env-snapshot"])
        readme = (root / "README.md").read_text(encoding="utf-8")
        self.assertIn("延迟：先看网卡证据", readme)
        self.assertIn("跳过：同时间窗日志已有", readme)

    def test_duplicate_decisions_are_rejected(self):
        context = self.base_context(
            decisions=[
                {"collector": "cpu-trace", "decision": "deferred", "reason": "先看网卡证据"},
                {"collector": "cpu-trace", "decision": "recommended", "reason": "再考虑采集"},
            ]
        )
        out = self.tmp / "packages" / "duplicate-decisions"
        ctx = self.write_context("duplicate-decisions", context)
        proc = run_cli(
            ["bundle", "env-snapshot", "cpu-trace", "--out-dir", str(out), "--context", str(ctx), "--zip"]
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("出现多次", proc.stderr)
        self.assertFalse(out.exists())

    def test_high_cost_requires_justification_and_approval(self):
        out, payload = self.package_zip("cpu-pending", ["cpu-trace"], self.base_context())
        collector = payload["collectors"][0]
        self.assertEqual(collector["status"], "needs_confirmation")
        self.assertIsNone(collector["command"])
        self.assertIn("cpu-trace", payload["needs_confirmation"])
        root = self.extract_package("cpu-pending", Path(payload["zip"]))
        readme = (root / "README.md").read_text(encoding="utf-8")
        self.assertIn("当前不要执行", readme)
        self.assertNotIn("```bash", readme)
        self.assertIn("必要性说明", readme)

        context = self.base_context(
            params={"cpu-trace": {"cpu_list": "0-7,16"}},
            justifications={"cpu-trace": "只有 Host 调度证据能区分抢占与算子耗时"},
            approvals={"cpu-trace": "工程师已确认 14:00-14:10 窗口，root 已授权"},
        )
        out, payload = self.package_zip("cpu-ready", ["cpu-trace"], context)
        collector = payload["collectors"][0]
        self.assertEqual(collector["status"], "ready")
        self.assertIn("--cpu-list '0-7,16'", collector["command"])
        root = self.extract_package("cpu-ready", Path(payload["zip"]))
        readme = (root / "README.md").read_text(encoding="utf-8")
        self.assertIn("高成本", readme)
        self.assertIn("必要性", readme)

    def test_zip_requires_context(self):
        out = self.tmp / "packages" / "missing-context"
        proc = run_cli(["bundle", "env-snapshot", "--out-dir", str(out), "--zip"])
        self.assertEqual(proc.returncode, 2)
        self.assertIn("--context", proc.stderr)
        self.assertFalse(out.exists())

    def test_zip_name_rejects_paths(self):
        out = self.tmp / "packages" / "zip-name"
        ctx = self.write_context("zip-name", self.base_context())
        proc = run_cli(
            [
                "bundle",
                "env-snapshot",
                "--out-dir",
                str(out),
                "--context",
                str(ctx),
                "--zip",
                "--zip-name",
                "../evil.zip",
            ]
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse((out.parent / "evil.zip").exists())

    def test_bundle_does_not_execute_or_upload(self):
        source = (REPO / "scripts" / "collectors" / "cli.py").read_text(encoding="utf-8")
        for forbidden in ("subprocess", "urllib", "requests", "socket", "os.system"):
            self.assertNotIn(forbidden, source)
        out, payload = self.package_zip("no-exec", ["env-snapshot"], self.base_context())
        for pattern in ("snapshot*.json", "*.tar.gz", "network-window.json"):
            self.assertEqual(list(out.glob(pattern)), [])
        self.assertEqual(payload["collectors"][0]["status"], "ready")

    def test_zip_contains_no_local_paths_or_unrelated_files(self):
        out, payload = self.package_zip("clean", ["env-snapshot"], self.base_context())
        with zipfile.ZipFile(Path(payload["zip"])) as archive:
            names = set(archive.namelist())
        self.assertEqual(names, {"README.md", "collector.json", "msprechecker_dump.py"})
        root = self.extract_package("clean", Path(payload["zip"]))
        for name in sorted(names):
            if name.endswith((".md", ".json", ".sh", ".py")):
                text = (root / name).read_text(encoding="utf-8", errors="replace")
                self.assertNotIn(str(REPO), text)
                self.assertNotIn(str(out), text)
                self.assertNotIn("source_absolute", text)
        manifest = self.read_manifest(root)
        self.assertNotIn("source_absolute", json.dumps(manifest, ensure_ascii=False))
        self.assertTrue(manifest["provenance"]["commit"])

    def test_manual_collector_zip_uses_steps(self):
        out, payload = self.package_zip("manual", ["ibmc-dump"], self.base_context())
        root = self.extract_package("manual", Path(payload["zip"]))
        manifest = self.read_manifest(root)
        collector = manifest["collectors"][0]
        self.assertIsNone(collector["command"])
        self.assertTrue(collector["steps"])
        readme = (root / "README.md").read_text(encoding="utf-8")
        self.assertIn("一键收集", readme)
        self.assertIn("dump_info/", readme)
        self.assertNotIn("ibmc_analyzer", readme)


class DecisionDocTests(unittest.TestCase):
    def test_dispatch_requires_necessity_check(self):
        doc = (REPO / "skills" / "diagnose" / "references" / "collector-dispatch.md").read_text(
            encoding="utf-8"
        )
        for phrase in (
            "已有日志、Analyzer 结果或历史采集材料能否满足",
            "这项证据会改变候选根因判断",
            "有没有成本更低的替代",
            "预计耗时、权限要求和业务影响",
            "全量 Profiling",
            "轻量够用就不上全量",
            "必须提示工程师审核",
            "Agent 只生成可交付文件",
        ):
            self.assertIn(phrase, doc, phrase)

    def test_dispatch_documents_zip_context_and_decisions(self):
        doc = (REPO / "skills" / "diagnose" / "references" / "collector-dispatch.md").read_text(
            encoding="utf-8"
        )
        for phrase in (
            "--context",
            "--zip",
            "already_collected",
            "decisions",
            "needs_confirmation",
            "collector.json",
            "SHA-256",
            "decision: skipped",
            "decision: deferred",
        ):
            self.assertIn(phrase, doc, phrase)

    def test_gate_mentions_necessity(self):
        gates = (REPO / "skills" / "diagnose" / "references" / "collect-gates.yaml").read_text(
            encoding="utf-8"
        )
        for phrase in ("先判断要不要采", "高成本", "bundle --context"):
            self.assertIn(phrase, gates, phrase)

    def test_registry_cost_metadata(self):
        proc = run_cli(["list", "--json"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        items = {item["name"]: item for item in json.loads(proc.stdout)}
        self.assertEqual(items["cpu-trace"]["cost"], "high")
        self.assertTrue(items["cpu-trace"]["approval_required"])
        self.assertEqual(items["env-snapshot"]["cost"], "low")
        self.assertFalse(items["env-snapshot"]["approval_required"])


if __name__ == "__main__":
    unittest.main()
