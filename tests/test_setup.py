"""Profile persistence and provider integration using isolated, synthetic AWS files."""

import io
import json
import os
import shlex
import stat
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import awsm


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = self.root / ".aws" / "config"
        self.stored = self.root / ".aws" / "credentials"
        self.env = patch.dict(
            os.environ,
            {
                "HOME": str(self.root),
                "AWS_CONFIG_FILE": str(self.config),
                "AWS_SHARED_CREDENTIALS_FILE": str(self.stored),
                "AWS_ACCESS_KEY_ID": "AKIAEXAMPLE",
                "AWS_SECRET_ACCESS_KEY": "synthetic-secret-key",
                "AWS_SESSION_TOKEN": "synthetic-session-token",
            },
            clear=True,
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = awsm.main(list(args))
        return result, out.getvalue(), err.getvalue()

    def setup(self, name, template, *options):
        return self.run_cli(
            "setup",
            name,
            "--template",
            template,
            "--region",
            "eu-west-1",
            "--non-interactive",
            *options,
        )

    def base_profile(self):
        result, _, error = self.setup("base", "access-key", "--from-env")
        self.assertEqual(result, 0, error)

    def test_key_template_writes_standard_files_and_never_prints_keys(self):
        result, out, error = self.setup("base", "access-key", "--from-env")
        self.assertEqual(result, 0, error)
        self.assertIn("[profile base]", self.config.read_text())
        self.assertIn("[base]", self.stored.read_text())
        self.assertNotIn("aws_secret_access_key", self.config.read_text())
        self.assertNotIn("aws_session_token", self.stored.read_text())
        self.assertNotIn("synthetic-secret", out + error)
        self.assertNotIn("AKIAEXAMPLE", out + error)
        self.assertEqual(
            awsm.profile_type(awsm.profile_settings("base")[0]), "access-key"
        )

    def test_session_template_saves_all_three_credential_fields(self):
        result, _, error = self.setup("quick", "session", "--from-env")
        self.assertEqual(result, 0, error)
        profile, _ = awsm.profile_settings("quick")
        self.assertEqual(profile["aws_session_token"], "synthetic-session-token")
        self.assertEqual(awsm.profile_type(profile), "session")

    def test_default_template_uses_correct_section_names(self):
        result, _, error = self.setup("default", "session", "--from-env")
        self.assertEqual(result, 0, error)
        self.assertIn("[default]", self.config.read_text())
        self.assertIn("[default]", self.stored.read_text())
        self.assertNotIn("[profile default]", self.config.read_text())

    def test_existing_profile_needs_replace_before_secret_prompts(self):
        self.base_profile()
        original = self.stored.read_text()
        with patch("getpass.getpass", side_effect=AssertionError("should not prompt")):
            result, _, error = self.setup("base", "session")
        self.assertEqual(result, 1)
        self.assertIn("--replace", error)
        self.assertEqual(self.stored.read_text(), original)

    def test_provider_switch_removes_stale_keys_from_both_files(self):
        self.base_profile()
        with self.config.open("a") as file:
            file.write("aws_session_token = old-config-token\n")
        result, _, error = self.setup(
            "base",
            "process",
            "--credential-process",
            "trusted-helper credentials",
            "--replace",
        )
        self.assertEqual(result, 0, error)
        self.assertNotIn("old-config-token", self.config.read_text())
        self.assertNotIn("synthetic-secret", self.stored.read_text())
        self.assertEqual(
            awsm.profile_settings("base")[0]["credential_process"],
            "trusted-helper credentials",
        )

    def test_other_profiles_and_comments_remain_intact(self):
        self.base_profile()
        comment = "# preserve this comment\n[profile untouched]\nregion = us-west-2\n"
        with self.config.open("a") as file:
            file.write("\n" + comment)
        result, _, error = self.setup("quick", "session", "--from-env")
        self.assertEqual(result, 0, error)
        self.assertIn(comment, self.config.read_text())
        self.assertEqual(
            awsm.profile_type(awsm.profile_settings("base")[0]), "access-key"
        )

    def test_files_and_backups_are_private(self):
        self.base_profile()
        self.setup("quick", "session", "--from-env")
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.stored.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.config.parent.stat().st_mode), 0o700)
        backups = list(self.config.parent.glob("*.awsm-backup-*"))
        self.assertTrue(backups)
        for backup in backups:
            self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o600)

    def test_partial_write_failure_restores_original_files(self):
        self.base_profile()
        before = (self.config.read_text(), self.stored.read_text())
        replace = os.replace

        def fail_credentials(source, destination):
            if Path(destination) == self.stored:
                raise OSError("simulated credential-file replacement failure")
            return replace(source, destination)

        with patch("os.replace", side_effect=fail_credentials):
            result, _, _ = self.setup("quick", "session", "--from-env")
        self.assertEqual(result, 1)
        self.assertEqual((self.config.read_text(), self.stored.read_text()), before)

    def test_symlink_and_identical_file_paths_are_rejected(self):
        self.root.joinpath("target").write_text("untouched")
        self.config.parent.mkdir()
        self.config.symlink_to(self.root / "target")
        with self.assertRaisesRegex(awsm.AwsmError, "symlink"):
            awsm.save_profile("dev", {"region": "eu-west-1"}, {})
        self.assertEqual(self.root.joinpath("target").read_text(), "untouched")
        with patch.dict(os.environ, {"AWS_SHARED_CREDENTIALS_FILE": str(self.config)}):
            with self.assertRaisesRegex(awsm.AwsmError, "different files"):
                awsm.save_profile("dev", {}, {})

    def test_sso_template_creates_recommended_shared_session(self):
        result, _, error = self.setup(
            "dev",
            "sso",
            "--sso-session",
            "company",
            "--sso-start-url",
            "https://example.awsapps.com/start",
            "--sso-region",
            "eu-west-1",
            "--account-id",
            "123456789012",
            "--sso-role-name",
            "Developer",
        )
        self.assertEqual(result, 0, error)
        profile, sso = awsm.profile_settings("dev")
        self.assertEqual(profile["sso_session"], "company")
        self.assertEqual(sso["sso_registration_scopes"], "sso:account:access")
        self.assertFalse(self.stored.exists())

    def test_role_template_and_source_cycle_detection(self):
        self.base_profile()
        result, _, error = self.setup(
            "dev",
            "role",
            "--source-profile",
            "base",
            "--role-arn",
            "arn:aws:iam::123456789012:role/Developer",
            "--mfa-serial",
            "arn:aws:iam::123456789012:mfa/example",
        )
        self.assertEqual(result, 0, error)
        self.assertEqual(awsm.profile_type(awsm.profile_settings("dev")[0]), "role")
        result, _, error = self.setup(
            "base",
            "role",
            "--source-profile",
            "dev",
            "--role-arn",
            "arn:aws:iam::123456789012:role/Loop",
            "--replace",
        )
        self.assertEqual(result, 1)
        self.assertIn("Cycle", error)
        self.assertEqual(
            awsm.profile_type(awsm.profile_settings("base")[0]), "access-key"
        )

    def test_mfa_template_installs_credential_process_without_saving_tokens(self):
        self.base_profile()
        result, _, error = self.setup(
            "secure",
            "mfa",
            "--source-profile",
            "base",
            "--mfa-serial",
            "arn:aws:iam::123456789012:mfa/example",
        )
        self.assertEqual(result, 0, error)
        profile, _ = awsm.profile_settings("secure")
        command = shlex.split(profile["credential_process"])
        self.assertIn("token", command)
        self.assertIn("base", command)
        self.assertNotIn("[secure]", self.stored.read_text())

    def test_mfa_code_uses_stdin_and_stdout_is_only_credential_json(self):
        self.base_profile()
        data = {
            "AccessKeyId": "ASIAEXAMPLE",
            "SecretAccessKey": "example",
            "SessionToken": "token",
            "Expiration": "2099-01-01T00:00:00Z",
        }
        with (
            patch.object(awsm, "ask", return_value="123456"),
            patch.object(
                awsm, "aws", return_value=json.dumps({"Credentials": data})
            ) as call,
        ):
            result, output, error = self.run_cli(
                "token", "base", "--mfa-serial", "arn:aws:iam::123456789012:mfa/example"
            )
        self.assertEqual(result, 0, error)
        self.assertEqual(json.loads(output)["SessionToken"], "token")
        self.assertNotIn("123456", str(call.call_args.args))
        self.assertEqual(
            json.loads(call.call_args.kwargs["input_text"])["TokenCode"], "123456"
        )

    def test_console_login_dispatches_native_aws_login(self):
        self.setup("browser", "console-login")
        with patch.object(awsm, "aws") as call:
            awsm.login_profile("browser")
        call.assert_called_once_with(["login", "--profile", "browser"], stdout=None)

    def test_role_login_follows_sso_source_and_cycles_are_rejected(self):
        awsm.save_profile(
            "company",
            {
                "sso_start_url": "https://example.awsapps.com/start",
                "sso_account_id": "123456789012",
                "sso_role_name": "Developer",
                "sso_region": "eu-west-1",
            },
            {},
        )
        awsm.save_profile(
            "dev",
            {
                "role_arn": "arn:aws:iam::123456789012:role/Developer",
                "source_profile": "company",
            },
            {},
        )
        with patch.object(awsm, "aws") as call:
            awsm.login_profile("dev")
        call.assert_called_once_with(
            ["sso", "login", "--profile", "company"], stdout=None
        )
        awsm.save_profile(
            "company",
            {
                "source_profile": "dev",
                "role_arn": "arn:aws:iam::123456789012:role/Loop",
            },
            {},
            replace=True,
        )
        with self.assertRaisesRegex(awsm.AwsmError, "Cycle"):
            awsm.login_profile("dev")

    def test_shared_sso_session_is_not_silently_changed(self):
        settings = {
            "sso_start_url": "https://example.awsapps.com/start",
            "sso_region": "eu-west-1",
            "sso_registration_scopes": "sso:account:access",
        }
        awsm.save_profile(
            "first", {"sso_session": "company"}, {}, session=("company", settings)
        )
        original = self.config.read_text()
        with self.assertRaisesRegex(awsm.AwsmError, "different settings"):
            awsm.save_profile(
                "second",
                {"sso_session": "company"},
                {},
                session=("company", dict(settings, sso_region="us-east-1")),
            )
        self.assertEqual(self.config.read_text(), original)

    def test_web_identity_and_metadata_templates(self):
        result, _, error = self.setup(
            "oidc",
            "web-identity",
            "--role-arn",
            "arn:aws:iam::123456789012:role/OIDC",
            "--token-file",
            "/tmp/synthetic-token",
        )
        self.assertEqual(result, 0, error)
        self.assertEqual(
            awsm.profile_type(awsm.profile_settings("oidc")[0]), "web-identity"
        )
        result, _, error = self.setup("workload", "metadata")
        self.assertEqual(result, 0, error)

    def test_credentials_only_profiles_are_listed_and_usable(self):
        self.stored.parent.mkdir()
        self.stored.write_text(
            "[legacy]\naws_access_key_id = AKIAEXAMPLE\naws_secret_access_key = example\n"
        )
        result, output, error = self.run_cli("profiles")
        self.assertEqual(result, 0, error)
        self.assertIn("legacy\taccess-key", output)
        self.assertNotIn("AKIAEXAMPLE", output)

    def test_static_credentials_export_without_session_token(self):
        self.base_profile()
        with patch.object(
            awsm,
            "aws",
            return_value=json.dumps(
                {"AccessKeyId": "AKIAEXAMPLE", "SecretAccessKey": "example"}
            ),
        ):
            data = awsm.credentials("base")
        exports = awsm.shell_exports("base", data)
        self.assertNotIn("export AWS_SESSION_TOKEN=", exports)
        self.assertIn("AWS_SESSION_TOKEN", exports.splitlines()[0])

    def test_explicit_environment_source_keeps_keys_but_clears_old_profile(self):
        awsm.save_profile(
            "envrole",
            {
                "role_arn": "arn:aws:iam::123456789012:role/Developer",
                "credential_source": "Environment",
            },
            {},
        )
        os.environ["AWS_PROFILE"] = "stale"
        with patch(
            "subprocess.run", return_value=subprocess.CompletedProcess([], 0, "{}", "")
        ) as call:
            awsm.aws(
                ["configure", "export-credentials", "--profile", "envrole"],
                capture=True,
            )
        actual = call.call_args.kwargs["env"]
        self.assertEqual(actual["AWS_ACCESS_KEY_ID"], "AKIAEXAMPLE")
        self.assertNotIn("AWS_PROFILE", actual)

    def test_provider_console_link_needs_no_credential_exchange(self):
        awsm.save_profile(
            "provider",
            {
                "credential_process": "trusted-helper",
                "awsm_console_url": "https://example.com/aws-portal",
            },
            {},
        )
        with patch.object(
            awsm, "aws", side_effect=AssertionError("no credential exchange")
        ):
            self.assertEqual(
                awsm.console_url("provider"), "https://example.com/aws-portal"
            )

    def test_role_console_uses_https_post_not_credentials_in_url(self):
        awsm.save_profile(
            "role",
            {
                "role_arn": "arn:aws:iam::123456789012:role/Developer",
                "source_profile": "base",
            },
            {},
        )
        data = {
            "AccessKeyId": "ASIAEXAMPLE",
            "SecretAccessKey": "example-secret",
            "SessionToken": "example-token",
        }
        response = io.BytesIO(b'{"SigninToken":"example-signin-token"}')
        with (
            patch.object(awsm, "credentials", return_value=data),
            patch.object(
                awsm,
                "aws",
                return_value=json.dumps(
                    {"Arn": "arn:aws:sts::123456789012:assumed-role/Developer/example"}
                ),
            ),
            patch("urllib.request.urlopen", return_value=response) as call,
        ):
            url = awsm.console_url("role")
        request = call.call_args.args[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertNotIn("example-secret", request.full_url)
        self.assertNotIn("example-secret", url)
        self.assertIn("SigninToken=example-signin-token", url)

    def test_invalid_name_missing_secret_and_bad_duration_do_not_save(self):
        for name, template, options in (
            ("bad\n[evil]", "metadata", ()),
            ("dev", "session", ()),
            ("dev", "mfa", ("--duration", "1")),
        ):
            with self.subTest(template=template):
                result, _, _ = self.setup(name, template, *options)
                self.assertEqual(result, 1)
        self.assertFalse(self.config.exists())

    def test_config_parse_errors_do_not_disclose_secret_lines(self):
        self.config.parent.mkdir()
        self.config.write_text("[profile bad]\nsecret-line-without-an-equals-sign\n")
        result, output, error = self.run_cli("profiles")
        self.assertEqual(result, 1)
        self.assertNotIn("secret-line-without", output + error)


if __name__ == "__main__":
    unittest.main()
