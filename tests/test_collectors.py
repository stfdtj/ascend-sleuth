#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""客户现场采集器的清单、交付说明与打包测试。

打包只复制文件，不执行采集、不访问网络；测试也不运行任何采集脚本。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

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
        self.assertEqual(manifest["consumer"], "ascend-dump-analyzer")

    def test_network_bundle_keeps_import_layout(self):
        out = self.tmp / "bundles" / "network with spaces"
        proc = run_cli(["bundle", "network-evidence", "--out-dir", str(out), "--json"])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        bundle = json.loads(proc.stdout)
        expected = {"scripts/collect_network_evidence.py", "hostbind/__init__.py", "hostbind/network.py", "README.md"}
        self.assertEqual({item["path"] for item in bundle["delivery_files"]}, expected)
        for item in bundle["delivery_files"]:
            path = Path(item["absolute_path"])
            self.assertEqual(path, out / item["path"])
            self.assertTrue(path.is_file())
        self.assertEqual(Path(bundle["internal_manifest"]), out / "collector.json")
        customer = (out / "README.md").read_text(encoding="utf-8")
        self.assertIn("sudo python3 scripts/collect_network_evidence.py --interval 10 --output network-window.json", customer)
        self.assertIn("hostbind/network.py", customer)
        self.assertNotIn(str(out), customer)
        self.assertNotIn("collector.json", customer)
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
        out = self.bundle("cpu-trace")
        manifest = json.loads((out / "collector.json").read_text(encoding="utf-8"))
        command = manifest["command"]
        for option in (
            "--minimal", "--no-hostbound", "--no-ascend-dump", "--duration 5",
            "--buffer-size 1024", "--cpu-list '<业务CPU列表>'",
        ):
            self.assertIn(option, command)
        self.assertNotIn(" -p ", command)
        self.assertIn("每 CPU 请求 1 MiB", manifest["impact"])
        customer = (out / "README.md").read_text(encoding="utf-8")
        for expected in ("root", "获批的采集窗口", "逻辑 CPU 编号", "当前目录", ".tar.gz"):
            self.assertIn(expected, customer)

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


if __name__ == "__main__":
    unittest.main()
