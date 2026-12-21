#!/usr/bin/env python3
"""AWS SSO sessions for your shell and browser. Python standard library only."""

import argparse
import configparser
import json
import os
import shlex
import subprocess
import sys
import webbrowser
from pathlib import Path
from urllib.parse import urlencode, urlsplit, urlunsplit

__version__ = "0.1.0"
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


def read_config():
    config = configparser.ConfigParser(interpolation=None)
    path = Path(os.environ.get("AWS_CONFIG_FILE", "~/.aws/config")).expanduser()
    try:
        config.read(path)
    except (OSError, configparser.Error) as exc:
        raise AwsmError(f"Cannot read AWS config: {exc}") from exc
    return config


def profile_settings(name, config=None):
    config = read_config() if config is None else config
    section = "default" if name == "default" else f"profile {name}"
    if section not in config:
        raise AwsmError(
            f"Unknown profile {name!r}. Run: aws configure sso --profile {shlex.quote(name)}"
        )
    profile = dict(config[section])
    session = profile.get("sso_session")
    if session:
        section = f"sso-session {session}"
        if section not in config:
            raise AwsmError(f"Missing [{section}] in AWS config.")
        sso = dict(config[section])
    else:
        sso = profile
    if not all(profile.get(k) for k in ("sso_account_id", "sso_role_name")):
        raise AwsmError(
            f"Profile {name!r} must be a direct IAM Identity Center / SSO profile."
        )
    return profile, sso


def aws(args, *, capture=False, clean=True):
    env = os.environ.copy()
    if clean:
        for name in CREDENTIAL_VARS + ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
            env.pop(name, None)
    env["AWS_PAGER"] = ""
    env["AWS_CLI_AUTO_PROMPT"] = "off"
    try:
        result = subprocess.run(
            ["aws", *args],
            env=env,
            text=True,
            stdout=subprocess.PIPE if capture else None,
            stderr=subprocess.PIPE if capture else None,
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
        # Keep stdout reserved for shell code / JSON, even if AWS prints login progress.
        try:
            result = subprocess.run(
                ["aws", "sso", "login", "--profile", name],
                stdout=sys.stderr,
                check=False,
            )
        except FileNotFoundError as exc:
            raise AwsmError("AWS CLI is missing. Install AWS CLI v2.") from exc
        if result.returncode:
            raise AwsmError(
                "SSO login failed; the current shell session was preserved."
            )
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
        raise AwsmError(f"{exc}\nSign in with: awsm login {shlex.quote(name)}") from exc
    try:
        data = json.loads(raw)
        for key in ("AccessKeyId", "SecretAccessKey", "SessionToken"):
            if (
                not isinstance(data.get(key), str)
                or not data[key]
                or "\x00" in data[key]
            ):
                raise ValueError(f"missing or invalid {key}")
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
        "AWS_SESSION_TOKEN": data["SessionToken"],
        "AWS_PROFILE": name,
        "AWSM_PROFILE": name,
    }
    if data.get("Expiration"):
        values["AWS_CREDENTIAL_EXPIRATION"] = data["Expiration"]
    if profile.get("region"):
        values["AWS_REGION"] = profile["region"]
        values["AWS_DEFAULT_REGION"] = profile["region"]
    # Clear stale credentials/region only after all new credentials are resolved.
    lines = ["unset " + " ".join(SESSION_VARS)]
    lines.extend(f"export {key}={shlex.quote(value)}" for key, value in values.items())
    return "\n".join(lines)


def console_url(name, destination=None, portal_url=None):
    profile, sso = profile_settings(name)
    portal = portal_url or sso.get("sso_start_url")
    if not portal:
        raise AwsmError(
            "No SSO start URL. Supply --portal-url with your AWS access portal URL."
        )
    parsed = urlsplit(portal)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise AwsmError(
            "The access portal must be an HTTPS URL without embedded credentials."
        )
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
    use|activate)
      shift
      _awsm_exports=$(__AWSM__ use --shell-hook "$@") || return $?
      eval "$_awsm_exports"
      ;;
    off|deactivate)
      shift
      _awsm_exports=$(__AWSM__ off "$@") || return $?
      eval "$_awsm_exports"
      ;;
    ''|-*|print|console|login|logout|profiles|status|init)
      __AWSM__ "$@"
      ;;
    *)
      _awsm_exports=$(__AWSM__ use --shell-hook "$@") || return $?
      eval "$_awsm_exports"
      ;;
  esac
}
""".replace("__AWSM__", executable)


def parser():
    p = argparse.ArgumentParser(
        description="AWS SSO sessions for your shell and browser.",
        epilog="Shortcut: awsm PROFILE is equivalent to awsm use PROFILE.",
    )
    p.add_argument("--version", action="version", version=f"awsm {__version__}")
    commands = p.add_subparsers(dest="command", required=True)
    for name in ("use", "print", "login", "console", "status"):
        descriptions = {
            "use": "Activate a profile with the shell hook; otherwise print exports",
            "print": "Print shell exports or credential-process JSON",
            "login": "Sign in to the profile's SSO session",
            "console": "Open the profile's AWS browser console",
            "status": "Show identity without printing credentials",
        }
        cmd = commands.add_parser(name, help=descriptions[name])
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
    commands.add_parser("profiles", help="List configured direct SSO profiles")
    commands.add_parser(
        "off", help="Deactivate exported credentials with the shell hook"
    )
    commands.add_parser("logout", help="Sign out of ALL cached AWS CLI SSO sessions")
    init = commands.add_parser("init", help="Print shell integration for evaluation")
    init.add_argument("shell", choices=("bash", "zsh"))
    return p


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    known = {
        "use",
        "print",
        "console",
        "login",
        "logout",
        "profiles",
        "status",
        "init",
        "off",
    }
    if argv and argv[0] in ("activate", "deactivate"):
        argv[0] = {"activate": "use", "deactivate": "off"}[argv[0]]
    if argv and not argv[0].startswith("-") and argv[0] not in known:
        argv.insert(0, "use")
    args = parser().parse_args(argv)
    name = getattr(args, "profile", None) or os.environ.get("AWS_PROFILE", "default")
    try:
        if args.command == "init":
            print(shell_init(), end="")
        elif args.command == "off":
            print("unset " + " ".join(SESSION_VARS))
        elif args.command == "profiles":
            config = read_config()
            for section in config.sections():
                if section == "default" or section.startswith("profile "):
                    entry = config[section]
                    if entry.get("sso_account_id") and entry.get("sso_role_name"):
                        label = "default" if section == "default" else section[8:]
                        print(
                            f"{label}\t{entry['sso_account_id']}\t{entry['sso_role_name']}"
                        )
        elif args.command == "login":
            profile_settings(name)
            aws(["sso", "login", "--profile", name])
        elif args.command == "logout":
            aws(["sso", "logout"])
            print(
                "All cached SSO sessions logged out. Run awsm off to clear shell credentials."
            )
        elif args.command in ("use", "print"):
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
                print(
                    'To activate in this shell, first run: eval "$(awsm init zsh)" (or bash)',
                    file=sys.stderr,
                )
        elif args.command == "console":
            url = console_url(name, args.destination, args.portal_url)
            if args.url:
                print(url)
            elif not webbrowser.open(url):
                raise AwsmError(
                    f"Could not open a browser. Open this URL manually:\n{url}"
                )
        elif args.command == "status":
            explicit = args.profile is not None
            call = ["sts", "get-caller-identity", "--output", "json"]
            if explicit:
                call += ["--profile", name]
            raw = aws(call, capture=True, clean=explicit)
            identity = json.loads(raw)
            print(
                json.dumps(
                    {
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
                    },
                    indent=2,
                )
            )
    except (AwsmError, ValueError, KeyError, OSError) as exc:
        print(f"awsm: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nawsm: cancelled", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
