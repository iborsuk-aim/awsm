# Contributing

## Local setup

Python 3.10+ and bash are required. Install zsh to run both shell integration
variants. The tests use synthetic data and need no AWS account or AWS login.

```bash
git clone https://github.com/iborsuk-aim/awsm.git
cd awsm
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

## Checks

```bash
ruff check .
ruff format --check .
python -m coverage run -m unittest discover -s tests -v
python -m coverage report
python -m build
python -m twine check dist/*
```

Apply automatic style fixes with `ruff check --fix .` and `ruff format .`.
If ShellCheck is installed:

```bash
python awsm.py init bash > /tmp/awsm-init.bash
shellcheck --shell=bash /tmp/awsm-init.bash
```

## Pull requests

Describe the behavior change and how you verified it. Add regression tests for
changes to credential handling, shell activation, config parsing, and console
links, as well as profile setup, auth replacement, backups, and rollback.
Keep the CLI runtime within Python's standard library. Do not introduce
tests that require a live AWS account or read a developer's real AWS config.

Shell output is an interface: stdout for `print`, `use`, `off`, and `init` must
contain only the requested machine-readable content. Diagnostics and login
progress belong on stderr. Failed activation must preserve the previous shell
environment. Quote every generated shell value; never evaluate AWS CLI output
as code without parsing and rebuilding it first.

Setup tests must override both `AWS_CONFIG_FILE` and
`AWS_SHARED_CREDENTIALS_FILE`, as well as `HOME`, to a temporary directory.
Use synthetic keys and tokens. Keep secret fields out of CLI arguments, config
parse errors, and setup output. Credential-process JSON must remain compatible
with AWS CLI/SDK consumers. New providers should normally delegate resolution to
AWS CLI rather than implementing their own credential store.

CI runs Ruff, shell lint, package validation, and the test suite on Linux/macOS
with Python 3.10 through 3.14. Coverage is reported for review; there is currently
no minimum coverage gate. Dependencies and Actions receive monthly Dependabot
update checks.

## Releases

1. Update `awsm.__version__`, `pyproject.toml`, and `CHANGELOG.md` together.
2. Run every local check and confirm CI passes.
3. Create a Git tag and GitHub release with the changelog and CI-built artifacts.

There is no automatic PyPI publication or cloud deployment workflow.
