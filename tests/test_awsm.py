import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import awsm

CONFIG = """[profile dev]
sso_session = company
sso_account_id = 123456789012
sso_role_name = Developer+Tools
region = eu-west-1

[profile prod]
sso_session = company
sso_account_id = 210987654321
sso_role_name = ReadOnly

[sso-session company]
sso_start_url = https://example.awsapps.com/start
sso_region = eu-west-1

[profile legacy]
sso_start_url = https://example.awsapps.com/start/#/
sso_account_id = 123456789012
sso_role_name = ReadOnly

[profile keys]
region = us-east-1
"""
DATA = {
    "Version": 1,
    "AccessKeyId": "EXAMPLE_ACCESS_KEY",
    "SecretAccessKey": "example-secret-'$(touch should-not-exist)'",
    "SessionToken": "example-session-token; echo unsafe",
    "Expiration": "2099-01-01T00:00:00Z",
}


class AwsmTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        config = self.root / "config"
        config.write_text(CONFIG)
        self.env = patch.dict(
            os.environ,
            {
                "AWS_CONFIG_FILE": str(config),
                "AWS_SHARED_CREDENTIALS_FILE": str(self.root / "credentials"),
                "HOME": str(self.root),
            },
            clear=True,
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_modern_and_legacy_profiles(self):
        for name in ("dev", "legacy"):
            profile, sso = awsm.profile_settings(name)
            self.assertEqual(profile["sso_account_id"], "123456789012")
            self.assertIn("awsapps.com", sso["sso_start_url"])

    def test_unknown_profile_rejected_and_other_profiles_accepted(self):
        with self.assertRaises(awsm.AwsmError):
            awsm.profile_settings("missing")
        self.assertEqual(awsm.profile_settings("keys")[0]["region"], "us-east-1")

    def test_missing_sso_session_rejected(self):
        config = awsm.read_config()
        config.remove_section("sso-session company")
        with self.assertRaisesRegex(awsm.AwsmError, "Missing"):
            awsm.profile_settings("dev", config)

    def test_console_url_encodes_role_and_destination(self):
        url = awsm.console_url(
            "dev", "https://console.aws.amazon.com/s3/home?region=eu-west-1"
        )
        self.assertIn("/start/#/console?", url)
        self.assertIn("role_name=Developer%2BTools", url)
        self.assertIn("destination=https%3A%2F%2F", url)

    def test_legacy_console_fragment_removed(self):
        url = awsm.console_url("legacy")
        self.assertEqual(url.count("#"), 1)
        self.assertIn("/start/#/console?", url)

    def test_issuer_requires_portal_override(self):
        with self.assertRaisesRegex(awsm.AwsmError, "issuer"):
            awsm.console_url(
                "dev", portal_url="https://oidc.eu-west-1.amazonaws.com/id/example"
            )
        url = awsm.console_url(
            "dev", portal_url="https://ssoins-example.portal.eu-west-1.app.aws"
        )
        self.assertIn("app.aws/#/console", url)

    def test_identity_center_issuer_uses_regional_portal_without_config_changes(self):
        path = Path(os.environ["AWS_CONFIG_FILE"])
        for trailing in ("", "/", "/#/"):
            config = CONFIG.replace(
                "https://example.awsapps.com/start",
                "https://identitycenter.amazonaws.com/ssoins-1234567890abcdef"
                + trailing,
            )
            path.write_text(config)
            url = awsm.console_url("dev")
            self.assertTrue(
                url.startswith(
                    "https://ssoins-1234567890abcdef.portal.eu-west-1.app.aws/#/console?"
                )
            )
            self.assertIn("role_name=Developer%2BTools", url)
            self.assertEqual(path.read_text(), config)
            self.assertTrue(
                awsm.console_url(
                    "dev", portal_url="https://custom.awsapps.com/start"
                ).startswith("https://custom.awsapps.com/start/#/console?")
            )

    def test_incomplete_identity_center_issuer_has_override_hint(self):
        for instance, region in (
            ("ssoins-invalid", "eu-west-1"),
            ("ssoins-1234567890abcdef", ""),
            ("ssoins-1234567890abcdef", "eu-west-1.evil.example"),
            ("ssoins-1234567890abcdef", "cn-north-1"),
        ):
            with self.subTest(instance=instance, region=region):
                config = CONFIG.replace(
                    "https://example.awsapps.com/start",
                    "https://identitycenter.amazonaws.com/" + instance,
                )
                config = config.replace(
                    "sso_region = eu-west-1", "sso_region = " + region
                )
                Path(os.environ["AWS_CONFIG_FILE"]).write_text(config)
                with self.assertRaisesRegex(awsm.AwsmError, "--portal-url"):
                    awsm.console_url("dev")

    def test_invalid_portals_and_destinations_rejected(self):
        for portal in (
            "http://example.com",
            "https://user:password@example.com",
            "javascript:alert(1)",
        ):
            with self.assertRaises(awsm.AwsmError):
                awsm.console_url("dev", portal_url=portal)
        with self.assertRaises(awsm.AwsmError):
            awsm.console_url("dev", destination="file:///tmp/example")

    def test_missing_token_rejected(self):
        with patch.object(
            awsm,
            "aws",
            return_value='{"AccessKeyId":"ASIAEXAMPLE","SecretAccessKey":"y"}',
        ):
            with self.assertRaisesRegex(awsm.AwsmError, "SessionToken"):
                awsm.credentials("dev")

    def test_invalid_credential_values_rejected(self):
        for key, value in (
            ("AccessKeyId", ""),
            ("SecretAccessKey", 7),
            ("SessionToken", "a\x00b"),
            ("Expiration", 123),
        ):
            data = dict(DATA, **{key: value})
            with (
                self.subTest(key=key),
                patch.object(awsm, "aws", return_value=json.dumps(data)),
            ):
                with self.assertRaises(awsm.AwsmError):
                    awsm.credentials("dev")

    def test_config_parse_failure_is_actionable(self):
        Path(os.environ["AWS_CONFIG_FILE"]).write_text("[invalid config")
        with self.assertRaisesRegex(awsm.AwsmError, "Cannot read AWS config"):
            awsm.read_config()

    def test_missing_aws_binary_is_actionable(self):
        with patch("subprocess.run", side_effect=FileNotFoundError):
            with self.assertRaisesRegex(awsm.AwsmError, "AWS CLI is missing"):
                awsm.aws(["sso", "login", "--profile", "dev"])

    def test_print_json_is_parseable_and_does_not_leak_extra_fields(self):
        output = io.StringIO()
        with (
            patch.object(
                awsm, "credentials", return_value=dict(DATA, Unexpected="not exported")
            ),
            redirect_stdout(output),
        ):
            self.assertEqual(awsm.main(["print", "dev", "--format", "json"]), 0)
        self.assertEqual(json.loads(output.getvalue()), DATA)

    def test_console_url_mode_does_not_open_browser(self):
        output = io.StringIO()
        with patch("webbrowser.open") as browser, redirect_stdout(output):
            self.assertEqual(awsm.main(["console", "dev", "--url"]), 0)
        browser.assert_not_called()
        self.assertIn("account_id=123456789012", output.getvalue())

    def test_login_and_global_logout_commands(self):
        with patch.object(awsm, "aws") as run, redirect_stdout(io.StringIO()):
            self.assertEqual(awsm.main(["login", "dev"]), 0)
            run.assert_called_once_with(
                ["sso", "login", "--profile", "dev"], stdout=None
            )
            run.reset_mock()
            self.assertEqual(awsm.main(["logout"]), 0)
            run.assert_called_once_with(["sso", "logout"])

    def test_invalid_json_rejected(self):
        with patch.object(awsm, "aws", return_value="not JSON"):
            with self.assertRaisesRegex(awsm.AwsmError, "invalid session credentials"):
                awsm.credentials("dev")

    def test_credential_lookup_clears_inherited_keys(self):
        os.environ.update(
            {
                "AWS_ACCESS_KEY_ID": "old",
                "AWS_SESSION_TOKEN": "old",
                "AWS_PROFILE": "prod",
            }
        )
        with patch(
            "subprocess.run", return_value=subprocess.CompletedProcess([], 0, "{}", "")
        ) as run:
            awsm.aws(["configure", "export-credentials"], capture=True)
        actual = run.call_args.kwargs["env"]
        self.assertNotIn("AWS_ACCESS_KEY_ID", actual)
        self.assertNotIn("AWS_SESSION_TOKEN", actual)
        self.assertNotIn("AWS_PROFILE", actual)
        self.assertEqual(os.environ["AWS_ACCESS_KEY_ID"], "old")

    def test_failed_export_has_no_shell_code_on_stdout(self):
        out, err = io.StringIO(), io.StringIO()
        with (
            patch.object(awsm, "credentials", side_effect=awsm.AwsmError("expired")),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            self.assertEqual(awsm.main(["print", "dev"]), 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("expired", err.getvalue())

    def test_status_current_environment_is_not_replaced(self):
        identity = json.dumps({"Account": "123", "Arn": "example"})
        os.environ["AWS_ACCESS_KEY_ID"] = "old"
        with (
            patch.object(awsm, "aws", return_value=identity) as run,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(awsm.main(["status"]), 0)
            self.assertFalse(run.call_args.kwargs["clean"])
            self.assertEqual(awsm.main(["status", "dev"]), 0)
            self.assertTrue(run.call_args.kwargs["clean"])

    def test_profiles_includes_all_auth_types(self):
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(awsm.main(["profiles"]), 0)
        self.assertIn("dev\t", output.getvalue())
        self.assertIn("keys\tprovider-chain", output.getvalue())

    def test_browser_open_failure_is_actionable(self):
        error = io.StringIO()
        with patch("webbrowser.open", return_value=False), redirect_stderr(error):
            self.assertEqual(awsm.main(["console", "dev"]), 1)
        self.assertIn("Open this URL manually", error.getvalue())

    def test_profile_first_login_resolves_credentials_after_sign_in(self):
        with (
            patch.object(awsm, "credentials", return_value=DATA) as resolve,
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(awsm.main(["dev", "login"]), 0)
        resolve.assert_called_once_with("dev", login=True)

    def test_profile_first_print_is_clean_and_does_not_sign_in(self):
        output = io.StringIO()
        with (
            patch.object(awsm, "credentials", return_value=DATA) as resolve,
            redirect_stdout(output),
        ):
            self.assertEqual(awsm.main(["dev", "print", "--format", "json"]), 0)
        resolve.assert_called_once_with("dev", login=False)
        self.assertEqual(
            json.loads(output.getvalue())["AccessKeyId"], DATA["AccessKeyId"]
        )

    def test_profile_first_browser_and_alias(self):
        for argv in (["dev", "browser"], ["dev", "console"], ["browser", "dev"]):
            with (
                self.subTest(argv=argv),
                patch("webbrowser.open", return_value=True) as opened,
                patch.object(awsm, "credentials") as resolve,
                redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(awsm.main(argv), 0)
                self.assertIn("account_id=123456789012", opened.call_args.args[0])
                resolve.assert_not_called()

    def test_profile_first_unknown_action_fails_without_loading_credentials(self):
        with (
            patch.object(awsm, "credentials") as resolve,
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as exc,
        ):
            awsm.main(["dev", "browzer"])
        self.assertEqual(exc.exception.code, 2)
        resolve.assert_not_called()

    def test_profile_first_delete_requires_tty_and_keeps_files(self):
        path = Path(os.environ["AWS_CONFIG_FILE"])
        before = path.read_bytes()
        with (
            redirect_stderr(io.StringIO()),
            patch.object(awsm, "interactive", return_value=False),
        ):
            self.assertEqual(awsm.main(["dev", "delete"]), 1)
        self.assertEqual(path.read_bytes(), before)

    def test_profile_first_delete_opens_scope_selector(self):
        with (
            patch.dict(os.environ, {"TERM": "xterm"}),
            patch.object(awsm, "interactive", return_value=True),
            patch.object(awsm, "delete_menu") as delete,
        ):
            self.assertEqual(awsm.main(["dev", "delete"]), 0)
        delete.assert_called_once_with("dev", pause=False)

    def make_fake_aws(self):
        fake = self.root / "aws"
        fake.write_text(
            f"#!{sys.executable}\n"
            + """import json, os, sys
if sys.argv[1:3] == ['sso', 'login']:
    print('Login progress, not shell code')
    sys.exit(0)
if '--profile' in sys.argv and sys.argv[sys.argv.index('--profile') + 1] == 'prod':
    print('SSO session expired', file=sys.stderr)
    sys.exit(1)
print(os.environ['AWSM_TEST_DATA'])
"""
        )
        fake.chmod(0o755)
        return fake

    def run_shell(self, shell, body):
        shell_path = shutil.which(shell, path=os.defpath)
        if not shell_path:
            self.skipTest(f"{shell} not installed")
        self.make_fake_aws()
        command = shlex.join([sys.executable, str(Path(awsm.__file__).resolve())])
        script = f'eval "$({command} init {shell})"\n' + body
        env = os.environ.copy()
        env.update(
            {
                "PATH": str(self.root) + os.pathsep + os.defpath,
                "AWSM_TEST_DATA": json.dumps(DATA),
                "AWS_ACCESS_KEY_ID": "OLD_ACCESS",
                "AWS_SECRET_ACCESS_KEY": "OLD_SECRET",
                "AWS_SESSION_TOKEN": "OLD_TOKEN",
                "AWS_DEFAULT_PROFILE": "old-profile",
                "AWS_REGION": "old-region",
            }
        )
        return subprocess.run(
            [shell_path, "-c", script],
            env=env,
            cwd=self.root,
            text=True,
            capture_output=True,
        )

    def test_shell_activation_quoting_print_and_deactivation(self):
        for shell in ("bash", "zsh"):
            with self.subTest(shell=shell):
                result = self.run_shell(
                    shell,
                    """awsm dev || exit 10
test "$AWS_ACCESS_KEY_ID" = EXAMPLE_ACCESS_KEY || exit 11
test "$AWS_PROFILE" = dev || exit 12
test "$AWS_REGION" = eu-west-1 || exit 13
test -z "${AWS_DEFAULT_PROFILE-}" || exit 14
test ! -e should-not-exist || exit 15
awsm print dev >/dev/null || exit 16
test "$AWS_ACCESS_KEY_ID" = EXAMPLE_ACCESS_KEY || exit 17
awsm off || exit 18
test -z "${AWS_ACCESS_KEY_ID-}${AWS_PROFILE-}${AWSM_PROFILE-}${AWS_REGION-}" || exit 19
""",
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_profile_first_shell_login_activates_and_print_preserves_environment(self):
        for shell in ("bash", "zsh"):
            with self.subTest(shell=shell):
                result = self.run_shell(
                    shell,
                    """awsm dev print --format json >/dev/null || exit 10
test "$AWS_ACCESS_KEY_ID" = OLD_ACCESS || exit 11
awsm dev login || exit 12
test "$AWS_PROFILE" = dev || exit 13
test "$AWS_ACCESS_KEY_ID" = EXAMPLE_ACCESS_KEY || exit 14
test ! -e should-not-exist || exit 15
awsm prod login >/dev/null 2>&1 && exit 16
test "$AWS_PROFILE" = dev || exit 17
awsm dev use || exit 18
awsm dev browzer >/dev/null 2>&1 && exit 19
test "$AWS_PROFILE" = dev || exit 20
""",
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_failed_activation_preserves_previous_shell(self):
        for shell in ("bash", "zsh"):
            with self.subTest(shell=shell):
                result = self.run_shell(
                    shell,
                    """awsm prod >/dev/null 2>/dev/null && exit 10
test "$AWS_ACCESS_KEY_ID" = OLD_ACCESS || exit 11
test "$AWS_SESSION_TOKEN" = OLD_TOKEN || exit 12
""",
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_profile_without_region_clears_previous_region(self):
        config = Path(os.environ["AWS_CONFIG_FILE"])
        config.write_text(CONFIG.replace("region = eu-west-1\n", "", 1))
        result = self.run_shell(
            "bash",
            """awsm dev || exit 10
test -z "${AWS_REGION-}${AWS_DEFAULT_REGION-}" || exit 11
""",
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_explicit_activation_alias_and_deactivation_alias(self):
        result = self.run_shell(
            "zsh",
            """awsm activate dev || exit 10
test "$AWSM_PROFILE" = dev || exit 11
awsm deactivate || exit 12
test -z "${AWSM_PROFILE-}${AWS_SESSION_TOKEN-}" || exit 13
""",
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_shell_activation_rejects_json_output_option(self):
        result = self.run_shell(
            "bash",
            """awsm dev --format json >/dev/null 2>/dev/null && exit 10
test "$AWS_ACCESS_KEY_ID" = OLD_ACCESS || exit 11
""",
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_color_options_and_profile_aliases_work_through_shell_hook(self):
        for shell in ("bash", "zsh"):
            with self.subTest(shell=shell):
                result = self.run_shell(
                    shell,
                    """awsm --color always dev || exit 10
test "$AWSM_PROFILE" = dev || exit 11
awsm --no-color profile >/dev/null || exit 12
test "$AWSM_PROFILE" = dev || exit 13
awsm --color=never dev || exit 14
test "$AWSM_PROFILE" = dev || exit 15
awsm off || exit 16
""",
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Active", result.stderr)
                self.assertIn("Terminal credentials cleared", result.stderr)

    def test_login_progress_never_enters_exports(self):
        result = self.run_shell(
            "bash",
            """awsm dev --login || exit 10
test "$AWS_ACCESS_KEY_ID" = EXAMPLE_ACCESS_KEY || exit 11
""",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Login progress", result.stdout)
        self.assertIn("Login progress", result.stderr)

    def test_exported_secret_survives_shell_quoting(self):
        # Round trip hostile-looking values through a real shell without executing them.
        output = awsm.shell_exports("dev", DATA)
        code = 'import json,os; print(json.dumps([os.environ["AWS_SECRET_ACCESS_KEY"],os.environ["AWS_SESSION_TOKEN"]]))'
        command = shlex.join([sys.executable, "-c", code])
        result = subprocess.run(
            ["/bin/bash", "-c", output + "\n" + command],
            text=True,
            capture_output=True,
            cwd=self.root,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout), [DATA["SecretAccessKey"], DATA["SessionToken"]]
        )
        self.assertFalse((self.root / "should-not-exist").exists())


if __name__ == "__main__":
    unittest.main()
