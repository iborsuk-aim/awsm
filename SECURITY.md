# Security

## Reporting vulnerabilities

Report vulnerabilities privately through the repository's **Security → Report a
vulnerability** flow if enabled. If private reporting is unavailable, open a
minimal issue asking for a private contact channel, without including exploit
details or credentials. Never attach AWS access keys, session tokens, cached
SSO files, or terminal output containing credentials to a public issue.

Version 0.1.x is the current supported release line. This is a community project
with no guaranteed response time or security support SLA.

## Credential handling

- AWS CLI v2 performs authentication and owns its credential cache. awsm does
  not store a separate credential database or read cached SSO tokens directly.
- Credential export invokes AWS CLI with inherited access keys and profile
  environment variables cleared. It validates the returned JSON before creating
  shell output and quotes values before the shell hook evaluates them.
- Failed exports do not replace the active shell session.
- `awsm print` deliberately discloses temporary credentials to stdout. Treat that
  output as secret and keep it out of logs, screenshots, and shell tracing.
- The console action uses account/permission-set shortcut links. It does not
  send terminal access keys or session tokens to your browser.
- `awsm off` clears this shell's variables. `awsm logout` clears AWS CLI's cached
  SSO login sessions. Neither operation guarantees immediate revocation of
  previously issued temporary credentials or signs your browser out.

Only evaluate `awsm init` output from a checkout or installation you trust.
Terminal exports remain active until overwritten, cleared, expired, or the
terminal exits. The CLI has no background refresh daemon.
