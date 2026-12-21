# awsm

[![CI](https://github.com/iborsuk-aim/awsm/actions/workflows/ci.yml/badge.svg)](https://github.com/iborsuk-aim/awsm/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**Quickly configure AWS profiles and use their credentials in your terminal.**
An awsume-style helper for access keys, temporary session tokens, assume-role/MFA,
SSO, console login, external identity helpers, OIDC, and workload credentials.
One Python file; no runtime dependencies beyond AWS CLI v2.

```bash
awsm                                 # Pick a profile, then an action
awsm new                             # Pick a template and create a profile
awsm setup quick --template session   # Save access key + secret + token
awsm quick                           # Activate this terminal
awsm print quick                     # Print exports for another terminal
awsm console dev                     # Open an eligible account console
```

AWS CLI handles credential resolution. awsm provides quick setup, profile
switching, shell exports, and browser access. Provider-specific login tools are
still needed for authentication methods AWS CLI does not implement directly.

## Install or upgrade

Requires Python 3.10+, AWS CLI v2 with `configure export-credentials`, and bash or
zsh on macOS/Linux. Native console login needs AWS CLI 2.32.0+ and the AWS-side
permissions required by `aws login`.

```bash
pipx install 'git+https://github.com/iborsuk-aim/awsm.git'
```

For an existing installation:

```bash
pipx upgrade awsm-sso
```

The distribution name remains `awsm-sso` for compatibility; the command is `awsm`.
For development, clone this repository and run `pipx install .`, or use a venv:

```bash
git clone https://github.com/iborsuk-aim/awsm.git
cd awsm
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
```

You can also run `python3 awsm.py --help` without installing the package.

## Enable terminal activation

Add this line to `~/.zshrc`, then open a new terminal:

```bash
eval "$(awsm init zsh)"
```

For bash use `eval "$(awsm init bash)"` in `~/.bashrc`. To activate immediately,
evaluate the same line in the current terminal. When running from a checkout,
use `eval "$(python3 awsm.py init zsh)"` instead.

A child process cannot modify its parent shell. This generated function applies
quoted exports inside the current terminal. Without it, `awsm PROFILE` prints
exports and a setup reminder. Rerun init after moving or reinstalling awsm.

## Terminal UX

Run `awsm` without arguments to open a keyboard-driven profile table:

1. Move with **Up/Down** (or `j`/`k`), then press **Enter** to select a profile.
2. Choose **Login / activate**, **Print credentials**, **Open browser console**,
   or **Delete profile**. **Esc** or `q` goes back.
3. Press `/` to search, `n` to create a profile, or `r` to reload the AWS files.

Login signs in when the provider requires it, then closes the menu and activates
the selected profile in the calling terminal through the shell hook. Make sure
you have evaluated `awsm init` as shown above. Without the shell hook, the menu can
sign in but cannot modify its parent environment and explains how to enable it.
The temporary handoff file contains only the selected profile name, never keys
or executable shell code, and is removed by the shell function.

Print shows copyable exports, including secret values, outside the menu; press
Enter when you are ready to return. Browser opens the selected profile's eligible
console or provider portal. The list refreshes after an action.

**Delete profile** opens a scope selector with Cancel selected initially:

- **Config only** removes the profile section from config and keeps its saved
  credentials. A credentials-only profile can therefore remain in the list.
- **Config + saved credentials** removes that profile's sections from both files.

Deletion uses private backups and the same write/rollback protections as setup.
It leaves shared SSO sessions, unrelated profiles, AWS resources, and current
terminal exports untouched. Other profiles using the deleted profile as a source
may need reconfiguration. Use `awsm off` to clear active exports separately.

Run **`awsm new`** to select one of the nine authentication templates, enter a
profile name, then fill in its settings and hidden credentials. Temporary session
credentials are the first template for quick setup. You can also use
`awsm new work --region eu-west-1`, or supply `--template session` to skip the
template picker. The same standard AWS files are used. Canceling the picker does
not create a profile.

In pipes, `awsm` shows the text quick-start instead of starting an interactive
screen. Explicit `awsm menu` requires a real terminal. In an interactive terminal,
`awsm profiles` shows an aligned table with a `*` beside the selected profile.
`awsm profile`, `awsm list`, and `awsm ls` are aliases for the same list.
Selection reflects the terminal environment; it does not claim that credentials
or a cached login are valid.

Colors convey status: cyan for activity and commands, green for successful
activation, yellow for guidance, and red for errors. Auth types use distinct
colors in the table. Successful activation reports the profile, auth type,
region, presence of a session token, and expiration when available; it never
prints the actual credentials. Expired sign-in errors suggest the exact
`awsm PROFILE --login` command. Unknown profiles suggest setup or profile listing,
and common command typos get a correction hint.

```bash
awsm --color always profiles      # Force ANSI colors
awsm --no-color profiles          # Plain output
NO_COLOR=1 awsm profiles          # Standard no-color environment setting
awsm profiles --format json       # Structured profile metadata, no credentials
awsm profiles --format tsv        # Script-friendly rows
awsm profiles --format table      # Force the readable layout when piping
awsm status --format json         # Structured identity output
```

`AWSM_COLOR=auto|always|never` sets the default. Automatic mode colors only TTY
streams and respects `TERM=dumb`; `NO_COLOR` takes precedence over forced color.
Profile lists default to TSV in pipes, and identity output defaults to JSON.
Credential exports, credential-process JSON, shell initialization, and console
URLs always keep stdout free of decorative text and ANSI styling. Progress and
activation messages use stderr.

After upgrading, refresh the shell function in existing terminals:

```bash
eval "$(command awsm init zsh)"
```

## Quick profile setup

```bash
awsm templates
awsm setup dev                     # Choose a template interactively
awsm setup default --template session
```

The files used by default are:

- `~/.aws/config`: profile settings, roles, regions, SSO, provider commands.
- `~/.aws/credentials`: access keys, secrets, and imported session tokens.

`AWS_CONFIG_FILE` and `AWS_SHARED_CREDENTIALS_FILE` override those paths. Named
profiles use `[profile NAME]` in config and `[NAME]` in credentials. The default
profile uses `[default]` in both files.

| Template | What it configures |
| --- | --- |
| `session` | Temporary access key, secret, and session token |
| `access-key` | IAM access key and secret, without a session token |
| `role` | `role_arn` and a source profile or workload source; optional MFA |
| `mfa` | IAM-user `GetSessionToken` through an awsm credential process |
| `sso` | IAM Identity Center profile and a shared SSO session |
| `console-login` | Native `aws login` using browser console credentials |
| `process` | A trusted external `credential_process`, e.g. a SAML/Okta helper |
| `web-identity` | OIDC role ARN and web identity token file |
| `metadata` | AWS CLI provider chain for EC2/ECS workload credentials |

### Paste temporary credentials

```bash
awsm setup quick --template session --region eu-west-1
awsm quick
aws sts get-caller-identity
terraform plan
```

The wizard requests the access key, secret, and token using hidden terminal
input. `session` stores credentials you already obtained; it does not mint or
refresh them. To import credentials already in the terminal environment:

```bash
awsm setup quick --template session --from-env --non-interactive --region eu-west-1
```

This reads `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, and `AWS_SESSION_TOKEN`.
No secret-valued CLI flags are supported. Secrets never appear in setup output.

### IAM user keys and assume-role/MFA

```bash
awsm setup base --template access-key --region eu-west-1
awsm setup dev --template role \
  --source-profile base \
  --role-arn arn:aws:iam::123456789012:role/Developer \
  --mfa-serial arn:aws:iam::123456789012:mfa/example \
  --region eu-west-1 --non-interactive
awsm dev
```

AWS CLI performs `AssumeRole`, prompts for MFA when required, and manages its
role cache. Omit `--mfa-serial` for a role without MFA. `--external-id` is also
available. Instead of a source profile, a role can use `--credential-source`
with `Ec2InstanceMetadata`, `EcsContainer`, or `Environment`.

For temporary credentials with the IAM user's own permissions:

```bash
awsm setup secure --template mfa --source-profile base \
  --mfa-serial arn:aws:iam::123456789012:mfa/example \
  --duration 43200 --region eu-west-1 --non-interactive
awsm secure
```

The source must have long-term IAM-user keys eligible for `GetSessionToken`.
Activation prompts for an MFA code and returns temporary credentials. Generated
MFA tokens are not written to the credentials file. The profile uses an absolute
credential-process command; recreate it after moving/reinstalling awsm. Outside
an activated shell, tools invoking this provider may request MFA again when
resolving credentials. `awsm token base --mfa-serial ARN` exposes the same operation
as credential-process JSON; treat its output as secret.

### SSO

```bash
awsm setup dev --template sso
awsm dev --login
```

The wizard requests account ID, permission set, start URL, and SSO region. Use
`--sso-session company` to share a session with other profiles. A shared session
with different settings is left unchanged; choose a new session name instead.
`aws configure sso --profile dev` is also supported, as are existing legacy inline
SSO configurations.

### Console login and external providers

```bash
awsm setup browser --template console-login --region eu-west-1 --login
awsm browser

awsm setup company --template process \
  --credential-process 'trusted-helper credential-process' \
  --console-url 'https://example.com/aws-portal' \
  --region eu-west-1 --non-interactive
awsm company
```

Install/configure the external helper separately and use its documented
credential-process command. SAML, Okta, and other IdP-specific flows are delegated
to that helper. The command is saved as executable configuration, not run during
setup. `awsm login PROFILE` uses `aws sso login` for SSO or `aws login` for console
login; it follows role source profiles when needed. Other providers authenticate
when AWS CLI resolves their credentials.

For OIDC use `--template web-identity --role-arn ARN --token-file /path/to/token`.
For EC2/ECS automatic credentials use `--template metadata` on the workload where
AWS CLI can access metadata. These templates do not provision AWS identities,
trust policies, or infrastructure.

### Updating an existing profile

```bash
awsm setup quick --template session --replace
```

`--replace` changes the selected profile's authentication, removing stale auth
fields from both files while keeping unrelated settings and profiles. Unrelated
sections are preserved; comments/formatting inside a rewritten section may change.
Existing files receive private `.awsm-backup-*` copies. Files are written with
mode 0600; newly created directories use 0700. Backups can contain old credentials
and are retained until you remove them. Writes are atomic per file and roll back
ordinary errors; consult [SECURITY.md](SECURITY.md) for crash/concurrency limits.

`setup` saves a profile; it does not activate the current terminal. Run
`awsm PROFILE` afterward. `awsm configure` is an alias for `awsm setup`.

## Profile-first actions

```bash
awsm quick                   # Activate credentials in this terminal
awsm quick login             # Sign in if needed, then activate this terminal
awsm quick print             # Print shell exports without changing this terminal
awsm quick print --format json
awsm quick browser           # Open the browser console
awsm quick browser --url      # Print the console URL
awsm quick delete            # Choose config only, both AWS files, or Cancel
awsm quick status            # Inspect the profile's AWS identity
```

Refresh the shell function after upgrading: `eval "$(command awsm init zsh)"`
(use `bash` for bash). Terminal activation requires this shell integration.
`awsm PROFILE login` activates after authentication; `awsm login PROFILE` only
performs authentication. Browser, print, and delete never activate credentials.
Deletion requires an interactive terminal and defaults to Cancel.
Command-first forms still work. For profiles named like commands, use explicit
forms such as `awsm use login`, `awsm print login`, or `awsm delete login`.

## Daily commands

```bash
awsm profiles           # All configured profiles, authentication types, regions
awsm dev                # Activate credentials for this terminal
awsm use dev            # Equivalent explicit form; also useful for reserved names
awsm status             # Inspect the identity actually active in this terminal
awsm status prod        # Inspect prod independently of current exports
awsm print dev          # Print shell exports without activating
awsm print dev --format json
awsm console dev
awsm off                # Clear this terminal's AWS exports
```

Activation exports the access key and secret, plus the session token and expiration
when supplied by the provider. It clears a stale token when switching to long-term
keys. Profile region settings replace previous AWS region exports. Child tools
such as Terraform inherit the credentials. Already-running processes keep their
own environment.

`activate` aliases `use`; `deactivate` aliases `off`. Commands with an optional
profile use `AWS_PROFILE`, then `default`. `awsm status` uses the current credential
chain rather than silently selecting another identity.

Exports are a snapshot and do **not** refresh in the background. Run `awsm dev`
again when they expire; use `awsm dev --login` if SSO/console login expired. Pasted
session credentials must be replaced with freshly issued credentials. Failed
activation preserves the previous terminal session.

## Browser console access

```bash
awsm console dev
awsm console dev --url
awsm console dev --destination 'https://console.aws.amazon.com/s3/home'
```

- SSO profiles use access-portal shortcuts for the account and permission set.
- Eligible assumed-role/federated-user credentials use AWS console federation in
  the commercial AWS partition. Temporary credentials are exchanged over HTTPS;
  only the resulting sign-in URL is opened in the browser.
- Any profile can save an explicit HTTPS provider portal using setup's
  `--console-url`. That link is opened directly and takes precedence over
  `--destination`; it does not transfer terminal credentials into a browser login.

Plain IAM-user keys, `GetSessionToken` credentials, arbitrary native-login
identities, and other AWS partitions may need a role profile or an explicit
provider portal URL. AWS federation can reject ineligible credential sessions.
A sign-in URL from federation is a secret, including when printed with `--url`.
Browser and terminal sessions are separate and may require separate sign-in.

Identity Center issuer URLs (`https://identitycenter.amazonaws.com/ssoins-…`)
are automatically mapped to the regional access portal using `sso_region`.
This works in the interactive browser action and `awsm console` without changing
`sso_start_url` or your CLI login configuration. See the
[AWS shortcut URL format](https://docs.aws.amazon.com/singlesignon/latest/userguide/createshortcutlink.html).

For other issuer formats or a custom portal, pass the actual access portal URL:

```bash
awsm console dev --portal-url 'https://example.awsapps.com/start'
```

## Logout

```bash
awsm off                # Clear current terminal exports
awsm logout             # Clear ALL AWS CLI SSO login sessions
awsm logout browser     # Native logout for a console-login profile
```

SSO logout is global even when given an SSO profile. Logout does not clear saved
keys, other terminals, or browser cookies, and does not guarantee immediate
revocation of issued credentials. Profiles without a managed login cache use
`off` to leave the current terminal session.

## Troubleshooting

| Symptom | Action |
| --- | --- |
| Profile already exists | Use `--replace` when you intend to change its authentication. |
| `awsm dev` prints exports | Enable the shell hook with `eval "$(awsm init zsh)"`. |
| Temporary credentials expired | Obtain new tokens or rerun the provider; then reactivate. |
| SSO/console login expired | Run `awsm dev --login`. |
| Wrong account in a child tool | Check `awsm status` and launch the tool from the activated terminal. |
| Private secret entry unavailable | Run setup in an interactive terminal or use `--from-env --non-interactive`. |
| `export-credentials` or `login` missing | Update AWS CLI v2. |
| Console federation refused | Use an eligible role profile or configure the provider's console URL. |

## Development and CI

```bash
python -m pip install -e '.[dev]'
ruff check .
ruff format --check .
python -m coverage run -m unittest discover -s tests -v
python -m coverage report
python -m build
python -m twine check dist/*
```

Tests use synthetic configs, keys, tokens, and mocked AWS responses. Real bash/zsh
integration tests run without touching your AWS files. CI checks Python 3.10–3.14
on Linux/macOS, lint/formatting, ShellCheck, coverage reporting, and wheel/source
builds and installs. Artifacts are retained for 14 days. There is no automatic
PyPI publication or cloud deployment.

See [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md), and
[CHANGELOG.md](CHANGELOG.md).

## AWS references

- [Configuration and credential files](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-files.html)
- [Export credentials](https://docs.aws.amazon.com/cli/latest/reference/configure/export-credentials.html)
- [Console login](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sign-in.html)
- [Console shortcut links](https://docs.aws.amazon.com/singlesignon/latest/userguide/createshortcutlink.html)
- [Custom console federation](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_providers_enable-console-custom-url.html)

MIT. Independent project; not affiliated with Amazon Web Services.
