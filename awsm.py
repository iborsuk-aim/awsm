#!/usr/bin/env python3
"""Quick AWS profile setup and shell/browser sessions. Standard library only."""

import argparse
import configparser
import curses
import difflib
import fcntl
import getpass
import io
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import uuid
import warnings
import webbrowser
from contextlib import ExitStack
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode, urlsplit, urlunsplit

__version__ = "0.5.0"
COLOR_MODE = ContextVar("awsm_color", default=None)
COLORS = {
    "red": "31",
    "green": "32",
    "yellow": "33",
    "blue": "34",
    "magenta": "35",
    "cyan": "36",
    "dim": "2",
    "bold": "1",
}
CREDENTIAL_VARS = (
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_SECURITY_TOKEN",
    "AWS_CREDENTIAL_EXPIRATION",
)
SESSION_VARS = CREDENTIAL_VARS + (
    "AWS_PROFILE",
    "AWS_DEFAULT_PROFILE",
    "AWS_REGION",
    "AWS_DEFAULT_REGION",
    "AWSM_PROFILE",
)


class AwsmError(Exception):
    """An actionable CLI error."""

    def __init__(self, message, *, hint=None):
        super().__init__(message)
        self.hint = hint


def interactive(stream):
    return bool(getattr(stream, "isatty", lambda: False)())


def interactive_stream():
    return interactive(sys.stderr)


def clean_text(value):
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", "", str(value))


def paint(value, color, stream=None):
    stream = sys.stderr if stream is None else stream
    value = clean_text(value)
    mode = COLOR_MODE.get() or os.environ.get("AWSM_COLOR", "auto")
    enabled = mode == "always" or (
        mode == "auto" and interactive(stream) and os.environ.get("TERM") != "dumb"
    )
    if "NO_COLOR" in os.environ or mode == "never":
        enabled = False
    return f"\033[{COLORS[color]}m{value}\033[0m" if enabled else value


def notice(kind, text, *, hint=None, stream=None):
    stream = sys.stderr if stream is None else stream
    icon, color = {
        "success": ("✓", "green"),
        "error": ("✗", "red"),
        "warning": ("!", "yellow"),
        "info": ("›", "cyan"),
    }[kind]
    lines = str(text).splitlines() or [""]
    print(f"{paint(icon, color, stream)} {paint(lines[0], color, stream)}", file=stream)
    for line in lines[1:]:
        print(f"  {clean_text(line)}", file=stream)
    if hint:
        print(
            f"  {paint('Next:', 'dim', stream)} {paint(hint, 'cyan', stream)}",
            file=stream,
        )


def expiry_text(value):
    if not value:
        return None
    try:
        expiry = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if expiry.tzinfo is None:
            return None
        seconds = int((expiry - datetime.now(timezone.utc)).total_seconds())
    except (ValueError, TypeError, AttributeError):
        return None
    if seconds <= 0:
        return "Expired — reactivate with fresh credentials"
    minutes = max(1, seconds // 60)
    hours, minutes = divmod(minutes, 60)
    return f"Expires in {hours}h {minutes}m" if hours else f"Expires in {minutes}m"


def active_summary():
    name = os.environ.get("AWSM_PROFILE")
    if not name or not os.environ.get("AWS_ACCESS_KEY_ID"):
        return
    try:
        profile, _ = profile_settings(name)
    except AwsmError:
        profile = {}
    notice("success", f"Active · {name}")
    details = f"{profile_type(profile)}  ·  {os.environ.get('AWS_REGION') or profile.get('region') or 'region not set'}"
    details += (
        "  ·  key + secret + token"
        if os.environ.get("AWS_SESSION_TOKEN")
        else "  ·  key + secret"
    )
    print("  " + paint(details, "dim"), file=sys.stderr)
    expiration = expiry_text(os.environ.get("AWS_CREDENTIAL_EXPIRATION"))
    if expiration:
        print(
            "  "
            + paint(
                expiration, "yellow" if expiration.startswith("Expired") else "dim"
            ),
            file=sys.stderr,
        )


def welcome():
    print(paint("awsm", "bold", sys.stdout) + "  AWS profiles & sessions")
    selected = os.environ.get("AWS_PROFILE")
    print(paint(f"Selected: {selected or 'none'}", "dim", sys.stdout))
    print()
    for command, description in (
        ("awsm profiles", "List profiles and auth types"),
        ("awsm setup quick --template session", "Save access key, secret and token"),
        ("awsm <profile>", "Activate credentials in this terminal"),
        ("awsm <profile> --login", "Sign in, then activate"),
        ("awsm console <profile>", "Open the browser console"),
        ("awsm off", "Clear terminal credentials"),
    ):
        print(f"  {paint(command.ljust(38), 'cyan', sys.stdout)} {description}")
    print(
        "\n"
        + paint(
            'Shell setup: eval "$(awsm init zsh)"  ·  Help: awsm --help',
            "dim",
            sys.stdout,
        )
    )


def list_profiles(output_format="auto"):
    rows = profile_rows()
    if output_format == "auto":
        output_format = "table" if interactive(sys.stdout) else "tsv"
    if output_format == "json":
        print(json.dumps(rows, indent=2))
        return
    if output_format == "tsv":
        for row in rows:
            print(
                f"{clean_text(row['name'])}\t{clean_text(row['auth'])}\t{clean_text(row['region'])}"
            )
        return
    print(
        paint("AWS profiles", "bold", sys.stdout)
        + paint(f"  {len(rows)} configured", "dim", sys.stdout)
    )
    if not rows:
        notice(
            "info",
            "No profiles yet.",
            hint="awsm new",
            stream=sys.stdout,
        )
        return
    name_width = max(7, *(len(clean_text(row["name"])) for row in rows))
    auth_width = max(4, *(len(row["auth"]) for row in rows))
    header = f"  {'PROFILE':<{name_width}}  {'AUTH':<{auth_width}}  REGION"
    print("\n" + paint(header, "dim", sys.stdout))
    for row in rows:
        marker = paint("*", "green", sys.stdout) if row["selected"] else " "
        label = clean_text(row["name"]).ljust(name_width)
        auth = row["auth"].ljust(auth_width)
        auth_color = (
            "yellow"
            if row["auth"] == "access-key"
            else "magenta"
            if row["auth"] in ("sso", "mfa")
            else "cyan"
        )
        print(
            f"{marker} {paint(label, 'green' if row['selected'] else 'bold', sys.stdout)}  {paint(auth, auth_color, sys.stdout)}  {paint(row['region'], 'dim', sys.stdout)}"
        )
    print(
        "\n"
        + paint(
            "* selected in this terminal · login is checked during activation",
            "dim",
            sys.stdout,
        )
    )
    print(
        paint(
            "Use: awsm <profile>   Sign in: awsm <profile> --login", "dim", sys.stdout
        )
    )


def profile_rows():
    config = read_config()
    stored = read_ini(aws_paths()[1])
    names = {
        "default" if section == "default" else section[8:]
        for section in config.sections()
        if section == "default" or section.startswith("profile ")
    }
    names.update(stored.sections())
    rows = []
    for name in sorted(names):
        section = "default" if name == "default" else f"profile {name}"
        profile = dict(config[section]) if section in config else {}
        if name in stored:
            profile.update(dict(stored[name]))
        rows.append(
            {
                "name": name,
                "auth": profile_type(profile),
                "region": profile.get("region", "-"),
                "selected": name == os.environ.get("AWS_PROFILE"),
            }
        )
    return rows


def select_menu(title, items, *, columns=(), description="", initial=0, shortcuts=None):
    """Arrow-key picker. Each item exposes only display metadata, never credentials."""
    if (
        not interactive(sys.stdin)
        or not interactive(sys.stdout)
        or os.environ.get("TERM") == "dumb"
    ):
        raise AwsmError(
            "This menu needs an interactive terminal.",
            hint="Use awsm profiles or awsm setup PROFILE --template session in scripts.",
        )
    shortcuts = shortcuts or {}

    def screen(window):
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        window.keypad(True)
        if hasattr(curses, "set_escdelay"):
            curses.set_escdelay(30)
        accent, selected_style = curses.A_BOLD, curses.A_REVERSE | curses.A_BOLD
        if (
            curses.has_colors()
            and "NO_COLOR" not in os.environ
            and (COLOR_MODE.get() or os.environ.get("AWSM_COLOR")) != "never"
        ):
            curses.start_color()
            try:
                curses.use_default_colors()
                background = -1
            except curses.error:
                background = curses.COLOR_BLACK
            curses.init_pair(1, curses.COLOR_CYAN, background)
            curses.init_pair(2, curses.COLOR_BLACK, curses.COLOR_CYAN)
            accent = curses.color_pair(1) | curses.A_BOLD
            selected_style = curses.color_pair(2) | curses.A_BOLD
        position, search, filtering = initial, "", False
        while True:
            height, width = window.getmaxyx()
            window.erase()

            def line(y, x, text, attributes=0, height=height, width=width):
                if 0 <= y < height and 0 <= x < width - 1:
                    try:
                        window.addnstr(
                            y, x, clean_text(text), max(0, width - x - 1), attributes
                        )
                    except curses.error:
                        pass

            if height < 10 or width < 45:
                line(0, 0, "Resize terminal (at least 45 x 10), or press q.", accent)
                window.refresh()
                if window.get_wch() in ("q", "\x1b"):
                    return None
                continue
            visible = [
                item
                for item in items
                if not search or search.casefold() in " ".join(item["cells"]).casefold()
            ]
            position = min(max(0, position), max(0, len(visible) - 1))
            line(1, 2, "awsm  /  " + title, accent)
            line(2, 2, description, curses.A_DIM)
            line(
                3,
                2,
                ("Search: " + search + ("_" if filtering else ""))
                if search or filtering
                else "",
            )
            widths = []
            count = max((len(item["cells"]) for item in items), default=1)
            for column in range(count):
                desired = max(
                    [len(columns[column]) if column < len(columns) else 0]
                    + [
                        len(clean_text(item["cells"][column]))
                        for item in items
                        if column < len(item["cells"])
                    ]
                )
                widths.append(min(desired, 30 if column == 0 else 18))

            def row_text(cells, widths=widths):
                rendered = []
                for index, value in enumerate(cells):
                    value = clean_text(value)
                    if index < len(cells) - 1:
                        value = value[: widths[index]].ljust(widths[index])
                    rendered.append(value)
                return "  ".join(rendered)

            line(4, 4, row_text(columns), curses.A_DIM)
            capacity = max(1, height - 9)
            offset = max(0, position - capacity + 1)
            for index, item in enumerate(
                visible[offset : offset + capacity], start=offset
            ):
                chosen = index == position
                line(
                    5 + index - offset,
                    2,
                    ("> " if chosen else "  ") + row_text(item["cells"]),
                    selected_style if chosen else 0,
                )
            if not visible:
                line(5, 4, "No matches. Press Esc to clear the search.", curses.A_DIM)
            navigation = "Up/Down move   Enter select   / search   Esc/q back"
            if "n" in shortcuts:
                navigation += "   n new   r refresh"
            line(height - 3, 2, navigation, curses.A_DIM)
            line(
                height - 2,
                2,
                f"{position + 1 if visible else 0}/{len(visible)}",
                accent,
            )
            window.refresh()
            key = window.get_wch()
            if key == curses.KEY_RESIZE:
                continue
            if key == "\x1b":
                if filtering or search:
                    search, filtering, position = "", False, 0
                    continue
                return None
            if filtering:
                if key in ("\n", "\r", curses.KEY_ENTER):
                    filtering = False
                elif key in (curses.KEY_BACKSPACE, "\x7f", "\b"):
                    search, position = search[:-1], 0
                elif isinstance(key, str) and key.isprintable():
                    search, position = search + key, 0
                continue
            if key in ("q", "Q"):
                return None
            if key in shortcuts:
                return shortcuts[key]
            if key == "/":
                filtering = True
            elif key in (curses.KEY_UP, "k"):
                position = (position - 1) % max(1, len(visible))
            elif key in (curses.KEY_DOWN, "j", "\t"):
                position = (position + 1) % max(1, len(visible))
            elif key == curses.KEY_HOME:
                position = 0
            elif key == curses.KEY_END:
                position = max(0, len(visible) - 1)
            elif key == curses.KEY_NPAGE:
                position = min(max(0, len(visible) - 1), position + capacity)
            elif key == curses.KEY_PPAGE:
                position = max(0, position - capacity)
            elif key in ("\n", "\r", curses.KEY_ENTER) and visible:
                return visible[position]["id"]

    try:
        return curses.wrapper(screen)
    except curses.error as exc:
        raise AwsmError(
            "Could not initialize the terminal picker.",
            hint="Use awsm profiles or check your TERM setting.",
        ) from exc


def write_menu_selection(path, name):
    """The shell handoff contains only a profile name, never keys or shell code."""
    if any(character in name for character in "\r\n\x00"):
        raise AwsmError("This profile name cannot be passed to the shell hook.")
    fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "w") as file:
        metadata = os.fstat(file.fileno())
        if (
            metadata.st_uid != os.getuid()
            or metadata.st_nlink != 1
            or metadata.st_mode & 0o077
            or not stat.S_ISREG(metadata.st_mode)
            or metadata.st_size
        ):
            raise AwsmError("Unsafe shell-menu handoff file.")
        file.write(name + "\n")


def new_profile(args):
    if not args.template:
        choices = [
            {"id": name, "cells": (name, description)}
            for name, description in TEMPLATES.items()
        ]
        choices.sort(key=lambda item: item["id"] != "session")
        args.template = select_menu(
            "New profile / authentication",
            choices,
            columns=("TEMPLATE", "USE FOR"),
            description="Choose how this profile obtains AWS credentials.",
        )
        if args.template is None:
            return
    args.profile = args.profile or ask("Profile name")
    setup_profile(args)


def pause_menu():
    print(
        "\n" + paint("Press Enter to return to profiles...", "dim"),
        end="",
        file=sys.stderr,
        flush=True,
    )
    input()


def delete_menu(name, *, pause=True):
    choices = [
        {
            "id": "both",
            "cells": (
                "Config + saved credentials",
                "Remove this profile from both local AWS files",
            ),
        },
        {
            "id": "config",
            "cells": ("Config only", "Keep access keys and tokens in credentials"),
        },
        {"id": None, "cells": ("Cancel", "Keep this profile unchanged")},
    ]
    scope = select_menu(
        f"Delete / {name}",
        choices,
        columns=("REMOVE", "EFFECT"),
        description="Local files only. Shared SSO sessions and AWS resources are not deleted.",
        initial=2,
    )
    if scope is None:
        return
    save_profile(name, {}, {}, replace=True, delete_scope=scope)
    notice(
        "success",
        f"Removed {name!r} from {'config and credentials' if scope == 'both' else 'config only'}.",
    )
    if scope == "config":
        notice(
            "info",
            "Saved credentials were kept; the profile may still appear in the list.",
        )
    if os.environ.get("AWS_PROFILE") == name:
        notice(
            "warning",
            "Current terminal exports are unchanged. Use awsm off to clear them.",
        )
    if pause:
        pause_menu()


def profile_menu(shell_output=None):
    current = os.environ.get("AWS_PROFILE")
    while True:
        rows = profile_rows()
        items = [
            {
                "id": ("profile", row["name"]),
                "cells": (
                    ("* " if row["selected"] else "  ") + row["name"],
                    row["auth"],
                    row["region"],
                ),
            }
            for row in rows
        ]
        items.append({"id": ("new", None), "cells": ("+ New profile", "configure", "")})
        initial = next(
            (index for index, row in enumerate(rows) if row["name"] == current), 0
        )
        selected = select_menu(
            "Profiles",
            items,
            columns=("PROFILE", "AUTH", "REGION"),
            description="Choose a profile to see actions. * selected in your terminal.",
            initial=initial,
            shortcuts={"n": ("new", None), "r": ("refresh", None)},
        )
        if selected is None:
            return
        kind, name = selected
        if kind == "refresh":
            continue
        if kind == "new":
            try:
                new_profile(parser().parse_args(["new"]))
            except (AwsmError, ValueError, OSError, EOFError) as exc:
                notice("error", str(exc), hint=getattr(exc, "hint", None))
                pause_menu()
            continue
        current = name
        action = select_menu(
            name,
            [
                {
                    "id": "login",
                    "cells": (
                        "Login / activate",
                        "Sign in and use credentials in this terminal",
                    ),
                },
                {
                    "id": "print",
                    "cells": (
                        "Print credentials",
                        "Show copyable exports: access key, secret, token",
                    ),
                },
                {
                    "id": "console",
                    "cells": (
                        "Open browser console",
                        "Open the selected account or provider portal",
                    ),
                },
                {
                    "id": "delete",
                    "cells": (
                        "Delete profile",
                        "Choose config only, or config + saved credentials",
                    ),
                },
                {"id": None, "cells": ("Back", "Return to all profiles")},
            ],
            columns=("ACTION", "DESCRIPTION"),
            description="Choose what to do with this saved profile.",
        )
        if action is None:
            continue
        try:
            if action == "login":
                notice("info", f"Signing in · {name}")
                login_profile(name)
                if shell_output:
                    write_menu_selection(shell_output, name)
                else:
                    notice(
                        "warning",
                        "Signed in, but this process cannot activate its parent terminal.",
                        hint='eval "$(command awsm init zsh)"; then run awsm again',
                    )
                return
            if action == "delete":
                delete_menu(name)
                continue
            if action == "print":
                print(shell_exports(name, credentials(name)))
            elif action == "console":
                url = console_url(name)
                if not webbrowser.open(url):
                    raise AwsmError("Could not open the browser.")
                notice("success", f"Opened browser console · {name}")
        except (AwsmError, ValueError, KeyError, OSError) as exc:
            notice("error", str(exc), hint=getattr(exc, "hint", None))
        pause_menu()


TEMPLATES = {
    "access-key": "IAM access key and secret",
    "session": "Temporary access key, secret and session token",
    "role": "Assume a role from another profile or workload identity; optional MFA",
    "sso": "IAM Identity Center with a shared SSO session",
    "console-login": "AWS CLI browser login using console credentials",
    "process": "External credential_process (for example a SAML/Okta helper)",
    "web-identity": "OIDC role and web identity token file",
    "mfa": "IAM user session tokens from GetSessionToken with MFA",
    "metadata": "AWS CLI workload provider chain (EC2/ECS metadata)",
}
AUTH_KEYS = {
    "aws_access_key_id",
    "aws_secret_access_key",
    "aws_session_token",
    "aws_security_token",
    "role_arn",
    "source_profile",
    "credential_source",
    "credential_process",
    "web_identity_token_file",
    "sso_session",
    "sso_start_url",
    "sso_region",
    "sso_account_id",
    "sso_role_name",
    "login_session",
    "mfa_serial",
    "external_id",
    "role_session_name",
    "duration_seconds",
    "awsm_auth",
    "awsm_source_profile",
    "awsm_console_url",
    "awsm_expiration",
}


def aws_paths():
    return (
        Path(os.environ.get("AWS_CONFIG_FILE", "~/.aws/config")).expanduser(),
        Path(
            os.environ.get("AWS_SHARED_CREDENTIALS_FILE", "~/.aws/credentials")
        ).expanduser(),
    )


def read_ini(path):
    config = configparser.ConfigParser(interpolation=None)
    try:
        config.read(path)
    except (OSError, configparser.Error) as exc:
        # Parser exceptions can include lines containing secrets.
        raise AwsmError(
            f"Cannot read AWS config/credentials at {path}: {type(exc).__name__}"
        ) from exc
    return config


def read_config():
    return read_ini(aws_paths()[0])


def valid_name(name):
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.@+-]{0,127}", name):
        raise AwsmError(
            "Profile/session names must use letters, digits, _, ., @, + or -."
        )
    return name


def profile_type(profile):
    if profile.get("sso_session") or profile.get("sso_start_url"):
        return "sso"
    if profile.get("login_session"):
        return "console-login"
    if profile.get("awsm_auth"):
        return profile["awsm_auth"]
    if profile.get("web_identity_token_file"):
        return "web-identity"
    if profile.get("role_arn"):
        return "role"
    if profile.get("credential_process"):
        return "process"
    if profile.get("aws_session_token"):
        return "session"
    if profile.get("aws_access_key_id"):
        return "access-key"
    return "provider-chain"


def profile_settings(name, config=None):
    config = read_config() if config is None else config
    section = "default" if name == "default" else f"profile {name}"
    stored = read_ini(aws_paths()[1])
    if section not in config and name not in stored:
        suggestion = difflib.get_close_matches(
            name,
            ["profiles", "setup", "login", "console", "status", "templates"],
            n=1,
            cutoff=0.6,
        )
        next_step = (
            f"Did you mean awsm {suggestion[0]}?"
            if suggestion
            else f"Create it: awsm setup {shlex.quote(name)} · List profiles: awsm profiles"
        )
        raise AwsmError(f"Unknown profile {name!r}.", hint=next_step)
    profile = dict(config[section]) if section in config else {}
    if name in stored:
        profile.update(dict(stored[name]))
    session = profile.get("sso_session")
    if session:
        section = f"sso-session {session}"
        if section not in config:
            raise AwsmError(f"Missing [{section}] in AWS config.")
        sso = dict(config[section])
    else:
        sso = profile
    return profile, sso


def update_section(text, section, updates):
    """Replace just one INI section; preserve unrelated sections and comments."""
    parsed = configparser.ConfigParser(interpolation=None)
    parsed.read_string(text or "")
    values = dict(parsed[section]) if section in parsed else {}
    values = {key: value for key, value in values.items() if key not in AUTH_KEYS}
    values.update(updates)
    replacement = configparser.ConfigParser(interpolation=None)
    if values:
        replacement[section] = values
    stream = io.StringIO()
    replacement.write(stream)
    block = stream.getvalue()
    pattern = re.compile(r"^\[([^\]\r\n]+)\][ \t]*(?:[#;].*)?$", re.MULTILINE)
    headers = list(pattern.finditer(text))
    for index, header in enumerate(headers):
        if header.group(1) == section:
            end = headers[index + 1].start() if index + 1 < len(headers) else len(text)
            return text[: header.start()] + block + text[end:]
    return text + ("\n" if text and not text.endswith("\n\n") else "") + block


def remove_section(text, section):
    headers = list(
        re.finditer(r"^\[([^\]\r\n]+)\][ \t]*(?:[#;].*)?$", text, re.MULTILINE)
    )
    for index, header in enumerate(headers):
        if header.group(1) == section:
            end = headers[index + 1].start() if index + 1 < len(headers) else len(text)
            return text[: header.start()] + text[end:]
    return text


def save_profile(
    name, settings, secrets, *, replace=False, session=None, delete_scope=None
):
    """Lock, back up and replace selected profile sections in standard AWS files."""
    if delete_scope:
        if not name or any(character in name for character in "\r\n\x00]"):
            raise AwsmError("Invalid profile name for deletion.")
    else:
        valid_name(name)
    if delete_scope not in (None, "both", "config"):
        raise AwsmError("Delete scope must be config or both.")
    paths = aws_paths()
    if paths[0].resolve() == paths[1].resolve():
        raise AwsmError("AWS config and credentials must use different files.")
    with ExitStack() as stack:
        for path in sorted(paths):
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if path.is_symlink():
                raise AwsmError(f"Refusing to replace symlink {path}.")
            lock_path = path.with_name(path.name + ".awsm.lock")
            fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            lock = stack.enter_context(os.fdopen(fd, "r+"))
            fcntl.flock(lock, fcntl.LOCK_EX)
        originals = [path.read_text() if path.exists() else "" for path in paths]
        configs = [read_ini(path) for path in paths]
        section = "default" if name == "default" else f"profile {name}"
        if delete_scope and section not in configs[0] and name not in configs[1]:
            raise AwsmError(f"Unknown profile {name!r}; nothing was deleted.")
        if (section in configs[0] or name in configs[1]) and not replace:
            raise AwsmError(
                f"Profile {name!r} already exists. Use --replace to change its authentication."
            )
        config_text = (
            remove_section(originals[0], section)
            if delete_scope
            else update_section(originals[0], section, settings)
        )
        if session:
            session_name, session_settings = session
            valid_name(session_name)
            session_section = f"sso-session {session_name}"
            if session_section in configs[0]:
                existing = dict(configs[0][session_section])
                if any(
                    existing.get(key) != value
                    for key, value in session_settings.items()
                ):
                    raise AwsmError(
                        "The shared SSO session has different settings. Choose a new --sso-session name."
                    )
            else:
                config_text = update_section(
                    config_text, session_section, session_settings
                )
        stored_text = (
            remove_section(originals[1], name)
            if delete_scope == "both"
            else originals[1]
            if delete_scope == "config"
            else update_section(originals[1], name, secrets)
        )
        targets = [config_text, stored_text]
        changed = [i for i in range(2) if originals[i] != targets[i]]
        backup_id = uuid.uuid4().hex
        staged = {}
        for index in changed:
            path = paths[index]
            if path.exists():
                backup = path.with_name(path.name + ".awsm-backup-" + backup_id)
                with os.fdopen(
                    os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
                ) as file:
                    file.write(originals[index])
            temporary = stack.enter_context(
                tempfile.NamedTemporaryFile(
                    mode="w", dir=path.parent, prefix=".awsm-", delete=False
                )
            )
            stack.callback(
                lambda filename=temporary.name: Path(filename).unlink(missing_ok=True)
            )
            temporary.write(targets[index])
            temporary.flush()
            os.fsync(temporary.fileno())
            staged[index] = temporary.name
        completed = []
        try:
            for index in changed:
                os.replace(staged[index], paths[index])
                completed.append(index)
        except OSError:
            for index in reversed(completed):
                backup = paths[index].with_name(
                    paths[index].name + ".awsm-backup-" + backup_id
                )
                if backup.exists():
                    os.replace(backup, paths[index])
                else:
                    paths[index].unlink(missing_ok=True)
            raise


def ask(label, value=None, *, secret=False, required=True, interactive=True):
    if value:
        result = value
    elif not interactive:
        if required:
            raise AwsmError(
                f"Missing {label}; supply its option or environment variable."
            )
        return ""
    elif secret:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                prompt = f"{label} [hidden]" if interactive_stream() else label
                result = getpass.getpass(paint(prompt, "cyan") + ": ")
            except getpass.GetPassWarning as exc:
                raise AwsmError(
                    "A private terminal is needed for secret entry. Use --from-env for automation."
                ) from exc
    else:
        print(paint(label, "cyan") + ": ", end="", file=sys.stderr, flush=True)
        result = input()
    if not result and required:
        raise AwsmError(f"{label} is required.")
    if any(character in result for character in "\r\n\x00"):
        raise AwsmError(f"{label} must be a single line.")
    return result.strip()


def setup_profile(args):
    name = valid_name(args.profile)
    prompting = not args.non_interactive
    template = args.template
    if not template:
        print("Available templates: " + ", ".join(TEMPLATES), file=sys.stderr)
        template = ask("Template", interactive=prompting)
    if template not in TEMPLATES:
        raise AwsmError(f"Unknown template {template!r}.")
    if interactive_stream():
        notice("info", f"Set up {template} profile · {name}")
        if template in ("access-key", "session"):
            print(
                "  "
                + paint(
                    "Secret inputs are hidden. Paste each value, then press Enter.",
                    "dim",
                ),
                file=sys.stderr,
            )
    # Fail before requesting credentials when replacing an existing profile wasn't requested.
    config = read_config()
    stored = read_ini(aws_paths()[1])
    section = "default" if name == "default" else f"profile {name}"
    if (section in config or name in stored) and not args.replace:
        raise AwsmError(f"Profile {name!r} already exists. Use --replace to change it.")
    region = ask(
        "AWS region (optional)", args.region, required=False, interactive=prompting
    )
    settings = {"output": "json"}
    if region:
        settings["region"] = region
    secrets = {}
    session = None

    def get(label, value=None, **kwargs):
        return ask(label, value, interactive=prompting, **kwargs)

    if template in ("access-key", "session"):
        for key, label in (
            ("aws_access_key_id", "AWS access key ID"),
            ("aws_secret_access_key", "AWS secret access key"),
        ):
            secrets[key] = get(
                label,
                os.environ.get(key.upper()) if args.from_env else None,
                secret=True,
            )
        if template == "session":
            secrets["aws_session_token"] = get(
                "AWS session token",
                os.environ.get("AWS_SESSION_TOKEN") if args.from_env else None,
                secret=True,
            )
    elif template in ("role", "mfa"):
        if template == "role" and args.credential_source:
            settings["credential_source"] = args.credential_source
        else:
            source = get("Source profile", args.source_profile)
            if source == name:
                raise AwsmError("A profile cannot use itself as its source.")
            seen = {name}
            current = source
            while current:
                if current in seen:
                    raise AwsmError("Cycle in source_profile configuration.")
                seen.add(current)
                base, _ = profile_settings(current)
                current = base.get("source_profile") or base.get("awsm_source_profile")
            settings[
                "source_profile" if template == "role" else "awsm_source_profile"
            ] = source
        mfa = get(
            "MFA device ARN (optional for role)",
            args.mfa_serial,
            required=template == "mfa",
        )
        if mfa:
            settings["mfa_serial"] = mfa
        if template == "role":
            settings["role_arn"] = get("Role ARN", args.role_arn)
            if args.external_id:
                settings["external_id"] = args.external_id
        else:
            settings["awsm_auth"] = "mfa"
            settings["credential_process"] = shlex.join(
                [
                    sys.executable,
                    str(Path(__file__).resolve()),
                    "token",
                    source,
                    "--mfa-serial",
                    mfa,
                    "--duration",
                    str(args.duration),
                ]
            )
    elif template == "sso":
        session_name = valid_name(args.sso_session or f"awsm-{name}")
        settings.update(
            {
                "sso_session": session_name,
                "sso_account_id": get("AWS account ID", args.account_id),
                "sso_role_name": get("SSO permission set", args.sso_role_name),
            }
        )
        session = (
            session_name,
            {
                "sso_start_url": get("SSO start URL", args.sso_start_url),
                "sso_region": get("SSO region", args.sso_region),
                "sso_registration_scopes": "sso:account:access",
            },
        )
        validate_https(session[1]["sso_start_url"])
        if not re.fullmatch(r"\d{12}", settings["sso_account_id"]):
            raise AwsmError("AWS account ID must have 12 digits.")
    elif template == "console-login":
        settings["awsm_auth"] = "console-login"
    elif template == "process":
        settings["credential_process"] = get(
            "Credential process command", args.credential_process
        )
    elif template == "web-identity":
        settings["role_arn"] = get("Role ARN", args.role_arn)
        settings["web_identity_token_file"] = get(
            "Web identity token file", args.token_file
        )
    elif template == "metadata":
        settings["awsm_auth"] = "metadata"
    if args.console_url:
        validate_https(args.console_url)
        settings["awsm_console_url"] = args.console_url
    save_profile(name, settings, secrets, replace=args.replace, session=session)
    if interactive(sys.stdout):
        notice(
            "success",
            f"Saved profile · {name}",
            hint=f"awsm {shlex.quote(name)}",
            stream=sys.stdout,
        )
        print(
            "  "
            + paint(
                "Standard AWS files updated; credentials were not printed.",
                "dim",
                sys.stdout,
            )
        )
    else:
        print(
            f"Configured {name!r} using {template}. Activate with: awsm {shlex.quote(name)}"
        )
    if args.login:
        login_profile(name)


def login_profile(name, *, stderr=False, visited=None):
    visited = set() if visited is None else visited
    if name in visited:
        raise AwsmError("Cycle in source_profile configuration.")
    visited.add(name)
    profile, _ = profile_settings(name)
    kind = profile_type(profile)
    if kind == "sso":
        call = ["sso", "login", "--profile", name]
    elif kind == "console-login":
        call = ["login", "--profile", name]
    elif profile.get("source_profile") or profile.get("awsm_source_profile"):
        return login_profile(
            profile.get("source_profile") or profile["awsm_source_profile"],
            stderr=stderr,
            visited=visited,
        )
    else:
        print(
            f"{name!r} uses {kind}; credentials will be resolved when activated.",
            file=sys.stderr,
        )
        return
    aws(call, stdout=sys.stderr if stderr else None)


def uses_environment_source(name):
    seen = set()
    while name:
        if name in seen:
            raise AwsmError("Cycle in source_profile configuration.")
        seen.add(name)
        profile, _ = profile_settings(name)
        if profile.get("credential_source") == "Environment":
            return True
        name = profile.get("source_profile")
    return False


def aws(args, *, capture=False, clean=True, stdout=None, input_text=None, session=None):
    env = os.environ.copy()
    if clean:
        keep_keys = "--profile" in args and uses_environment_source(
            args[args.index("--profile") + 1]
        )
        removed = ("AWS_PROFILE", "AWS_DEFAULT_PROFILE") + (
            () if keep_keys else CREDENTIAL_VARS
        )
        for name in removed:
            env.pop(name, None)
    env["AWS_PAGER"] = ""
    env["AWS_CLI_AUTO_PROMPT"] = "off"
    if session:
        env.update(
            {
                "AWS_ACCESS_KEY_ID": session["AccessKeyId"],
                "AWS_SECRET_ACCESS_KEY": session["SecretAccessKey"],
                "AWS_SESSION_TOKEN": session.get("SessionToken", ""),
            }
        )
    try:
        result = subprocess.run(
            ["aws", *args],
            env=env,
            text=True,
            stdout=subprocess.PIPE if capture else stdout,
            stderr=subprocess.PIPE if capture else None,
            input=input_text,
            check=False,
        )
    except FileNotFoundError as exc:
        raise AwsmError(
            "AWS CLI is missing. Install AWS CLI v2 and ensure aws is on PATH."
        ) from exc
    if result.returncode:
        detail = (result.stderr or "AWS CLI command failed.").strip()
        raise AwsmError(detail)
    return result.stdout if capture else None


def credentials(name, login=False):
    profile_settings(name)
    if login:
        login_profile(name, stderr=True)
    try:
        raw = aws(
            [
                "configure",
                "export-credentials",
                "--profile",
                name,
                "--format",
                "process",
            ],
            capture=True,
        )
    except AwsmError as exc:
        if any(
            word in str(exc).lower()
            for word in ("expired", "refresh failed", "sso session")
        ):
            profile, _ = profile_settings(name)
            hint = (
                f"awsm setup {shlex.quote(name)} --template session --replace"
                if profile_type(profile) == "session"
                else f"awsm {shlex.quote(name)} --login"
            )
            raise AwsmError(
                f"Sign-in or session expired for {name!r}.", hint=hint
            ) from exc
        raise AwsmError(
            str(exc),
            hint=f"awsm profiles · Sign in if needed: awsm {shlex.quote(name)} --login",
        ) from exc
    try:
        data = json.loads(raw)
        for key in ("AccessKeyId", "SecretAccessKey"):
            if (
                not isinstance(data.get(key), str)
                or not data[key]
                or "\x00" in data[key]
            ):
                raise ValueError(f"missing or invalid {key}")
        if "SessionToken" in data and (
            not isinstance(data["SessionToken"], str)
            or not data["SessionToken"]
            or "\x00" in data["SessionToken"]
        ):
            raise ValueError("invalid SessionToken")
        if data["AccessKeyId"].startswith("ASIA") and not data.get("SessionToken"):
            raise ValueError("temporary credentials require SessionToken")
        data["Version"] = 1
        if data.get("Expiration") is not None and not isinstance(
            data["Expiration"], str
        ):
            raise ValueError("invalid Expiration")
    except (ValueError, TypeError, AttributeError) as exc:
        raise AwsmError(f"AWS CLI returned invalid session credentials: {exc}") from exc
    return data


def shell_exports(name, data):
    profile, _ = profile_settings(name)
    values = {
        "AWS_ACCESS_KEY_ID": data["AccessKeyId"],
        "AWS_SECRET_ACCESS_KEY": data["SecretAccessKey"],
        "AWS_PROFILE": name,
        "AWSM_PROFILE": name,
    }
    if data.get("SessionToken"):
        values["AWS_SESSION_TOKEN"] = data["SessionToken"]
    if data.get("Expiration"):
        values["AWS_CREDENTIAL_EXPIRATION"] = data["Expiration"]
    if profile.get("region"):
        values["AWS_REGION"] = profile["region"]
        values["AWS_DEFAULT_REGION"] = profile["region"]
    # Clear stale credentials/region only after all new credentials are resolved.
    lines = ["unset " + " ".join(SESSION_VARS)]
    lines.extend(f"export {key}={shlex.quote(value)}" for key, value in values.items())
    return "\n".join(lines)


def mfa_token(args):
    profile_settings(args.profile)
    request = {"DurationSeconds": args.duration}
    if args.mfa_serial:
        request["SerialNumber"] = args.mfa_serial
        code = ask("MFA code", secret=True)
        if not re.fullmatch(r"\d{6}", code):
            raise AwsmError("MFA code must be six digits.")
        request["TokenCode"] = code
    raw = aws(
        [
            "sts",
            "get-session-token",
            "--profile",
            args.profile,
            "--cli-input-json",
            "file:///dev/stdin",
            "--output",
            "json",
        ],
        capture=True,
        input_text=json.dumps(request),
    )
    data = json.loads(raw)["Credentials"]
    result = {
        key: data[key]
        for key in ("AccessKeyId", "SecretAccessKey", "SessionToken", "Expiration")
    }
    result["Version"] = 1
    print(json.dumps(result))


def validate_https(url):
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or any(c in url for c in "\r\n\x00")
    ):
        raise AwsmError(
            "Console/portal URLs must use HTTPS without embedded credentials."
        )
    return parsed


def federated_console_url(name, destination):
    data = credentials(name)
    identity = json.loads(
        aws(
            ["sts", "get-caller-identity", "--output", "json"],
            capture=True,
            session=data,
        )
    )
    if not any(
        kind in identity.get("Arn", "")
        for kind in (":assumed-role/", ":federated-user/")
    ):
        raise AwsmError(
            "For this identity, configure a role profile or save a provider console URL with awsm setup --console-url."
        )
    if not identity["Arn"].startswith("arn:aws:"):
        raise AwsmError(
            "Automatic role federation currently supports the commercial AWS partition. Set a provider console URL for this partition."
        )
    if not data.get("SessionToken"):
        raise AwsmError(
            "Role console federation requires temporary credentials with a session token."
        )
    endpoint = "https://signin.aws.amazon.com/federation"
    payload = urlencode(
        {
            "Action": "getSigninToken",
            "Session": json.dumps(
                {
                    "sessionId": data["AccessKeyId"],
                    "sessionKey": data["SecretAccessKey"],
                    "sessionToken": data["SessionToken"],
                }
            ),
        }
    ).encode()
    try:
        with urllib.request.urlopen(
            urllib.request.Request(endpoint, data=payload), timeout=15
        ) as response:
            token = json.load(response)["SigninToken"]
    except urllib.error.HTTPError as exc:
        raise AwsmError(
            f"AWS console federation failed (HTTP {exc.code}). Use a provider console URL if this session cannot federate."
        ) from exc
    except (urllib.error.URLError, KeyError) as exc:
        raise AwsmError(
            "AWS console federation could not obtain a sign-in token."
        ) from exc
    return (
        endpoint
        + "?"
        + urlencode(
            {
                "Action": "login",
                "Issuer": "awsm",
                "Destination": destination or "https://console.aws.amazon.com/",
                "SigninToken": token,
            }
        )
    )


def console_url(name, destination=None, portal_url=None):
    profile, sso = profile_settings(name)
    if destination:
        validate_https(destination)
    if profile.get("awsm_console_url"):
        validate_https(profile["awsm_console_url"])
        return profile["awsm_console_url"]
    if profile_type(profile) != "sso":
        return federated_console_url(name, destination)
    portal = portal_url or sso.get("sso_start_url")
    if not portal:
        raise AwsmError(
            "No SSO start URL. Supply --portal-url with your AWS access portal URL."
        )
    parsed = validate_https(portal)
    if parsed.hostname == "identitycenter.amazonaws.com":
        instance = re.fullmatch(r"/(ssoins-[a-z0-9]{16})/?", parsed.path)
        region = sso.get("sso_region", "")
        if (
            not instance
            or not re.fullmatch(r"[a-z]{2}(?:-[a-z]+)+-\d+", region)
            or region.startswith("cn-")
            or parsed.port is not None
            or parsed.query
        ):
            raise AwsmError(
                "Cannot resolve this SSO issuer URL without a valid instance ID and SSO region. "
                "Supply --portal-url with the AWS access portal URL."
            )
        portal = f"https://{instance[1]}.portal.{region}.app.aws"
        parsed = validate_https(portal)
    if parsed.hostname.startswith("oidc."):
        raise AwsmError(
            "This is an SSO issuer URL. Supply --portal-url with the AWS access portal URL."
        )
    base = urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path.rstrip("/") + "/", "", "")
    )
    query = {
        "account_id": profile["sso_account_id"],
        "role_name": profile["sso_role_name"],
    }
    if destination:
        if urlsplit(destination).scheme != "https":
            raise AwsmError("Console destination must be an HTTPS URL.")
        query["destination"] = destination
    return base + "#/console?" + urlencode(query)


def shell_init():
    executable = shlex.join([sys.executable, str(Path(sys.argv[0]).resolve())])
    return """# awsm shell integration: bash and zsh
awsm() {
  local _awsm_exports
  case "${1:-}" in
    '')
      local _awsm_choice _awsm_profile _awsm_status
      _awsm_choice=$(mktemp "${TMPDIR:-/tmp}/awsm-choice.XXXXXXXX") || return $?
      if __AWSM__ menu --shell-output "$_awsm_choice"; then
        _awsm_profile=$(cat "$_awsm_choice") || { rm -f "$_awsm_choice"; return 1; }
        rm -f "$_awsm_choice"
        if [ -n "$_awsm_profile" ]; then
          _awsm_exports=$(__AWSM__ use --shell-hook "$_awsm_profile") || return $?
          eval "$_awsm_exports" || return $?
          __AWSM__ _active
        fi
      else
        _awsm_status=$?
        rm -f "$_awsm_choice"
        return "$_awsm_status"
      fi
      ;;
    use|activate)
      shift
      _awsm_exports=$(__AWSM__ use --shell-hook "$@") || return $?
      eval "$_awsm_exports" || return $?
      __AWSM__ _active
      ;;
    off|deactivate)
      shift
      _awsm_exports=$(__AWSM__ off "$@") || return $?
      eval "$_awsm_exports" || return $?
      __AWSM__ _inactive
      ;;
    --no-color)
      shift
      NO_COLOR=1 awsm "$@"
      ;;
    --color|--color=*)
      local _awsm_color
      case "$1" in
        --color=*) _awsm_color="${1#*=}"; shift ;;
        *)
          if [ "$#" -lt 2 ]; then
            __AWSM__ "$@"
            return $?
          fi
          _awsm_color="$2"
          shift 2
          ;;
      esac
      case "$_awsm_color" in
        auto|always|never) AWSM_COLOR="$_awsm_color" awsm "$@" ;;
        *) __AWSM__ --color "$_awsm_color" "$@" ;;
      esac
      ;;
    -*|menu|new|print|console|browser|delete|login|logout|profile|profiles|list|ls|status|init|setup|configure|templates|token)
      __AWSM__ "$@"
      ;;
    *)
      local _awsm_target
      case "${2:-}" in
        login|use|activate)
          _awsm_target="$1"
          local _awsm_action="$2"
          shift 2
          if [ "$_awsm_action" = login ]; then
            _awsm_exports=$(__AWSM__ use --shell-hook "$_awsm_target" --login "$@") || return $?
          else
            _awsm_exports=$(__AWSM__ use --shell-hook "$_awsm_target" "$@") || return $?
          fi
          ;;
        ''|-*)
          _awsm_exports=$(__AWSM__ use --shell-hook "$@") || return $?
          ;;
        *)
          __AWSM__ "$@"
          return $?
          ;;
      esac
      eval "$_awsm_exports" || return $?
      __AWSM__ _active
      ;;
  esac
}
""".replace("__AWSM__", executable)


def parser():
    p = argparse.ArgumentParser(
        description="Quick AWS profile setup and terminal/browser sessions.",
        epilog="Shortcuts: awsm PROFILE [login|print|browser|delete|use|status|logout]. "
        "A profile alone activates terminal credentials; PROFILE login signs in and activates.",
    )
    p.add_argument("--version", action="version", version=f"awsm {__version__}")
    p.add_argument(
        "--color",
        choices=("auto", "always", "never"),
        help="Color mode; put before the command (default: auto)",
    )
    p.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI colors (also respects NO_COLOR)",
    )
    commands = p.add_subparsers(dest="command", required=True)
    menu = commands.add_parser(
        "menu", help="Browse profiles and choose actions with the keyboard"
    )
    menu.add_argument("--shell-output", help=argparse.SUPPRESS)
    for name in ("use", "print", "login", "console", "status"):
        descriptions = {
            "use": "Activate a profile with the shell hook; otherwise print exports",
            "print": "Print shell exports or credential-process JSON",
            "login": "Sign in through SSO or AWS console login, including role sources",
            "console": "Open the profile's AWS browser console",
            "status": "Show identity without printing credentials",
        }
        cmd = commands.add_parser(
            name,
            aliases=["browser"] if name == "console" else [],
            help=descriptions[name],
        )
        cmd.add_argument(
            "profile", nargs="?", help="Defaults to AWS_PROFILE, then default"
        )
        if name in ("use", "print"):
            cmd.add_argument(
                "--login",
                action="store_true",
                help="Sign in before exporting credentials",
            )
        if name == "use":
            cmd.add_argument(
                "--shell-hook", action="store_true", help=argparse.SUPPRESS
            )
        if name == "print":
            cmd.add_argument("--format", choices=("shell", "json"), default="shell")
        if name == "status":
            cmd.add_argument(
                "--format", choices=("auto", "text", "json"), default="auto"
            )
        if name == "console":
            cmd.add_argument(
                "--url",
                action="store_true",
                help="Print the console URL instead of opening it",
            )
            cmd.add_argument(
                "--destination", help="HTTPS console page to open after SSO"
            )
            cmd.add_argument(
                "--portal-url",
                help="AWS access portal URL, if config uses an issuer URL",
            )
    delete = commands.add_parser(
        "delete",
        help="Choose whether to remove a profile from config or both AWS files",
    )
    delete.add_argument(
        "profile", help="Saved profile to remove; opens a scope selector"
    )
    profiles = commands.add_parser(
        "profiles",
        aliases=["profile", "list", "ls"],
        help="List profiles and their authentication types",
    )
    profiles.add_argument(
        "--format", choices=("auto", "table", "tsv", "json"), default="auto"
    )
    commands.add_parser("templates", help="List quick-setup profile templates")
    setup = commands.add_parser(
        "setup",
        aliases=["configure", "new"],
        help="Create or replace a profile in standard AWS files",
    )
    setup.add_argument(
        "profile",
        nargs="?",
        help="Profile name, including default; new can prompt for it",
    )
    setup.add_argument("--template", choices=tuple(TEMPLATES))
    setup.add_argument("--region")
    setup.add_argument(
        "--replace",
        action="store_true",
        help="Replace this profile's authentication, preserving other profiles",
    )
    setup.add_argument(
        "--from-env",
        action="store_true",
        help="Read key/secret/token from standard AWS environment variables",
    )
    setup.add_argument(
        "--non-interactive",
        action="store_true",
        help="Require all mandatory inputs through options/environment",
    )
    setup.add_argument(
        "--login", action="store_true", help="Sign in after saving the profile"
    )
    source = setup.add_mutually_exclusive_group()
    source.add_argument("--source-profile")
    source.add_argument(
        "--credential-source",
        choices=("Ec2InstanceMetadata", "EcsContainer", "Environment"),
    )
    setup.add_argument("--role-arn")
    setup.add_argument("--mfa-serial")
    setup.add_argument("--external-id")
    setup.add_argument("--credential-process")
    setup.add_argument("--token-file")
    setup.add_argument("--sso-session")
    setup.add_argument("--sso-start-url")
    setup.add_argument("--sso-region")
    setup.add_argument("--account-id")
    setup.add_argument("--sso-role-name")
    setup.add_argument(
        "--console-url", help="Optional HTTPS provider/console portal link"
    )
    setup.add_argument(
        "--duration",
        type=int,
        default=43200,
        help="MFA session duration in seconds (900–129600)",
    )
    token = commands.add_parser(
        "token",
        help="Get temporary IAM user credentials, with optional MFA; output JSON",
    )
    token.add_argument("profile", help="Source IAM user access-key profile")
    token.add_argument("--mfa-serial")
    token.add_argument("--duration", type=int, default=43200)
    commands.add_parser(
        "off", help="Deactivate exported credentials with the shell hook"
    )
    logout = commands.add_parser(
        "logout", help="Log out of cached SSO or console-login sessions"
    )
    logout.add_argument(
        "profile", nargs="?", help="Console-login profile; SSO logout remains global"
    )
    init = commands.add_parser("init", help="Print shell integration for evaluation")
    init.add_argument("shell", choices=("bash", "zsh"))
    return p


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    mode = None
    while argv:
        if argv[0] == "--no-color":
            mode = "never"
            argv.pop(0)
        elif argv[0] == "--color" or argv[0].startswith("--color="):
            option = argv.pop(0)
            if "=" in option:
                mode = option.split("=", 1)[1]
            elif argv:
                mode = argv.pop(0)
            else:
                parser().error("--color requires auto, always, or never")
            if mode not in ("auto", "always", "never"):
                parser().error("--color requires auto, always, or never")
        else:
            break
    token = COLOR_MODE.set(mode)
    try:
        return run(argv)
    finally:
        COLOR_MODE.reset(token)


def run(argv):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        if (
            interactive(sys.stdin)
            and interactive(sys.stdout)
            and os.environ.get("TERM") != "dumb"
        ):
            argv = ["menu"]
        else:
            welcome()
            return 0
    if argv == ["_active"]:
        active_summary()
        return 0
    if argv == ["_inactive"]:
        notice("success", "Terminal credentials cleared.")
        return 0
    known = {
        "use",
        "print",
        "console",
        "browser",
        "delete",
        "login",
        "logout",
        "profiles",
        "profile",
        "list",
        "ls",
        "status",
        "init",
        "off",
        "setup",
        "configure",
        "templates",
        "token",
        "menu",
        "new",
    }
    if argv and argv[0] in ("activate", "deactivate"):
        argv[0] = {"activate": "use", "deactivate": "off"}[argv[0]]
    if argv and not argv[0].startswith("-") and argv[0] not in known:
        if len(argv) > 1 and not argv[1].startswith("-"):
            actions = {
                "login": "use",
                "use": "use",
                "activate": "use",
                "print": "print",
                "browser": "console",
                "console": "console",
                "delete": "delete",
                "status": "status",
                "logout": "logout",
            }
            action = argv[1]
            if action not in actions:
                parser().error(
                    f"Unknown profile action {action!r}. Choose: {', '.join(actions)}"
                )
            argv = [actions[action], argv[0], *argv[2:]]
            if action == "login":
                argv.append("--login")
        else:
            argv.insert(0, "use")
    args = parser().parse_args(argv)
    name = getattr(args, "profile", None) or os.environ.get("AWS_PROFILE", "default")
    try:
        if args.command == "init":
            print(shell_init(), end="")
        elif args.command == "menu":
            if (
                interactive(sys.stdin)
                and interactive(sys.stdout)
                and os.environ.get("TERM") != "dumb"
            ):
                profile_menu(args.shell_output)
            elif args.shell_output:
                welcome()
            else:
                raise AwsmError(
                    "This menu needs an interactive terminal.", hint="awsm profiles"
                )
        elif args.command == "templates":
            if interactive(sys.stdout):
                print(paint("Profile templates", "bold", sys.stdout) + "\n")
            for key, description in TEMPLATES.items():
                print(f"{paint(key.ljust(15), 'cyan', sys.stdout)} {description}")
        elif args.command in ("setup", "configure", "new"):
            if not 900 <= args.duration <= 129600:
                raise AwsmError("Duration must be between 900 and 129600 seconds.")
            if args.command == "new":
                new_profile(args)
            elif not args.profile:
                raise AwsmError(
                    "A profile name is required.",
                    hint="awsm new or awsm setup PROFILE --template session",
                )
            else:
                setup_profile(args)
        elif args.command == "token":
            if not 900 <= args.duration <= 129600:
                raise AwsmError("Duration must be between 900 and 129600 seconds.")
            mfa_token(args)
        elif args.command == "off":
            print("unset " + " ".join(SESSION_VARS))
        elif args.command in ("profiles", "profile", "list", "ls"):
            list_profiles(args.format)
        elif args.command == "delete":
            if (
                not (interactive(sys.stdin) and interactive(sys.stdout))
                or os.environ.get("TERM") == "dumb"
            ):
                raise AwsmError(
                    "Profile deletion needs an interactive terminal to select config only or both files."
                )
            if name not in {row["name"] for row in profile_rows()}:
                raise AwsmError(f"Unknown profile {name!r}; nothing was deleted.")
            delete_menu(name, pause=False)
        elif args.command == "login":
            notice("info", f"Signing in · {name}")
            login_profile(name)
            notice(
                "success",
                f"Sign-in step complete · {name}",
                hint=f"awsm {shlex.quote(name)}",
            )
        elif args.command == "logout":
            if args.profile:
                profile, _ = profile_settings(name)
                kind = profile_type(profile)
                if kind == "console-login":
                    aws(["logout", "--profile", name])
                elif kind == "sso":
                    aws(["sso", "logout"])
                else:
                    raise AwsmError(
                        "This profile has no managed login cache. Use awsm off to clear terminal exports; saved keys are unchanged."
                    )
            else:
                aws(["sso", "logout"])
            print(
                "Requested login cache cleared (SSO logout is global). Run awsm off to clear shell credentials."
            )
        elif args.command in ("use", "print"):
            if args.command == "use":
                notice("info", f"Loading credentials · {name}")
            data = credentials(name, login=args.login)
            if args.command == "print" and args.format == "json":
                print(
                    json.dumps(
                        {
                            key: data[key]
                            for key in (
                                "Version",
                                "AccessKeyId",
                                "SecretAccessKey",
                                "SessionToken",
                                "Expiration",
                            )
                            if key in data
                        }
                    )
                )
            else:
                print(shell_exports(name, data))
            if args.command == "use" and not args.shell_hook:
                notice(
                    "warning",
                    "Exports printed; shell activation is not enabled.",
                    hint='eval "$(awsm init zsh)"  # use bash for a bash terminal',
                )
        elif args.command in ("console", "browser"):
            url = console_url(name, args.destination, args.portal_url)
            if args.url:
                print(url)
            elif not webbrowser.open(url):
                raise AwsmError(
                    f"Could not open a browser. Open this URL manually:\n{url}"
                )
            else:
                notice("success", f"Opened browser console · {name}")
        elif args.command == "status":
            explicit = args.profile is not None
            call = ["sts", "get-caller-identity", "--output", "json"]
            if explicit:
                call += ["--profile", name]
            raw = aws(call, capture=True, clean=explicit)
            identity = json.loads(raw)
            result = {
                "profile": name,
                "credential_source": "profile"
                if explicit
                else (
                    "environment"
                    if os.environ.get("AWS_ACCESS_KEY_ID")
                    else "AWS credential chain"
                ),
                "account": identity["Account"],
                "arn": identity["Arn"],
                "expiration": None
                if explicit
                else os.environ.get("AWS_CREDENTIAL_EXPIRATION"),
            }
            if args.format == "text" or (
                args.format == "auto" and interactive(sys.stdout)
            ):
                notice("success", f"AWS identity · {name}", stream=sys.stdout)
                for label, value in (
                    ("Account", result["account"]),
                    ("Identity", result["arn"]),
                    ("Source", result["credential_source"]),
                ):
                    print(
                        f"  {paint(label.ljust(9), 'dim', sys.stdout)} {paint(value, 'cyan', sys.stdout)}"
                    )
                if expiry_text(result["expiration"]):
                    print(
                        "  "
                        + paint(expiry_text(result["expiration"]), "dim", sys.stdout)
                    )
            else:
                print(json.dumps(result, indent=2))
    except (AwsmError, ValueError, KeyError, OSError, EOFError) as exc:
        notice(
            "error",
            str(exc) or "Input ended before setup was complete.",
            hint=getattr(exc, "hint", None),
        )
        return 1
    except KeyboardInterrupt:
        notice("warning", "Cancelled. Existing terminal credentials were preserved.")
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
