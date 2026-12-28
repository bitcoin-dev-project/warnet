"""Check the metric labels registered by the exporter without a cluster or RPC server."""

import os
import runpy
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import yaml

RESOURCES = Path(__file__).resolve().parents[1] / "resources"
DEFAULTS = ["blocks", "inbounds", "outbounds", "mempool_size"]
EXTRA = 'memory=getmemoryinfo()["locked"]["used"]'


class ExporterMetricsTest(unittest.TestCase):
    def labels(self, **values):
        manifest = subprocess.check_output(
            [
                "helm",
                "template",
                "tank",
                str(RESOURCES / "charts/bitcoincore"),
                "--show-only",
                "templates/pod.yaml",
                "-f",
                "-",
            ],
            input=yaml.safe_dump({"metricsExport": True, **values}),
            text=True,
        )
        containers = yaml.safe_load(manifest)["spec"]["containers"]
        exporter = next(c for c in containers if c["name"] == "prometheus")
        env = {item["name"]: str(item["value"]) for item in exporter["env"]}
        client = MagicMock()
        client.start_http_server.return_value = (MagicMock(), MagicMock())
        directory = RESOURCES / "images/exporter"
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(sys, "path", [str(directory), *sys.path]),
            patch.dict(sys.modules, {"prometheus_client": client}),
        ):
            runpy.run_path(str(directory / "bitcoin-exporter.py"))
        return [call.args[0] for call in client.Gauge.call_args_list]

    def test_defaults(self):
        self.assertEqual(self.labels(), DEFAULTS)

    def test_append_to_defaults(self):
        self.assertEqual(self.labels(additionalMetrics=EXTRA), [*DEFAULTS, "memory"])

    def test_override(self):
        self.assertEqual(self.labels(metrics=EXTRA), ["memory"])

    def test_append_to_override(self):
        self.assertEqual(
            self.labels(metrics="height=getblockcount()", additionalMetrics=EXTRA),
            ["height", "memory"],
        )


if __name__ == "__main__":
    unittest.main()
