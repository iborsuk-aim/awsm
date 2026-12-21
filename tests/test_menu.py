"""Keyboard navigation, profile actions, shell handoff, and scoped deletion."""

import curses
import io
import os
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import awsm


class TTY(io.StringIO):
    def isatty(self):
        return True


class Window:
    def __init__(self, keys, size=(24, 80)):
        self.keys = iter(keys)
        self.size = size
        self.rendered = []

    def getmaxyx(self):
        return self.size

    def erase(self):
        pass

    def keypad(self, enabled):
        pass

    def refresh(self):
        pass

    def addnstr(self, y, x, text, length, attributes):
        self.rendered.append(text[:length])

    def get_wch(self):
        return next(self.keys)


class MenuTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = self.root / "config"
        self.stored = self.root / "credentials"
        self.config.write_text(
            "[profile quick]\nregion = eu-west-1\n[profile company]\nsso_session = shared\nsso_account_id = 123456789012\nsso_role_name = Developer\n[sso-session shared]\nsso_start_url = https://example.awsapps.com/start\nsso_region = eu-west-1\n"
        )
        self.stored.write_text(
            "[quick]\naws_access_key_id = ASIAEXAMPLE\naws_secret_access_key = synthetic-secret\naws_session_token = synthetic-token\n"
        )
        env = patch.dict(
            os.environ,
            {
                "HOME": str(self.root),
                "AWS_CONFIG_FILE": str(self.config),
                "AWS_SHARED_CREDENTIALS_FILE": str(self.stored),
                "TERM": "xterm-256color",
            },
            clear=True,
        )
        env.start()
        self.addCleanup(env.stop)

    def pick(self, keys, *, items=None, initial=0, shortcuts=None, size=(24, 80)):
        window = Window(keys, size)
        items = items or [
            {"id": "company", "cells": ("company", "sso")},
            {"id": "quick", "cells": ("quick", "session")},
        ]
        with ExitStack() as stack:
            for name, value in (
                ("wrapper", lambda callback: callback(window)),
                ("curs_set", lambda value: None),
                ("set_escdelay", lambda value: None),
                ("has_colors", lambda: False),
            ):
                stack.enter_context(patch.object(curses, name, value))
            stack.enter_context(redirect_stdout(TTY()))
            stack.enter_context(patch.object(awsm.sys, "stdin", TTY()))
            result = awsm.select_menu(
                "Profiles",
                items,
                columns=("PROFILE", "AUTH"),
                initial=initial,
                shortcuts=shortcuts,
            )
        return result, window

    def test_arrow_navigation_selects_second_profile(self):
        selected, window = self.pick([curses.KEY_DOWN, "\n"])
        self.assertEqual(selected, "quick")
        self.assertIn("awsm  /  Profiles", window.rendered)

    def test_keyboard_search_filters_profiles(self):
        selected, _ = self.pick(["/", "q", "u", "i", "c", "k", "\n", "\n"])
        self.assertEqual(selected, "quick")

    def test_escape_clears_search_before_leaving_menu(self):
        selected, _ = self.pick(["/", "x", "\x1b", "\n"])
        self.assertEqual(selected, "company")

    def test_end_key_and_wrapping_navigation(self):
        self.assertEqual(self.pick([curses.KEY_END, "\n"])[0], "quick")
        self.assertEqual(self.pick([curses.KEY_UP, "\n"])[0], "quick")

    def test_cancel_and_new_shortcut(self):
        self.assertIsNone(self.pick(["q"])[0])
        self.assertEqual(self.pick(["n"], shortcuts={"n": "new"})[0], "new")

    def test_small_terminal_can_be_cancelled(self):
        selected, window = self.pick(["q"], size=(5, 30))
        self.assertIsNone(selected)
        self.assertTrue(any("Resize terminal" in value for value in window.rendered))

    def test_delete_config_only_retains_credentials_and_listing(self):
        awsm.save_profile("quick", {}, {}, replace=True, delete_scope="config")
        self.assertNotIn("[profile quick]", self.config.read_text())
        self.assertIn("[quick]", self.stored.read_text())
        row = next(row for row in awsm.profile_rows() if row["name"] == "quick")
        self.assertEqual(row["auth"], "session")
        self.assertEqual(row["region"], "-")

    def test_delete_both_preserves_other_profiles_and_shared_sso(self):
        awsm.save_profile("quick", {}, {}, replace=True, delete_scope="both")
        self.assertNotIn("[profile quick]", self.config.read_text())
        self.assertNotIn("[quick]", self.stored.read_text())
        self.assertIn("[sso-session shared]", self.config.read_text())
        self.assertIn("[profile company]", self.config.read_text())
        self.assertNotIn("quick", [row["name"] for row in awsm.profile_rows()])

    def test_sso_profile_deletion_keeps_shared_session(self):
        awsm.save_profile("company", {}, {}, replace=True, delete_scope="both")
        self.assertIn("[sso-session shared]", self.config.read_text())
        self.assertNotIn("[profile company]", self.config.read_text())

    def test_delete_cancel_is_default_and_writes_nothing(self):
        with (
            patch.object(awsm, "select_menu", return_value=None) as picker,
            patch.object(awsm, "save_profile") as save,
        ):
            awsm.delete_menu("quick")
        self.assertEqual(picker.call_args.kwargs["initial"], 2)
        save.assert_not_called()

    def test_deletion_failure_rolls_back_both_files(self):
        before = (self.config.read_text(), self.stored.read_text())
        replace = os.replace

        def fail_credentials(source, destination):
            if Path(destination) == self.stored:
                raise OSError("simulated failure")
            replace(source, destination)

        with patch("os.replace", side_effect=fail_credentials):
            with self.assertRaises(OSError):
                awsm.save_profile("quick", {}, {}, replace=True, delete_scope="both")
        self.assertEqual((self.config.read_text(), self.stored.read_text()), before)

    def test_unknown_delete_target_is_rejected(self):
        before = self.config.read_text()
        with self.assertRaisesRegex(awsm.AwsmError, "nothing was deleted"):
            awsm.save_profile("missing", {}, {}, replace=True, delete_scope="both")
        self.assertEqual(self.config.read_text(), before)

    def test_handoff_contains_only_profile_name(self):
        path = self.root / "choice"
        path.touch(mode=0o600)
        awsm.write_menu_selection(path, "quick")
        self.assertEqual(path.read_text(), "quick\n")
        self.assertNotIn("synthetic", path.read_text())

    def test_handoff_rejects_nonempty_or_public_files_without_truncating(self):
        path = self.root / "choice"
        path.write_text("keep this content")
        path.chmod(0o600)
        with self.assertRaises(awsm.AwsmError):
            awsm.write_menu_selection(path, "quick")
        self.assertEqual(path.read_text(), "keep this content")
        path.write_text("")
        path.chmod(0o644)
        with self.assertRaises(awsm.AwsmError):
            awsm.write_menu_selection(path, "quick")

    def test_menu_login_selects_shell_profile_without_printing_secrets(self):
        path = self.root / "choice"
        path.touch(mode=0o600)
        out = io.StringIO()
        with (
            patch.object(
                awsm, "select_menu", side_effect=[("profile", "quick"), "login"]
            ),
            patch.object(awsm, "login_profile") as login,
            redirect_stdout(out),
            redirect_stderr(io.StringIO()),
        ):
            awsm.profile_menu(path)
        login.assert_called_once_with("quick")
        self.assertEqual(path.read_text(), "quick\n")
        self.assertEqual(out.getvalue(), "")

    def test_new_wizard_cancel_does_not_write_files(self):
        before = self.config.read_text()
        with patch.object(awsm, "select_menu", return_value=None):
            awsm.new_profile(awsm.parser().parse_args(["new"]))
        self.assertEqual(self.config.read_text(), before)

    def test_new_wizard_creates_selected_session_template(self):
        args = awsm.parser().parse_args(["new", "created", "--region", "eu-west-1"])
        with (
            patch.object(awsm, "select_menu", return_value="session"),
            patch(
                "getpass.getpass",
                side_effect=["ASIAEXAMPLE", "synthetic-secret", "synthetic-token"],
            ),
            redirect_stdout(io.StringIO()),
        ):
            awsm.new_profile(args)
        self.assertEqual(
            awsm.profile_settings("created")[0]["aws_session_token"], "synthetic-token"
        )

    def test_profile_table_can_show_broken_sso_for_repair_or_delete(self):
        self.config.write_text("[profile broken]\nsso_session = missing\n")
        self.assertIn("broken", [row["name"] for row in awsm.profile_rows()])

    def test_noninteractive_menu_fails_without_control_sequences(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(awsm.main(["menu"]), 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("interactive terminal", err.getvalue())


if __name__ == "__main__":
    unittest.main()
