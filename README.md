# awsm

[![CI](https://github.com/iborsuk-aim/awsm/actions/workflows/ci.yml/badge.svg)](https://github.com/iborsuk-aim/awsm/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**AWS SSO sessions for your shell and browser.** An awsume-style helper built on
AWS CLI v2 and IAM Identity Center. One Python file, no runtime dependencies.

```bash
awsm dev                  # Activate credentials in this terminal
awsm print dev            # Print export commands to copy to another terminal
awsm console dev          # Open the AWS console for this account + permission set
```

## Install

Requires Python 3.10+, AWS CLI v2 with `configure export-credentials`, and bash or
zsh on macOS/Linux. If `aws configure export-credentials help` is unavailable,
update AWS CLI v2.

Install directly from GitHub (requires Git and pipx):

```bash
pipx install 'git+https://github.com/iborsuk-aim/awsm.git'
```

Or from a checkout:

```bash
git clone https://github.com/iborsuk-aim/awsm.git
cd awsm
pipx install .
```

Or use a dedicated virtual environment:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install .
source .venv/bin/activate
```

You can also run the single script without installing the package:

```bash
python3 awsm.py --help
eval "$(python3 awsm.py init zsh)"
```

## Enable shell activation

After installation, add this line to `~/.zshrc`:

```bash
eval "$(awsm init zsh)"
```

For bash, add `eval "$(awsm init bash)"` to `~/.bashrc` (and ensure your login
shell sources it). Open a new terminal, or evaluate that line in your current one.

A child program cannot modify its parent shell. `awsm init` generates a small
function that fetches credentials and applies safely quoted exports in the current
shell. The function captures the installed script's absolute path; rerun init
after moving or reinstalling awsm. Without the function, `awsm dev` prints exports
and a setup reminder instead of changing the parent environment.

## Configure SSO once

```bash
aws configure sso --profile dev
aws configure sso --profile prod
```

Choose your organization's start URL, SSO region, account, and permission set.
Profiles can share an SSO session:

```ini
# ~/.aws/config — replace example values with your organization settings
[sso-session company]
sso_start_url = https://example.awsapps.com/start
sso_region = eu-west-1
sso_registration_scopes = sso:account:access

[profile dev]
sso_session = company
sso_account_id = 123456789012
sso_role_name = Developer
region = eu-west-1

[profile prod]
sso_session = company
sso_account_id = 210987654321
sso_role_name = ReadOnly
region = eu-west-1
```

`AWS_CONFIG_FILE` is respected. Legacy SSO profiles with inline `sso_start_url`
are also supported. This version supports direct SSO account/permission-set
profiles; IAM access-key and chained assume-role profiles are outside its scope.

## Daily workflow

```bash
awsm profiles             # List SSO profiles, account IDs, permission sets
awsm login dev            # Authenticate through your browser
awsm dev                  # Export access key, secret key, session token, region
aws sts get-caller-identity
terraform plan            # Child tools inherit the same credentials

awsm prod                 # Switch this terminal's session
awsm status               # Identify the credentials actually active in this shell
awsm status dev           # Check dev independently of this shell's credentials
awsm off                  # Clear exported AWS session/profile/region variables
```

`awsm use dev` and `awsm activate dev` are aliases for `awsm dev`.
`awsm deactivate` is an alias for `awsm off`.

To sign in and activate together:

```bash
awsm dev --login
```

New credentials are fetched before replacing the old environment. Failed
activation returns a nonzero status and preserves the current shell session.

### Print credentials

```bash
awsm print dev
awsm print dev --format json
```

The default prints exports for `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`,
`AWS_SESSION_TOKEN`, `AWS_PROFILE`, `AWSM_PROFILE`, and, when available,
`AWS_CREDENTIAL_EXPIRATION`, `AWS_REGION`, and `AWS_DEFAULT_REGION`.
It also clears stale AWS session settings before setting the new ones.
Printing does not modify the current shell. Paste the shell output into another
terminal to activate that session there. JSON follows AWS's credential-process
shape and contains the temporary access key, secret, token, and expiration.

Printed credentials are secrets: avoid sharing them or storing them in logs.
awsm does not save credential output to files. AWS CLI manages its own login cache.

### Open the browser console

```bash
awsm console dev
awsm console dev --url
awsm console dev --destination 'https://console.aws.amazon.com/s3/home'
```

The helper builds an IAM Identity Center console shortcut using the profile's
account ID and permission-set name. It opens your default browser. Browser SSO
and terminal SSO are separate sessions, so the browser may ask you to sign in.
The console action neither exports nor exchanges terminal credentials.

If your config contains an issuer URL instead of the access portal URL:

```bash
awsm console dev --portal-url 'https://example.awsapps.com/start'
```

### Expiration and logout

Exported credentials are a snapshot: they do **not** automatically refresh.
Run `awsm dev` again to refresh exports. If the SSO session itself expired, run
`awsm dev --login`. awsm intentionally does not run a background refresh daemon.

```bash
awsm logout               # Clear ALL locally cached AWS CLI SSO login sessions
awsm off                  # Also clear credentials exported in this terminal
```

`logout` is global because `aws sso logout` is global. It does not clear other
terminals, sign your browser out, or immediately revoke already issued temporary
credentials. `off` clears local variables; it does not revoke AWS credentials.

## Development

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
ruff check .
ruff format --check .
python3 -m unittest discover -s tests -v
```

Tests use synthetic configuration and mocked AWS responses. Shell integration is
exercised in actual bash and zsh when available. No AWS account or credentials
are required. CI runs the suite on macOS and Linux with Python 3.10 through 3.14,
checks lint and formatting with Ruff, checks the generated shell function with
ShellCheck, reports coverage, and builds and installs both wheel and source
distributions. Build artifacts are retained for 14 days.

See [CONTRIBUTING.md](CONTRIBUTING.md) for all checks and the release process,
[SECURITY.md](SECURITY.md) for credential handling and vulnerability reporting,
and [CHANGELOG.md](CHANGELOG.md) for release history.

## Troubleshooting

| Symptom | Action |
| --- | --- |
| `awsm dev` prints exports instead of activating | Run `eval "$(awsm init zsh)"` or the bash equivalent in the current terminal. |
| SSO session expired | Run `awsm dev --login` to sign in and activate again. |
| Tool still uses the previous account | Run `awsm status`; tools must be launched from the activated terminal. Already-running processes keep their own environment. |
| Browser asks for SSO login after terminal login | Complete browser SSO; the browser and CLI maintain separate sessions. |
| Config uses an issuer URL | Pass the actual portal URL with `awsm console dev --portal-url 'https://example.awsapps.com/start'`. |
| `export-credentials` is unrecognized | Update AWS CLI v2. |
| Profile uses access keys or `source_profile` | Use a direct SSO profile with an account ID and permission set for this version. |

`awsm status PROFILE` checks the named profile independently of currently exported
credentials. `awsm status` checks the identity active in the current terminal.
Commands accepting an optional profile default to `AWS_PROFILE`, then `default`.
If a profile name matches a subcommand, use the explicit form `awsm use PROFILE`.

## AWS references

- [Configure IAM Identity Center with AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sso.html)
- [Export credentials](https://docs.aws.amazon.com/cli/latest/reference/configure/export-credentials.html)
- [Console shortcut links](https://docs.aws.amazon.com/singlesignon/latest/userguide/createshortcutlink.html)

## License

MIT. Independent project; not affiliated with Amazon Web Services.
