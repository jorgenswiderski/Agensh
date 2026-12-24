#!/usr/bin/env python3
"""Codex's own ChatGPT logins for a team on its owner's plan. A module of subscription.py and of a task's runner.

OpenAI's rule for Codex where no browser can open: one login for one Codex at a time
(https://learn.chatgpt.com/docs/auth/ci-cd-auth.md), because Codex renews its login and thereby ends the one before. So
every worker has its own: ~/.config/agensh/codex/<n> is a CODEX_HOME in which `codex login` ran, with the login in its
auth.json. A run takes as many as it has workers, and what a worker's Codex renews is put back
(core/agent/harness_config.py). Agensh never uses a login itself, and never prints one.
"""

import contextlib
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'core/agent'))
from harness_config import CODEX_LOGINS, codex_login  # noqa: E402

# What would sign the CLI in some other way, or send its requests elsewhere, if a shell holds it.
OTHER_ACCESS = ('OPENAI_', 'CODEX_')
CONFIG = 'cli_auth_credentials_store = "file"\nforced_login_method = "chatgpt"\n'
ANSWER_SECONDS = 180


def home(number):
    """The directory of a login that there is or will be."""
    root = Path(CODEX_LOGINS).expanduser()
    root.parent.mkdir(parents=True, exist_ok=True)
    for directory in (root, root / str(number)):
        directory.mkdir(exist_ok=True, mode=0o700)
        if directory.stat().st_mode & 0o077:
            raise ValueError(f'{directory} must be private to its owner (mode 700)')
    return directory


def valid(directory):
    try:
        codex_login(directory)
        return True
    except (OSError, ValueError):
        return False


def ready():
    """The directories of the logins there are, in their order."""
    root = Path(CODEX_LOGINS).expanduser()
    numbers = sorted(int(path.name) for path in root.iterdir() if path.name.isdigit()) if root.is_dir() else []
    return [root / str(number) for number in numbers if valid(root / str(number))]


class Taken:
    """Logins that nobody else uses until release()."""

    def __init__(self):
        self.paths, self.locks = [], []

    def add(self, path):
        """Whether it was free."""
        descriptor = os.open(path / 'agensh.lock', os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(descriptor)
            return False
        self.paths.append(path)
        self.locks.append(descriptor)
        return True

    def release(self):
        while self.locks:
            os.close(self.locks.pop())


def take(count):
    taken = Taken()
    for path in ready():
        if len(taken.paths) < count:
            taken.add(path)
    if len(taken.paths) < count:
        taken.release()
        raise ValueError(f'{count} Codex logins are needed, and {len(taken.paths)} are free: '
                         f'core/scripts/subscription.py login codex --workers <n> makes more')
    return taken


@contextlib.contextmanager
def alone(directory):
    taken = Taken()
    if not taken.add(directory):
        raise ValueError(f'Codex login {directory.name} is in use by a run')
    try:
        yield
    finally:
        taken.release()


def run(codex, directory, *arguments, **options):
    """The owner's own Codex, with one of the logins as its home."""
    environment = {key: value for key, value in os.environ.items() if not key.startswith(OTHER_ACCESS)}
    return subprocess.run([codex, *arguments], env=environment | dict(CODEX_HOME=str(directory)), **options)


def login(codex, directory, device=False):
    """Sign in with `codex login`, which asks in the browser, or, with `device`, for a code on another machine."""
    with alone(directory):
        (directory / 'config.toml').write_text(CONFIG)
        if run(codex, directory, 'login', *(['--device-auth'] if device else [])).returncode or not valid(directory):
            raise ValueError(f'Codex login {directory.name} was not completed')


def check(codex, directory, model=None):
    """Ask the plan for one word with this login. Codex renews the login if it is time to."""
    with alone(directory), tempfile.TemporaryDirectory(prefix='agensh-codex-') as workspace:
        done = run(codex, directory, 'exec', '--json', '--ephemeral', '--skip-git-repo-check', '--sandbox', 'read-only',
                   *(['--model', model] if model else []), 'Reply with the word ready.', cwd=workspace, text=True,
                   stdin=subprocess.DEVNULL, capture_output=True, timeout=ANSWER_SECONDS)
    problem = ''
    for line in done.stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get('type') == 'turn.completed':
            return
        if event.get('type') in ('turn.failed', 'error'):
            problem = str((event.get('error') or {}).get('message') or event.get('message') or problem)
    problem = (problem or done.stderr.strip() or 'Codex said nothing')[-500:]
    raise ValueError(f'Codex login {directory.name} got no answer: {problem}\nIf the login itself has ended, delete '
                     f'{directory}/auth.json and run `subscription.py login codex --workers {directory.name}`')


def logout(codex, directory):
    with alone(directory):
        run(codex, directory, 'logout', capture_output=True)
        if valid(directory):
            raise ValueError(f'Codex login {directory.name} is still there; try again')
