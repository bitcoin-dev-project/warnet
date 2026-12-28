from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from click.testing import CliRunner

from warnet.main import cli


class TokenDurationTest(TestCase):
    def test_duration_help(self):
        result = CliRunner().invoke(cli, ["admin", "create-kubeconfigs", "--help"])
        self.assertEqual(result.exit_code, 0, result.output)
        help_text = " ".join(result.output.split())
        self.assertIn("Requested token lifetime in seconds", help_text)
        self.assertIn("48 hours", help_text)

    def test_default_duration(self):
        self.check_duration([], 172800)

    def test_custom_duration(self):
        self.check_duration(["--token-duration", "7200"], 7200)

    def check_duration(self, options, seconds):
        runner = CliRunner()
        namespace = SimpleNamespace(metadata=SimpleNamespace(name="wargames-test"))
        account = SimpleNamespace(metadata=SimpleNamespace(name="alice", namespace="wargames-test"))
        with (
            runner.isolated_filesystem(),
            patch("warnet.admin.open_kubeconfig", return_value={}),
            patch("warnet.admin.get_cluster_of_current_context", return_value={"name": "test"}),
            patch("warnet.admin.get_namespaces_by_type", return_value=[namespace]),
            patch(
                "warnet.admin.get_warnet_user_service_accounts_in_namespace", return_value=[account]
            ),
            patch(
                "warnet.admin.get_token_for_service_acount", return_value="mock-token"
            ) as request_token,
        ):
            result = runner.invoke(cli, ["admin", "create-kubeconfigs", *options])
            self.assertEqual(result.exit_code, 0, result.output)
            request_token.assert_called_once_with(account, seconds)
            self.assertTrue(Path("kubeconfigs/alice-wargames-test-kubeconfig").is_file())
            self.assertNotIn("mock-token", result.output)
            self.assertNotIn("tokens will expire after", result.output)
            self.assertIn(f"Requested token lifetime: {seconds} seconds", result.output)
            self.assertIn("Kubernetes may issue tokens with a different lifetime", result.output)
