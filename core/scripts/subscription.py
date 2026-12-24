#!/usr/bin/env python3
"""Sign a run's workers in with your own Claude or ChatGPT plan (AGENSH_MODEL_AUTH=subscription).

    python3 core/scripts/subscription.py login          # Claude Code: `claude setup-token`, then keep its token
    python3 core/scripts/subscription.py check          # one small request on the plan
    python3 core/scripts/subscription.py login codex    # Codex: sign in with ChatGPT in the browser
    python3 core/scripts/subscription.py check codex
    python3 core/scripts/subscription.py logout codex

`claude setup-token` is Claude Code's own way to sign in where no browser can open, such as a container: it
prints a token for a year, for this plan's use of Claude Code alone. This keeps it in a file that only you can read
(~/.config/agensh/claude-oauth-token, or --file); a run mounts the file into its own workers and nothing else. This
script does not print the token or put it on a command line, but `claude setup-token` shows it in your terminal: clear
the scrollback if others can see it. The token is for your own runs: do not share the file.

Codex's sign-in is OpenAI's own for apps on their user's machine; chatgpt_sign_in.py says what is kept and where.
"""

import argparse
import contextlib
import getpass
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'core/agent'), str(ROOT / 'core/scripts')]
from harness_config import SUBSCRIPTION_TOKEN_FILE, subscription_token  # noqa: E402
import chatgpt_sign_in as chatgpt  # noqa: E402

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
You are about to let this copy of Agensh ({chatgpt.APP_NAME}) use your ChatGPT plan.

- Your Codex workers then run on the plan unattended, all at once: N workers use it up about N times as fast.
- Within the plan's limits this costs nothing more. If you have allowed apps to use credits, and above all if you buy
  credits automatically, use beyond the limits can cost money.
- It is for your own runs only. See and limit the use at {chatgpt.USAGE_PAGE}, and end it with
  `subscription.py logout codex` or in ChatGPT's settings, under Security and login.
"""


def pasted():
    """The address the browser ended on, typed in, for a browser on another machine; None when nobody can type."""
    line = sys.stdin.readline()
    return line if line else None


def show(url):
    print(f'Continue with ChatGPT in your browser:\n\n  {url}\n\n'
          'If the browser is on another machine, it ends on a page that does not load: paste its address here.',
          flush=True)


def show_and_open(url):
    show(url)
    with open(os.devnull, 'w') as nowhere, contextlib.suppress(OSError):
        subprocess.Popen(['open' if sys.platform == 'darwin' else 'xdg-open', url], stdin=subprocess.DEVNULL,
                         stdout=nowhere, stderr=nowhere)


def codex_login(session, agreed, register, browser):
    print(NOTICE)
    if not agreed and input('Continue? [y/N] ').strip().lower() not in ('y', 'yes'):
        raise ValueError('nothing was changed')
    if register:
        session.forget()
    value = chatgpt.login(session, show_and_open if browser else show, pasted)
    print(f'Signed in as {value.get("email") or "your account"}. You are using your ChatGPT plan: {chatgpt.USAGE_PAGE}')


def codex_check(session, model):
    value = session.refresh()
    available = chatgpt.models(value)
    if model and model not in available:
        raise ValueError(f'the plan has no model {model}; it has ' + ', '.join(available))
    if not available:
        raise ValueError('the plan lists no model')
    print('Models on the plan: ' + ', '.join(available))
    chatgpt.ask(value, model or available[0])
    print(f'The plan answers ({model or available[0]}).')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    for name, text in (('login', 'sign in and check it'), ('check', 'one small request on the plan'),
                       ('logout', 'end the ChatGPT sign-in')):
        command = commands.add_parser(name, help=text)
        command.add_argument('harness', nargs='?', choices=('claude', 'codex'), default='claude',
                             help='whose plan: Claude Code\'s (the default) or Codex\'s')
        if name != 'logout':
            command.add_argument('--model', help='the model the check asks (default: haiku, or the first of the '
                                                 'ChatGPT plan)')
            command.add_argument('--file', type=Path, default=Path(SUBSCRIPTION_TOKEN_FILE),
                                 help=f'claude: the token file (default: {SUBSCRIPTION_TOKEN_FILE})')
            command.add_argument('--claude', default='claude',
                                 help='claude: the Claude Code to use (default: the one on PATH)')
        if name == 'login':
            command.add_argument('--stdin', action='store_true',
                                 help='claude: read a token you already have from standard input instead of signing in')
            command.add_argument('--yes', action='store_true', help='codex: you have read the notice and agree')
            command.add_argument('--no-browser', action='store_true', help='codex: show the address without opening it')
            command.add_argument('--register-again', action='store_true',
                                 help='codex: sign out and register anew, for another account or workspace, or when '
                                      'the old registration is stuck; the old one stays in ChatGPT\'s settings')
    args = parser.parse_args()
    try:
        if args.harness == 'codex':
            session = chatgpt.Session()
            if args.command == 'logout':
                chatgpt.logout(session)
                print('Signed out of ChatGPT.')
                return
            if args.command == 'login':
                codex_login(session, args.yes, args.register_again, not args.no_browser)
            codex_check(session, args.model)
            return
        if args.command == 'logout':
            raise ValueError(f'logout is for codex; for Claude Code, delete {SUBSCRIPTION_TOKEN_FILE}')
        path = args.file.expanduser().absolute()
        if args.command == 'login':
            login(path, args.claude, args.stdin)
        check(path, args.claude, args.model or 'haiku')
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        # A timeout names the command, which has no secret on it.
        sys.exit(f'subscription.py: {error}')


if __name__ == '__main__':
    main()
