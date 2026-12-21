#!/usr/bin/env python3
"""Quick AWS profile setup and shell/browser sessions. Standard library only."""

import argparse
import configparser
import fcntl
import getpass
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import uuid
import warnings
import webbrowser
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import urlencode, urlsplit, urlunsplit

__version__ = "0.2.0"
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
        raise AwsmError(
            f"Unknown profile {name!r}. Run: awsm setup {shlex.quote(name)}"
        )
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


def save_profile(name, settings, secrets, *, replace=False, session=None):
    """Lock, back up and replace selected profile sections in standard AWS files."""
    valid_name(name)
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
        if (section in configs[0] or name in configs[1]) and not replace:
            raise AwsmError(
                f"Profile {name!r} already exists. Use --replace to change its authentication."
            )
        config_text = update_section(originals[0], section, settings)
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
        targets = [config_text, update_section(originals[1], name, secrets)]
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
                result = getpass.getpass(f"{label}: ")
            except getpass.GetPassWarning as exc:
                raise AwsmError(
                    "A private terminal is needed for secret entry. Use --from-env for automation."
                ) from exc
    else:
        print(f"{label}: ", end="", file=sys.stderr, flush=True)
        result = input()
    if not result and required:
        raise AwsmError(f"{label} is required.")
    if any(character in result for character in "\r\n\x00"):
        raise AwsmError(f"{label} must be a single line.")
    return result.strip()


def setup_profile(args):
    name = valid_name(args.profile)
    interactive = not args.non_interactive
    template = args.template
    if not template:
        print("Available templates: " + ", ".join(TEMPLATES), file=sys.stderr)
        template = ask("Template", interactive=interactive)
    if template not in TEMPLATES:
        raise AwsmError(f"Unknown template {template!r}.")
    # Fail before requesting credentials when replacing an existing profile wasn't requested.
    config = read_config()
    stored = read_ini(aws_paths()[1])
    section = "default" if name == "default" else f"profile {name}"
    if (section in config or name in stored) and not args.replace:
        raise AwsmError(f"Profile {name!r} already exists. Use --replace to change it.")
    region = ask(
        "AWS region (optional)", args.region, required=False, interactive=interactive
    )
    settings = {"output": "json"}
    if region:
        settings["region"] = region
    secrets = {}
    session = None

    def get(label, value=None, **kwargs):
        return ask(label, value, interactive=interactive, **kwargs)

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
        raise AwsmError(
            f"{exc}\nCheck configuration with: awsm profiles; login if needed: awsm login {shlex.quote(name)}"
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
    ''|-*|print|console|login|logout|profiles|status|init|setup|configure|templates|token)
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
        description="Quick AWS profile setup and terminal/browser sessions.",
        epilog="Shortcut: awsm PROFILE is equivalent to awsm use PROFILE.",
    )
    p.add_argument("--version", action="version", version=f"awsm {__version__}")
    commands = p.add_subparsers(dest="command", required=True)
    for name in ("use", "print", "login", "console", "status"):
        descriptions = {
            "use": "Activate a profile with the shell hook; otherwise print exports",
            "print": "Print shell exports or credential-process JSON",
            "login": "Sign in through SSO or AWS console login, including role sources",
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
    commands.add_parser("profiles", help="List profiles and their authentication types")
    commands.add_parser("templates", help="List quick-setup profile templates")
    setup = commands.add_parser(
        "setup",
        aliases=["configure"],
        help="Create or replace a profile in standard AWS files",
    )
    setup.add_argument("profile", help="Profile name, including default")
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
        "setup",
        "configure",
        "templates",
        "token",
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
        elif args.command == "templates":
            for key, description in TEMPLATES.items():
                print(f"{key:15} {description}")
        elif args.command in ("setup", "configure"):
            if not 900 <= args.duration <= 129600:
                raise AwsmError("Duration must be between 900 and 129600 seconds.")
            setup_profile(args)
        elif args.command == "token":
            if not 900 <= args.duration <= 129600:
                raise AwsmError("Duration must be between 900 and 129600 seconds.")
            mfa_token(args)
        elif args.command == "off":
            print("unset " + " ".join(SESSION_VARS))
        elif args.command == "profiles":
            config = read_config()
            names = {
                "default" if section == "default" else section[8:]
                for section in config.sections()
                if section == "default" or section.startswith("profile ")
            }
            names.update(read_ini(aws_paths()[1]).sections())
            for label in sorted(names):
                entry, _ = profile_settings(label, config)
                print(f"{label}\t{profile_type(entry)}\t{entry.get('region', '-')}")
        elif args.command == "login":
            login_profile(name)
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
    except (AwsmError, ValueError, KeyError, OSError, EOFError) as exc:
        print(f"awsm: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nawsm: cancelled", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
