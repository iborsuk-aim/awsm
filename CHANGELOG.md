# Changelog

## 0.5.0 — 2026-12-21

- Add profile-first actions: `awsm PROFILE login|print|browser|delete|use|status|logout`.
- Make profile-first login sign in and activate the calling shell; preserve the
  authentication-only command-first login behavior.
- Add `browser` as a console alias and expose scoped deletion directly in the CLI.
- Preserve shell credentials when running print, browser, delete, and status.

## 0.4.1 — 2026-12-21

- Fix browser access for Identity Center issuer URLs by deriving the regional
  access portal from the instance ID and SSO region, preserving CLI configuration.
- Reject incomplete issuer configuration with an actionable portal override hint.

## 0.4.0 — 2026-12-21

- Open a keyboard-driven profile table when running `awsm` interactively.
- Add searchable profile/action/template pickers with arrow keys, Enter, Esc,
  new-profile and refresh shortcuts, paging, and terminal-resize handling.
- Add login/activation, credential printing, browser access, and profile deletion
  actions for a selected profile.
- Let deletion remove config only, or config plus saved credentials; keep backups,
  shared SSO sessions, and unrelated profiles.
- Add `awsm new` with a selectable authentication template and hidden inputs.
- Transfer only the selected profile name to the shell hook for activation.
- Keep noninteractive commands and machine-readable output available.

## 0.3.0 — 2026-12-21

- Add automatic terminal colors, explicit color controls, and `NO_COLOR` support.
- Show a readable profile table with the selected profile marked, while keeping
  TSV/JSON output available for scripts.
- Add `profile`, `list`, and `ls` aliases and a no-argument quick-start screen.
- Confirm shell activation and deactivation with credential-free status messages.
- Add concise expired-login errors, next-step hints, and command typo suggestions.
- Label hidden secret prompts and improve setup completion and identity output.
- Keep credential exports, process JSON, shell initialization, and console URLs
  free of decorative stdout output, even when colors are forced.

## 0.2.0 — 2026-12-21

- Generalize activation to AWS CLI credential providers, including long-term keys
  without session tokens and profiles defined only in the credentials file.
- Add interactive `setup`/`configure` and nine quick profile templates.
- Write standard AWS config and credential files with private permissions,
  backups, profile-specific replacement, file locking, and error rollback.
- Add session-token import from environment and MFA `GetSessionToken` profiles.
- Dispatch browser login for SSO and native AWS CLI console-login profiles.
- Open role/federated-user consoles through AWS federation and support explicit
  provider portal URLs.
- Expand tests for persistence, provider switching, MFA, and credential handling.

## 0.1.0 — 2026-12-21

Initial public version.

- Activate SSO profile credentials in bash and zsh with `awsm PROFILE`.
- Print safely quoted shell exports or credential-process JSON.
- Open profile-specific AWS console shortcuts with optional destinations.
- List profiles, sign in, inspect active identity, clear exports, and sign out.
- Support shared SSO sessions, legacy inline SSO settings, and `AWS_CONFIG_FILE`.
- Preserve the current shell environment when credential export fails.
- Include real-shell integration tests and CI for lint, formatting, shell checks,
  package builds, and tests on Python 3.10–3.14 across Linux and macOS.
