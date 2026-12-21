# Changelog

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
