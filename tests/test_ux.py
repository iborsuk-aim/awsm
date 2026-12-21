"""Terminal presentation must never corrupt credential output or disclose secrets."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import awsm


class TTY(io.StringIO):
    def isatty(self):
        return True


class TerminalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        config = root / "config"
        config.write_text(
            "[profile quick]\nregion = eu-west-1\n[profile company]\nsso_start_url = https://example.awsapps.com/start\nsso_region = eu-west-1\nsso_account_id = 123456789012\nsso_role_name = Developer\n"
        )
        stored = root / "credentials"
        stored.write_text(
            "[quick]\naws_access_key_id = ASIAEXAMPLE\naws_secret_access_key = NEVER-PRINT-THIS-SECRET\naws_session_token = NEVER-PRINT-THIS-TOKEN\n"
        )
        env = patch.dict(
            os.environ,
            {
                "HOME": str(root),
                "AWS_CONFIG_FILE": str(config),
                "AWS_SHARED_CREDENTIALS_FILE": str(stored),
                "TERM": "xterm-256color",
            },
            clear=True,
        )
        env.start()
        self.addCleanup(env.stop)
        self.data = {
            "Version": 1,
            "AccessKeyId": "ASIAEXAMPLE",
            "SecretAccessKey": "NEVER-PRINT-THIS-SECRET",
            "SessionToken": "NEVER-PRINT-THIS-TOKEN",
        }

    def test_tty_table_has_headers_colors_selection_and_no_secrets(self):
        os.environ["AWS_PROFILE"] = "quick"
        out = TTY()
        with redirect_stdout(out):
            self.assertEqual(awsm.main(["profiles"]), 0)
        value = out.getvalue()
        self.assertIn("PROFILE", value)
        self.assertIn("AUTH", value)
        self.assertIn("REGION", value)
        self.assertIn("\033[32m*", value)
        self.assertIn("quick", value)
        self.assertNotIn("NEVER-PRINT", value)

    def test_piped_profiles_stay_tsv_without_color(self):
        out = io.StringIO()
        with redirect_stdout(out):
            awsm.main(["profiles"])
        self.assertIn("quick\tsession\teu-west-1", out.getvalue())
        self.assertNotIn("\033[", out.getvalue())

    def test_profile_aliases_list_instead_of_activating(self):
        for alias in ("profile", "list", "ls"):
            out = io.StringIO()
            with (
                self.subTest(alias=alias),
                redirect_stdout(out),
                patch.object(
                    awsm, "credentials", side_effect=AssertionError("must not activate")
                ),
            ):
                self.assertEqual(awsm.main([alias]), 0)
            self.assertIn("quick\tsession", out.getvalue())

    def test_no_color_overrides_force_color_and_context_does_not_leak(self):
        out = TTY()
        with patch.dict(os.environ, {"NO_COLOR": "1"}), redirect_stdout(out):
            awsm.main(["--color", "always", "profiles"])
        self.assertNotIn("\033[", out.getvalue())
        self.assertIsNone(awsm.COLOR_MODE.get())

    def test_no_color_flag_disables_tty_color(self):
        out = TTY()
        with redirect_stdout(out):
            awsm.main(["--no-color", "profiles"])
        self.assertNotIn("\033[", out.getvalue())
        self.assertIn("PROFILE", out.getvalue())

    def test_json_and_shell_exports_remain_clean_with_forced_color(self):
        for extra in ([], ["--format", "json"]):
            out, err = io.StringIO(), io.StringIO()
            with (
                redirect_stdout(out),
                redirect_stderr(err),
                patch.object(awsm, "credentials", return_value=self.data),
            ):
                self.assertEqual(
                    awsm.main(["--color", "always", "print", "quick", *extra]), 0
                )
            self.assertNotIn("\033[", out.getvalue())
            self.assertEqual(err.getvalue(), "")
            if extra:
                self.assertEqual(json.loads(out.getvalue()), self.data)
            else:
                self.assertIn("export AWS_SESSION_TOKEN=", out.getvalue())

    def test_unknown_profile_has_error_and_next_step_without_exports(self):
        out, err = io.StringIO(), TTY()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(awsm.main(["missing"]), 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("\033[31m", err.getvalue())
        self.assertIn("awsm setup missing", err.getvalue())
        self.assertIn("awsm profiles", err.getvalue())

    def test_command_typo_suggests_profiles(self):
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(awsm.main(["progile"]), 1)
        self.assertIn("Did you mean awsm profiles?", err.getvalue())

    def test_expired_sso_has_specific_login_command(self):
        out, err = io.StringIO(), io.StringIO()
        with (
            redirect_stdout(out),
            redirect_stderr(err),
            patch.object(
                awsm,
                "aws",
                side_effect=awsm.AwsmError("Token has expired and refresh failed"),
            ),
        ):
            self.assertEqual(awsm.main(["use", "company", "--shell-hook"]), 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("Sign-in or session expired", err.getvalue())
        self.assertIn("awsm company --login", err.getvalue())
        self.assertNotIn("refresh failed", err.getvalue())

    def test_activation_summary_never_prints_credentials(self):
        out, err = io.StringIO(), TTY()
        with (
            patch.dict(
                os.environ,
                {
                    "AWSM_PROFILE": "quick",
                    "AWS_ACCESS_KEY_ID": "ASIAEXAMPLE",
                    "AWS_SECRET_ACCESS_KEY": "NEVER-PRINT-THIS-SECRET",
                    "AWS_SESSION_TOKEN": "NEVER-PRINT-THIS-TOKEN",
                    "AWS_REGION": "eu-west-1",
                },
            ),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            self.assertEqual(awsm.main(["_active"]), 0)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("Active", err.getvalue())
        self.assertIn("key + secret + token", err.getvalue())
        self.assertNotIn("NEVER-PRINT", err.getvalue())
        self.assertNotIn("ASIAEXAMPLE", err.getvalue())

    def test_no_arguments_shows_quick_start(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(awsm.main([]), 0)
        self.assertIn("awsm setup quick --template session", out.getvalue())
        self.assertIn("awsm profiles", out.getvalue())

    def test_profiles_json_remains_parseable_under_color(self):
        out = TTY()
        with redirect_stdout(out):
            awsm.main(["--color", "always", "profiles", "--format", "json"])
        rows = json.loads(out.getvalue())
        self.assertEqual({row["name"] for row in rows}, {"company", "quick"})
        self.assertNotIn("NEVER-PRINT", out.getvalue())

    def test_terminal_control_sequences_are_not_rendered_from_metadata(self):
        out = TTY()
        with redirect_stdout(out):
            awsm.notice("info", "safe\033[2J\x07value", stream=out)
        self.assertNotIn("\033[2J", out.getvalue())
        self.assertNotIn("\x07", out.getvalue())


if __name__ == "__main__":
    unittest.main()
