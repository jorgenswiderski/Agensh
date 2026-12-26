#!/usr/bin/env python3
"""Sign a run's workers in with your own Claude or ChatGPT plan (AGENSH_MODEL_AUTH=subscription).

    python3 core/scripts/subscription.py login          # Claude Code: `claude setup-token`, then keep its token
    python3 core/scripts/subscription.py check          # one small request on the plan
    python3 core/scripts/subscription.py login codex --workers 2    # Codex: one `codex login` for each worker
    python3 core/scripts/subscription.py check codex
    python3 core/scripts/subscription.py logout codex

`claude setup-token` is Claude Code's own way to sign in where no browser can open, such as a container: it
prints a token for a year, for this plan's use of Claude Code alone. This keeps it in a file that only you can read
(~/.config/agensh/claude-oauth-token, or --file); a run mounts the file into its own workers and nothing else. This
script does not print the token or put it on a command line, but `claude setup-token` shows it in your terminal: clear
the scrollback if others can see it. The token is for your own runs: do not share the file.

Codex has no such token. Each worker gets a login of its own, made by your own `codex login` and kept apart from the one
you use yourself: codex_logins.py says where and why.
"""

import argparse
import getpass
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'core/agent'), str(ROOT / 'core/scripts')]
from harness_config import CODEX_LOGINS, SUBSCRIPTION_TOKEN_FILE, subscription_token  # noqa: E402
import codex_logins  # noqa: E402

# What would sign the CLI in some other way, or send its requests elsewhere, if a shell holds it.
OTHER_ACCESS = ('ANTHROPIC_', 'CLAUDE_', 'CLAUDECODE')
CHECK_SECONDS = 180


def clean_environment(**extra):
    return {key: value for key, value in os.environ.items() if not key.startswith(OTHER_ACCESS)} | extra


def save(path, token):
    """Keep the token at `path`, readable by its owner alone from the first byte on; what is not a token of
    `claude setup-token` is refused and leaves the file that is there as it is."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + '.', dir=path.parent)  # mode 600
    try:
        with os.fdopen(descriptor, 'w') as stream:
            stream.write(token.strip() + '\n')
        try:
            subscription_token(temporary)
        except ValueError:
            raise ValueError('that is not a token of `claude setup-token` (sk-ant-oat...); nothing was saved') from None
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def login(path, claude, stdin):
    if stdin:
        token = sys.stdin.read()
    else:
        if subprocess.run([claude, 'setup-token'], env=clean_environment()).returncode:
            raise ValueError('`claude setup-token` did not finish')
        token = getpass.getpass('Paste the token it printed, in one line (it is not shown): ')
    save(path, token)
    print(f'Saved to {path}')


def check(path, claude, model):
    """Ask the plan for one word, through the user's own CLI with nothing of its usual configuration."""
    token = subscription_token(path)
    with tempfile.TemporaryDirectory(prefix='agensh-subscription-') as directory:
        done = subprocess.run(
            [claude, '--print', '--model', model, '--output-format', 'json', '--tools', '', '--strict-mcp-config',
             '--no-session-persistence'],
            input='Reply with the word ready.', text=True, capture_output=True, timeout=CHECK_SECONDS, cwd=directory,
            env=clean_environment(CLAUDE_CONFIG_DIR=directory, CLAUDE_CODE_OAUTH_TOKEN=token,
                                  CLAUDE_CODE_ENTRYPOINT='agensh', CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1'))
    try:
        answer = json.loads(done.stdout)
    except ValueError:
        answer = {}
    if done.returncode or not isinstance(answer, dict) or answer.get('is_error', True):
        said = str(isinstance(answer, dict) and answer.get('result') or done.stderr or done.stdout)
        raise ValueError('the plan did not answer: ' + said.replace(token, '<token>').strip()[-500:])
    print(f'The subscription answers ({model}).')


NOTICE = f"""\
You are about to sign Codex in to your ChatGPT account once for each worker that lacks a login.

- The workers then use your plan unattended, all at once: N workers use it up about N times as fast. Beyond the plan's
  limits, credits you have bought, or buy automatically, are used up too: that costs money.
- Whatever a worker runs can read its login, as with any Codex of yours, and a login can do more on your account than
  ask a model. By default a worker reaches OpenAI's servers alone, and Agensh saves no login with a run's files.
- The logins stay in {CODEX_LOGINS}, for you alone to read. Do not share or copy them. `subscription.py logout codex`
  ends them. For automation in general OpenAI recommends an API key.
"""


def codex_login(codex, workers, device, agreed, model):
    print(NOTICE, flush=True)
    if not agreed and input('Continue? [y/N] ').strip().lower() not in ('y', 'yes'):
        raise ValueError('nothing was changed')
    for number in range(1, workers + 1):
        directory = codex_logins.home(number)
        if not codex_logins.valid(directory):
            print(f'\nCodex login {number} of {workers}:', flush=True)
            codex_logins.login(codex, directory, device)
        codex_logins.check(codex, directory, model)
        print(f'Codex login {number} answers.', flush=True)


def codex_check(codex, model):
    directories = codex_logins.ready()
    if not directories:
        raise ValueError('there is no Codex login: subscription.py login codex --workers <n> makes them')
    for directory in directories:
        codex_logins.check(codex, directory, model)
        print(f'Codex login {directory.name} answers.', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    for name, text in (('login', 'sign in and check it'), ('check', 'one small request on the plan'),
                       ('logout', "end Codex's logins")):
        command = commands.add_parser(name, help=text)
        command.add_argument('harness', nargs='?', choices=('claude', 'codex'), default='claude',
                             help="whose plan: Claude Code's (the default) or Codex's")
        command.add_argument('--codex', default='codex', help='codex: the Codex to use (default: the one on PATH)')
        if name == 'logout':
            continue
        command.add_argument('--model', help="the model the check asks (default: haiku, or Codex's own default)")
        command.add_argument('--file', type=Path, default=Path(SUBSCRIPTION_TOKEN_FILE),
                             help=f'claude: the token file (default: {SUBSCRIPTION_TOKEN_FILE})')
        command.add_argument('--claude', default='claude',
                             help='claude: the Claude Code to use (default: the one on PATH)')
        if name == 'login':
            command.add_argument('--stdin', action='store_true',
                                 help='claude: read a token you already have from standard input instead of signing in')
            command.add_argument('--workers', type=int, default=2,
                                 help='codex: how many logins there should be, one for each worker (default: 2)')
            command.add_argument('--device-auth', action='store_true',
                                 help='codex: sign in with a code, where this machine has no browser')
            command.add_argument('--yes', action='store_true', help='codex: you have read the notice and agree')
    args = parser.parse_args()
    try:
        if args.harness == 'codex':
            if args.command == 'login':
                codex_login(args.codex, args.workers, args.device_auth, args.yes, args.model)
            elif args.command == 'check':
                codex_check(args.codex, args.model)
            else:
                for directory in codex_logins.ready():
                    codex_logins.logout(args.codex, directory)
                    print(f'Codex login {directory.name} ended.')
            return
        if args.command == 'logout':
            raise ValueError(f'logout is for codex; for Claude Code, delete {SUBSCRIPTION_TOKEN_FILE}')
        path = args.file.expanduser().absolute()
        if args.command == 'login':
            login(path, args.claude, args.stdin)
        check(path, args.claude, args.model or 'haiku')
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        # A timeout names the command, which has no secret on it.
        said = str(error)
        program = args.codex if args.harness == 'codex' else getattr(args, 'claude', None)
        if isinstance(error, FileNotFoundError) and error.filename and error.filename == program:
            said = f'{program} is not installed here, or not on PATH.'
            if args.harness == 'claude' and getattr(args, 'stdin', False):
                # With --stdin the check is the first to need Claude Code.
                said += ' The token is saved, but was not checked.'
        sys.exit(f'subscription.py: {said}')


if __name__ == '__main__':
    main()
