#!/usr/bin/env python3

import importlib
import io
import os
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import yaml
from click.testing import CliRunner

from resources.scenarios.ln_framework.ln import LND
from warnet import control, deploy, graph, k8s, ln, process


class TestLatentBugFixes(unittest.TestCase):
    def test_deploy_fork_observer_config_interval_cleanup_and_namespace(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            (tmp / "network.yaml").write_text(
                yaml.safe_dump(
                    {
                        "nodes": [],
                        "fork_observer": {"enabled": True, "configQueryInterval": 42},
                    }
                )
            )
            fake_tank = SimpleNamespace(
                metadata=SimpleNamespace(name="tank-0000", namespace="custom-ns"),
                spec=SimpleNamespace(
                    containers=[
                        SimpleNamespace(
                            name="bitcoincore",
                            ports=[
                                SimpleNamespace(name="rpc", container_port=18443),
                                SimpleNamespace(name="p2p", container_port=18444),
                            ],
                        )
                    ]
                ),
            )
            captured = {}

            def fake_stream(cmd):
                parts = cmd.split() if isinstance(cmd, str) else list(cmd)
                f_idx = parts.index("-f")
                override_path = Path(parts[f_idx + 1])
                captured["path"] = override_path
                captured["content"] = yaml.safe_load(override_path.read_text())
                return True

            with (
                patch.object(deploy, "get_mission", return_value=[fake_tank]),
                patch.object(deploy, "stream_command", side_effect=fake_stream),
            ):
                cfg = deploy.NetworkConfig.load(tmp)
                deploy.deploy_fork_observer(cfg, debug=False, namespace="custom-ns")

            self.assertIn("configQueryInterval", captured["content"])
            self.assertIn("query_interval = 42", captured["content"]["configQueryInterval"])
            self.assertIn("tank-0000.custom-ns.svc", captured["content"]["config"])
            self.assertFalse(
                captured["path"].exists(), "Temporary override file should be deleted after deploy"
            )

    def test_get_default_namespace_reads_kubeconfig_context_and_invalidates_cache(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            kc = Path(tmpdir) / "config"
            kc.write_text(
                yaml.safe_dump(
                    {
                        "apiVersion": "v1",
                        "kind": "Config",
                        "clusters": [{"name": "c", "cluster": {"server": "https://127.0.0.1"}}],
                        "users": [{"name": "u", "user": {"token": "t"}}],
                        "contexts": [
                            {
                                "name": "ctx-a",
                                "context": {"cluster": "c", "user": "u", "namespace": "ns-a"},
                            }
                        ],
                        "current-context": "ctx-a",
                    }
                )
            )
            with patch.object(k8s, "KUBECONFIG", str(kc)):
                self.assertEqual(k8s.get_default_namespace(), "ns-a")
                # Rewrite kubeconfig with a different namespace and ensure cache invalidates
                kc.write_text(
                    yaml.safe_dump(
                        {
                            "apiVersion": "v1",
                            "kind": "Config",
                            "clusters": [{"name": "c", "cluster": {"server": "https://127.0.0.1"}}],
                            "users": [{"name": "u", "user": {"token": "t"}}],
                            "contexts": [
                                {
                                    "name": "ctx-b",
                                    "context": {
                                        "cluster": "c",
                                        "user": "u",
                                        "namespace": "ns-b-longer",
                                    },
                                }
                            ],
                            "current-context": "ctx-b",
                        }
                    )
                )
                self.assertEqual(k8s.get_default_namespace(), "ns-b-longer")

    def test_get_mission_passes_label_selector(self):
        fake_client = MagicMock()
        fake_client.list_namespaced_pod.return_value = SimpleNamespace(items=[])
        fake_ns = SimpleNamespace(metadata=SimpleNamespace(name="default"))
        with (
            patch.object(k8s, "get_static_client", return_value=fake_client),
            patch.object(k8s, "get_namespaces", return_value=[fake_ns]),
        ):
            k8s.get_mission("tank")
        fake_client.list_namespaced_pod.assert_called_once_with(
            "default", label_selector="mission=tank"
        )

    def test_run_command_argv_does_not_interpret_shell_metacharacters(self):
        out = process.run_command(["printf", "%s", "hello; echo injected"])
        self.assertEqual(out, "hello; echo injected")

    def test_write_kubeconfig_raises_k8s_error_when_dir_missing(self):
        missing = "/nonexistent_warnet_dir_xyz/config"
        with self.assertRaises(k8s.K8sError):
            k8s.write_kubeconfig({"apiVersion": "v1"}, missing)

    def test_snapshot_bitcoin_datadir_uses_root_for_mainnet(self):
        fake_client = MagicMock()
        fake_resp = MagicMock()
        fake_resp.is_open.return_value = False
        with (
            patch.object(k8s, "get_static_client", return_value=fake_client),
            patch.object(k8s, "get_default_namespace_or", return_value="default"),
            patch.object(k8s, "stream", return_value=fake_resp) as mock_stream,
        ):
            k8s.snapshot_bitcoin_datadir("tank-0000", "main", "/tmp")
        called_cmd = mock_stream.call_args.kwargs["command"]
        self.assertEqual(called_cmd, ["find", "/root/.bitcoin"])

    def test_download_preserves_binary_tar_bytes(self):
        binary_payload = bytes(range(256))
        tar_buf = io.BytesIO()
        with tarfile.open(fileobj=tar_buf, mode="w") as tar:
            info = tarfile.TarInfo(name="blob.bin")
            info.size = len(binary_payload)
            tar.addfile(info, io.BytesIO(binary_payload))
        tar_bytes = tar_buf.getvalue()

        class FakeBinaryResp:
            def __init__(self, data: bytes):
                self._data = data
                self._done = False

            def is_open(self):
                return not self._done

            def update(self, timeout=1):
                pass

            def peek_stdout(self):
                return not self._done

            def read_stdout(self):
                self._done = True
                return self._data

            def peek_stderr(self):
                return False

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir)
            with (
                patch.object(k8s, "get_static_client", return_value=MagicMock()),
                patch.object(k8s, "get_default_namespace_or", return_value="default"),
                patch.object(k8s, "stream", return_value=FakeBinaryResp(tar_bytes)) as mock_stream,
            ):
                k8s.download("pod-0", Path("/working/blob.bin"), dest)
            self.assertTrue(mock_stream.call_args.kwargs.get("binary"))
            self.assertEqual((dest / "blob.bin").read_bytes(), binary_payload)

    def test_logs_command_defaults_namespace_to_none(self):
        ns_param = next(p for p in control.logs.params if p.name == "namespace")
        self.assertIsNone(ns_param.default)

    def test_create_cancelled_does_not_claim_success(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            os.mkdir(Path(tmpdir) / "networks")
            prev = os.getcwd()
            os.chdir(tmpdir)
            try:
                with patch.object(graph, "inquirer_create_network", return_value=False):
                    result = runner.invoke(graph.create)
            finally:
                os.chdir(prev)
        self.assertNotIn("New network created successfully", result.output)
        self.assertNotIn("warnet deploy False", result.output)

    def test_lnd_post_handles_multibyte_utf8_and_streaming(self):
        node = LND("tank-0000-ln", "default", "10.0.0.1", "deadbeef")
        payload = '{"alias": "⚡bitcoin-café"}\n{"second": true}\n'.encode()

        class FakeResponse:
            def __init__(self, data: bytes):
                self._buf = io.BytesIO(data)

            def read(self, n=-1):
                return self._buf.read(n)

            def read1(self, n=-1):
                return self._buf.read(n)

            def readline(self):
                return self._buf.readline()

        class FakeConn:
            def __init__(self, data: bytes):
                self._data = data

            def request(self, **kwargs):
                pass

            def getresponse(self):
                return FakeResponse(self._data)

            def close(self):
                pass

        with patch.object(node, "new_connection", side_effect=lambda: FakeConn(payload)):
            full = node.post("/v1/test", {}, wait_for_completion=True)
            first = node.post("/v1/test", {}, wait_for_completion=False)

        self.assertEqual(full, payload.decode("utf-8"))
        self.assertEqual(first, '{"alias": "⚡bitcoin-café"}\n')

    def test_helm_upgrade_install_cleans_up_override_on_failure(self):
        seen_paths = []

        def failing_stream(cmd):
            idx = cmd.index("-f")
            p = Path(cmd[idx + 1])
            seen_paths.append(p)
            self.assertTrue(p.exists())
            raise RuntimeError("helm failed")

        with (
            patch.object(deploy, "stream_command", side_effect=failing_stream),
            self.assertRaises(RuntimeError),
        ):
            deploy.helm_upgrade_install("tank-0000", "/chart", override={"chain": "regtest"})

        self.assertEqual(len(seen_paths), 1)
        self.assertFalse(seen_paths[0].exists())

    def test_deploy_orchestrates_phases_and_parses_yaml_once(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            (tmp / "network.yaml").write_text(
                yaml.safe_dump({"nodes": [{"name": "tank-0000"}], "caddy": {"enabled": False}})
            )
            (tmp / "node-defaults.yaml").write_text(yaml.safe_dump({"chain": "regtest"}))

            order = []

            def rec(label):
                def _fn(*args, **kwargs):
                    order.append(label)

                return _fn

            with (
                patch.object(deploy, "NetworkConfig", wraps=deploy.NetworkConfig) as spy_cfg,
                patch.object(
                    deploy,
                    "run_plugins",
                    side_effect=lambda c, hook, *a, **kw: order.append(hook.value),
                ),
                patch.object(deploy, "deploy_logging_crd", side_effect=rec("crd")),
                patch.object(deploy, "deploy_logging_stack", side_effect=rec("logging")),
                patch.object(deploy, "deploy_network", side_effect=rec("network")),
                patch.object(deploy, "deploy_ingress", side_effect=rec("ingress")),
                patch.object(deploy, "deploy_caddy", side_effect=rec("caddy")),
                patch.object(deploy, "deploy_fork_observer", side_effect=rec("fork_observer")),
            ):
                deploy._deploy(tmp, debug=False, namespace="default", to_all_users=False, jobs=2)

            self.assertEqual(spy_cfg.load.call_count, 1)
            self.assertEqual(order[0], "preDeploy")
            self.assertEqual(order[1], "crd")
            self.assertLess(order.index("network"), order.index("postNetwork"))
            self.assertLess(order.index("postNetwork"), order.index("fork_observer"))
            self.assertEqual(order[-1], "postDeploy")

    def test_warnet_create_interactive_prompts_without_inquirer(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "networks").mkdir()
            prev = os.getcwd()
            os.chdir(tmpdir)
            try:
                # Name, 4 nodes, default version, default connections, 0 done,
                # fork-observer yes, interval 25, logging false
                result = runner.invoke(
                    graph.create,
                    input="demo\n4\n\n\n0\ny\n25\nn\n",
                )
            finally:
                os.chdir(prev)
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertIn("New network created successfully!", result.output)
            net = yaml.safe_load((root / "networks" / "demo" / "network.yaml").read_text())
            self.assertEqual(len(net["nodes"]), 4)
            self.assertEqual(net["fork_observer"]["configQueryInterval"], 25)
            self.assertTrue(net["caddy"]["enabled"])

    def test_detect_ln_impl_from_labels_and_containers(self):
        for impl in ("lnd", "cln", "eclair", "ldk"):
            pod = SimpleNamespace(
                metadata=SimpleNamespace(labels={"app.kubernetes.io/name": f"tank-0000-{impl}"}),
                spec=SimpleNamespace(containers=[]),
            )
            self.assertEqual(ln.detect_ln_impl(pod), impl)
        fallback_pod = SimpleNamespace(
            metadata=SimpleNamespace(labels={}),
            spec=SimpleNamespace(containers=[SimpleNamespace(name="eclair")]),
        )
        self.assertEqual(ln.detect_ln_impl(fallback_pod), "eclair")

    def test_commander_import_has_no_cluster_side_effects(self):
        scenarios_dir = str(Path(__file__).resolve().parent.parent / "resources" / "scenarios")
        if scenarios_dir not in sys.path:
            sys.path.insert(0, scenarios_dir)
        sys.modules.pop("commander", None)
        with patch("kubernetes.config.load_incluster_config") as mock_incluster:
            commander = importlib.import_module("commander")
            mock_incluster.assert_not_called()
            self.assertEqual(commander.WARNET, {"tanks": [], "lightning": [], "channels": []})

    def test_discover_cluster_skips_terminating_commander_pod_without_ip(self):
        scenarios_dir = str(Path(__file__).resolve().parent.parent / "resources" / "scenarios")
        if scenarios_dir not in sys.path:
            sys.path.insert(0, scenarios_dir)
        commander = importlib.import_module("commander")

        terminating_commander = SimpleNamespace(
            metadata=SimpleNamespace(
                name="commander-old", namespace="test-ns", labels={"mission": "commander"}
            ),
            status=SimpleNamespace(pod_ip=None),
        )
        fake_client = MagicMock()
        fake_client.list_pod_for_all_namespaces.return_value = SimpleNamespace(
            items=[terminating_commander]
        )
        fake_client.list_config_map_for_all_namespaces.return_value = SimpleNamespace(items=[])
        fake_client.read_namespaced_pod.side_effect = RuntimeError("404 pod deleted")

        with (
            patch("kubernetes.config.load_incluster_config"),
            patch("kubernetes.client.CoreV1Api", return_value=fake_client),
            patch("builtins.open", return_value=io.StringIO("test-ns\n")),
            patch.object(commander, "sleep") as mock_sleep,
        ):
            result = commander.discover_cluster()

        mock_sleep.assert_not_called()
        fake_client.read_namespaced_pod.assert_not_called()
        self.assertEqual(result, {"tanks": [], "lightning": [], "channels": []})


if __name__ == "__main__":
    unittest.main()
