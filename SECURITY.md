# Security

## Reporting vulnerabilities

Report vulnerabilities privately through the repository's **Security → Report a
vulnerability** flow if enabled. If private reporting is unavailable, open a
minimal issue asking for a private contact channel, without including exploit
details or credentials. Never attach AWS access keys, session tokens, cached
SSO files, or terminal output containing credentials to a public issue.

Version 0.5.x is the current supported release line. This is a community project
with no guaranteed response time or security support SLA.

## Credential handling

- AWS CLI v2 resolves credentials and owns its provider caches. awsm does not
  read cached SSO tokens directly. `setup` intentionally stores IAM keys or
  imported temporary credentials in the standard AWS credentials file.
- Credential export invokes AWS CLI with inherited access keys and profile
  environment variables cleared, except when a role explicitly requires
  `credential_source = Environment`. It validates the returned JSON before creating
  shell output and quotes values before the shell hook evaluates them.
- Failed exports do not replace the active shell session.
- `awsm print` deliberately discloses temporary credentials to stdout. Treat that
  output as secret and keep it out of logs, screenshots, and shell tracing.
- SSO console access uses account/permission-set shortcut links. Role and
  federated-user console access exchanges temporary credentials with the fixed
  AWS federation endpoint over HTTPS POST, then opens a sign-in URL in the
  browser. That URL is a secret. `console --url` deliberately prints it.
- Setup replaces only the selected profile's authentication and writes files
  with mode 0600. New directories use mode 0700. Existing files receive private
  `.awsm-backup-*` copies, which may contain previous keys. Backups are retained;
  manage them as credential files. Symlink targets are refused.
- Profile writes are atomic per file. Ordinary write errors roll back changes
  already committed to the other file. A process kill or system crash between
  the two file replacements may require restoring a backup. awsm's advisory locks
  coordinate its own writers; other tools might not honor those locks.
- Secret prompts require private terminal input. `setup --from-env` is available
  for automation. Keys and tokens are not accepted as CLI arguments. MFA codes
  are forwarded to AWS CLI through stdin rather than process arguments.
- `process` templates and MFA profiles use `credential_process`. That command is
  executable configuration: use only helpers you trust. Its command line is
  stored in config; never put secrets directly into a credential-process command.
- `awsm off` clears this shell's variables. `awsm logout` clears AWS CLI's cached
  SSO login sessions. Neither operation guarantees immediate revocation of
  previously issued temporary credentials or signs your browser out.

Only evaluate `awsm init` output from a checkout or installation you trust.
The interactive menu's shell handoff uses a private temporary file containing
only a profile name. The shell then obtains and quotes credentials through the
usual export path. The handoff is never evaluated as shell code. Menu deletion
requires choosing config-only or both-files scope; Cancel is the initial choice.
Removing a saved profile is a local-file operation, not AWS credential revocation.
Terminal exports remain active until overwritten, cleared, expired, or the
terminal exits. The CLI has no background refresh daemon.
