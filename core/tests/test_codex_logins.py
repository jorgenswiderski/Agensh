"""Codex workers on their owner's ChatGPT plan: one login for each, who can read it, what becomes of a renewed one, and
what a worker does at the plan's limit.

    python3 -m unittest discover -s core/tests
"""

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import tomllib
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'core/agent'), str(ROOT / 'core/scripts')]
import codex_logins  # noqa: E402
import harness_config  # noqa: E402
import subscription  # noqa: E402
from tasks.deepswe.scripts import util as deepswe  # noqa: E402

GATEWAY = dict(ANTHROPIC_BASE_URL='http://egress-proxy:4180', CODEX_PROVIDER_API_KEY='local-proxy-team-worker1')


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


codex_config = load('codex_config', 'core/agent/codex/config.py')
codex_acp = load('codex_acp', 'core/agent/codex/acp.py')


def value(number=1, refreshed='2026-12-01T00:00:00Z', account='account', **changes):
    """What `codex login` keeps, with a made-up login of the given number."""
    tokens = {name: f'{name}-{number}' for name in ('id_token', 'access_token', 'refresh_token')}
    return dict(auth_mode='chatgpt', tokens=tokens | dict(account_id=account), last_refresh=refreshed) | changes


def keep(directory, content):
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / 'auth.json'
    path.unlink(missing_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    path.chmod(0o600)
    return path


class Case(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.logins = self.directory / '.config/agensh/codex'
        self.environment()

    def environment(self, **values):
        base = dict(PATH=os.environ['PATH'], HOME=str(self.directory), CODEX_HOME=str(self.directory / 'home/.codex'),
                    AGENT_HARNESS='codex', HARNESS_VERSION='0.174.0', LLM_MODEL='gpt-6.2-sol')
        patch = mock.patch.dict(os.environ, base | values, clear=True)
        patch.start()
        self.addCleanup(patch.stop)

    def host(self, *numbers):
        for number in numbers:
            keep(self.logins / str(number), value(number))
        self.logins.chmod(0o700)


class Login(Case):
    def refused(self, reason):
        with self.assertRaisesRegex(ValueError, reason) as caught:
            harness_config.codex_login(self.directory)
        self.assertNotIn('token-1', str(caught.exception))

    def test_only_a_private_file_with_a_chatgpt_login_is_read(self):
        self.refused('missing')
        path = keep(self.directory, value())
        self.assertEqual(harness_config.codex_login(self.directory), (value(), path.read_text()))
        path.chmod(0o640)
        self.refused('mode 600')

    def test_what_is_not_a_login_is_refused_and_not_quoted(self):
        for content in (value(auth_mode='apikey'), value(tokens=dict(id_token='id_token-1')), value(tokens=None),
                        value(tokens=value()['tokens'] | dict(refresh_token='')), ['refresh_token-1'],
                        '{"refresh_token-1', '[' * 200000):
            with self.subTest(str(content)[:80]):
                keep(self.directory, content)
                self.refused('does not hold a ChatGPT login')

    def test_what_a_worker_may_put_in_its_place_is_not_followed(self):
        path = keep(self.directory / 'other', value())
        (self.directory / 'auth.json').symlink_to(path)
        with self.assertRaises(OSError):
            harness_config.codex_login(self.directory)
        (self.directory / 'auth.json').unlink()
        os.mkfifo(self.directory / 'auth.json', 0o600)  # opened as a file, this would wait for a writer
        self.refused('must be a file')


class Worker(Case):
    def setUp(self):
        super().setUp()
        self.mounted, self.copy = self.directory / 'mounted', self.directory / 'copy'
        for name, path in (('CODEX_LOGIN', self.mounted), ('CODEX_LOGIN_COPY', self.copy)):
            patch = mock.patch.object(harness_config, name, path)
            patch.start()
            self.addCleanup(patch.stop)
        keep(self.mounted, value())

    def read(self, directory):
        return json.loads((directory / 'auth.json').read_text())

    def configured(self, **environ):
        self.environment(**environ)
        codex_config.configure()
        return tomllib.loads((self.directory / 'home/.codex/config.toml').read_text())

    def test_codex_finds_a_copy_that_is_not_in_its_home(self):
        self.configured(AGENSH_MODEL_AUTH='subscription')
        link = self.directory / 'home/.codex/auth.json'
        self.assertEqual(os.readlink(link), str(self.copy / 'auth.json'))
        self.assertEqual(json.loads(link.read_text()), value())
        self.assertEqual((self.copy / 'auth.json').stat().st_mode & 0o777, 0o600)

    def test_a_later_generation_goes_on_with_the_renewed_login(self):
        harness_config.place_codex_login(self.directory / 'home/.codex')
        keep(self.copy, value(2))
        harness_config.place_codex_login(self.directory / 'next/.codex')
        self.assertEqual(json.loads((self.directory / 'next/.codex/auth.json').read_text()), value(2))

    def test_only_a_renewed_login_is_put_back(self):
        self.assertFalse(harness_config.save_codex_login())  # no generation has begun
        harness_config.place_codex_login(self.directory / 'home/.codex')
        self.assertFalse(harness_config.save_codex_login())
        renewed = value(2, '2026-12-09T00:00:00Z')
        keep(self.copy, renewed)
        self.assertTrue(harness_config.save_codex_login())
        self.assertEqual(self.read(self.mounted), renewed)
        self.assertEqual((self.mounted / 'auth.json').stat().st_mode & 0o777, 0o600)
        self.assertEqual([path.name for path in self.mounted.iterdir()], ['auth.json'])
        self.assertFalse(harness_config.save_codex_login())
        for refreshed in ('2026-12-08T00:00:00Z', None):
            keep(self.copy, value(3, refreshed))
            self.assertFalse(harness_config.save_codex_login())
        self.assertEqual(self.read(self.mounted), renewed)

    def test_what_is_not_this_login_does_not_replace_it(self):
        later = '2026-12-09T00:00:00Z'
        for content in (value(2, later, account='another'), json.dumps(value(2, later))[:-20], ''):
            with self.subTest(content), self.assertRaises(ValueError):
                keep(self.copy, content)
                harness_config.save_codex_login()
            self.assertEqual(self.read(self.mounted), value())

    def test_on_the_plan_codex_goes_to_openai_as_its_owner_and_to_nothing_else(self):
        plan = self.configured(AGENSH_MODEL_AUTH='subscription', **GATEWAY)
        self.assertFalse({'model_provider', 'model_providers', 'model_catalog_json'} & set(plan))
        self.assertEqual((plan['forced_login_method'], plan['cli_auth_credentials_store']), ('chatgpt', 'file'))
        self.assertEqual((plan['features']['plugins'], plan['features']['apps']), (False, False))
        self.assertNotIn('token-1', (self.directory / 'home/.codex/config.toml').read_text())
        self.assertEqual(harness_config.subscription_environment(), {})

    def test_a_gateway_is_as_before(self):
        gateway = self.configured(**GATEWAY)
        self.assertEqual(gateway['model_provider'], 'agensh')
        self.assertEqual(gateway['model_providers']['agensh']['base_url'], 'http://egress-proxy:4180/v1')
        self.assertFalse({'forced_login_method', 'cli_auth_credentials_store'} & set(gateway))
        self.assertFalse((self.directory / 'home/.codex/auth.json').is_symlink())


class Codex:
    """A stand-in for the app server: each turn ends as `turns` says, and a limit is over at `resets`."""

    def __init__(self, adapter, turns, resets=None):
        self.adapter, self.turns, self.resets, self.asked = adapter, list(turns), resets, []

    def request(self, method, parameters, timeout=None):
        self.asked.append(parameters['input'][0]['text'] if method == 'turn/start' else method)
        if method == 'account/rateLimits/read':
            if self.resets is None:
                raise RuntimeError('unknown')
            if not self.resets:
                return dict(rateLimits=dict(primary=dict(usedPercent=100, resetsAt=None), secondary=None))
            return dict(rateLimits=dict(primary=dict(usedPercent=100, resetsAt=self.resets),
                                        secondary=dict(usedPercent=60, resetsAt=self.resets + 90000)))
        if method == 'turn/start':
            error = self.turns.pop(0)
            turn = dict(id='turn', status='failed' if error else 'completed',
                        error=error and dict(message=error, codexErrorInfo=error))
            self.adapter.on_event('turn/completed', dict(turn=turn))
            return dict(turn=dict(id='turn'))


class Limit(Case):
    def asked(self, turns, resets=None, auth='subscription', cancelled=False):
        """What a prompt makes the worker ask of Codex, how long it waits and how it ends."""
        self.environment(AGENSH_MODEL_AUTH=auth)
        adapter = codex_acp.Adapter()
        adapter.session_id, waits = 'session', []
        adapter.codex = codex = Codex(adapter, turns, resets)

        def wait(seconds):
            waits.append(seconds)
            clock[0] += seconds
            if cancelled:
                adapter.cancelled.set()
            return cancelled
        clock = [1000.0]
        adapter.operation.acquire()
        adapter.begin_prompt()
        with mock.patch.object(adapter.cancelled, 'wait', wait), \
                mock.patch.object(codex_acp.time, 'time', lambda: clock[0]), \
                contextlib.redirect_stdout(io.StringIO()) as said, contextlib.redirect_stderr(io.StringIO()):
            prompt = threading.Thread(target=adapter.prompt, daemon=True, args=(7, dict(
                sessionId='session', prompt=[dict(type='text', text='task')])))
            prompt.start()
            prompt.join(20)
        self.assertFalse(prompt.is_alive())
        return codex.asked, waits, json.loads(said.getvalue().splitlines()[-1])

    def test_the_turn_goes_on_after_the_reset(self):
        asked, waits, answer = self.asked(['usageLimitExceeded', None], resets=1700)
        self.assertEqual(asked, ['task', *['account/rateLimits/read'] * 3, codex_acp.GO_ON])
        self.assertEqual(waits, [300, 300, 105])  # looked at again on the way, for a limit that ends early
        self.assertEqual(answer['result'], dict(stopReason='end_turn'))

    def test_an_unknown_reset_is_tried_again(self):
        for resets in (None, 0):  # the plan's use cannot be read; it names no reset
            with self.subTest(resets):
                asked, waits, answer = self.asked(['usageLimitExceeded', 'usageLimitExceeded', None], resets)
                self.assertEqual(asked, ['task', 'account/rateLimits/read', codex_acp.GO_ON, 'account/rateLimits/read',
                                         codex_acp.GO_ON])
                self.assertEqual((waits, answer['result']), ([300, 300], dict(stopReason='end_turn')))

    def test_a_cancelled_turn_does_not_go_on(self):
        asked, _, answer = self.asked(['usageLimitExceeded', None], resets=1700, cancelled=True)
        self.assertEqual(asked, ['task', 'account/rateLimits/read'])
        self.assertEqual(answer['result'], dict(stopReason='cancelled'))

    def test_any_other_failure_and_a_gateways_limit_end_the_turn(self):
        for arguments in (dict(turns=['unauthorized']), dict(turns=['usageLimitExceeded'], auth='gateway')):
            with self.subTest(arguments):
                asked, waits, answer = self.asked(**arguments)
                self.assertEqual((asked, waits, answer['error']['message']), (['task'], [], arguments['turns'][0]))


class Host(Case):
    def codex(self, script):
        """A stand-in for the owner's Codex: notes what it was given, then runs `script`."""
        path = self.directory / 'codex'
        path.write_text(f'#!{sys.executable}\nimport json, os, sys\nfrom pathlib import Path\n'
                        f'home = Path(os.environ["CODEX_HOME"])\n'
                        f'with open({str(self.directory / "seen")!r}, "a") as seen:\n'
                        f'    seen.write(json.dumps([home.name, sys.argv[1:], dict(os.environ)]) + "\\n")\n{script}\n')
        path.chmod(0o755)
        return str(path)

    def seen(self):
        path = self.directory / 'seen'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    SIGN_IN = (f'if sys.argv[1] == "login":\n    (home / "auth.json").touch(0o600)\n'
               f'    (home / "auth.json").write_text({json.dumps(value())!r})\n'
               f'else: print(json.dumps(dict(type="turn.completed")))')

    def names(self, paths):
        return [path.name for path in paths]

    def test_a_run_takes_logins_that_nobody_else_uses(self):
        self.host(2, 10, 1)
        keep(self.logins / '3', value(auth_mode='apikey'))
        self.assertEqual(self.names(codex_logins.ready()), ['1', '2', '10'])
        first = codex_logins.take(2)
        self.assertEqual(self.names(first.paths), ['1', '2'])
        with self.assertRaisesRegex(ValueError, '2 Codex logins are needed, and 1 are free'):
            codex_logins.take(2)
        self.assertEqual(self.names(codex_logins.take(1).paths), ['10'])  # what did not suffice was given back
        with self.assertRaisesRegex(ValueError, 'in use by a run'):
            codex_logins.check('codex', self.logins / '1')
        first.release()
        self.assertEqual(self.names(codex_logins.take(2).paths), ['1', '2'])

    def test_logins_are_kept_for_their_owner_alone(self):
        directory = codex_logins.home(1)
        self.assertEqual([path.stat().st_mode & 0o777 for path in (directory, directory.parent)], [0o700, 0o700])
        self.logins.chmod(0o755)
        with self.assertRaisesRegex(ValueError, 'private'):
            codex_logins.home(1)

    def test_each_sign_in_is_codexs_own_and_only_the_missing_ones_are_made(self):
        self.environment(OPENAI_API_KEY='key', CODEX_ACCESS_TOKEN='other', CODEX_HOME='/elsewhere')
        self.host(1)
        with contextlib.redirect_stdout(io.StringIO()) as said:
            subscription.codex_login(self.codex(self.SIGN_IN), 3, True, True, 'some-model')
        calls = self.seen()
        self.assertEqual([(home, arguments[0]) for home, arguments, _ in calls],
                         [('1', 'exec'), ('2', 'login'), ('2', 'exec'), ('3', 'login'), ('3', 'exec')])
        self.assertEqual(calls[1][1], ['login', '--device-auth'])
        self.assertIn('some-model', calls[0][1])
        for home, _, environment in calls:
            self.assertEqual(environment['CODEX_HOME'], str(self.logins / home))
            self.assertFalse({'OPENAI_API_KEY', 'CODEX_ACCESS_TOKEN'} & set(environment))
        self.assertEqual(tomllib.loads((self.logins / '2/config.toml').read_text()),
                         dict(cli_auth_credentials_store='file', forced_login_method='chatgpt'))
        self.assertNotIn('token-1', said.getvalue())

    def test_nothing_happens_before_the_owner_agrees(self):
        with mock.patch('builtins.input', return_value=''), contextlib.redirect_stdout(io.StringIO()) as said, \
                self.assertRaisesRegex(ValueError, 'nothing was changed'):
            subscription.codex_login(self.codex(self.SIGN_IN), 1, False, False, None)
        self.assertIn('that costs money', said.getvalue())
        self.assertEqual((self.seen(), self.logins.exists()), ([], False))

    def test_a_sign_in_that_leaves_no_login_is_reported(self):
        with self.assertRaisesRegex(ValueError, 'login 1 was not completed'):
            codex_logins.login(self.codex(''), codex_logins.home(1))

    def test_the_check_passes_only_on_an_answer(self):
        self.host(1)
        failed = 'print(json.dumps(dict(type="turn.failed", error=dict(message="limit reached"))))'
        for script, reason in ((failed, 'limit reached'), ('sys.exit("broken")', 'broken'), ('', 'said nothing')):
            with self.subTest(reason), self.assertRaisesRegex(ValueError, f'login 1 got no answer: .*{reason}(.|\n)*--workers 1`'):
                codex_logins.check(self.codex(script), self.logins / '1')

    def test_logout_is_codexs_own(self):
        self.host(1)
        with self.assertRaisesRegex(ValueError, 'still there'):
            codex_logins.logout(self.codex(''), self.logins / '1')
        codex_logins.logout(self.codex('(home / "auth.json").unlink()'), self.logins / '1')
        self.assertEqual(self.seen()[-1][1], ['logout'])
        self.assertEqual(codex_logins.ready(), [])

    def test_a_deepswe_run_needs_a_login_for_every_worker_at_a_time(self):
        self.host(1)
        config = dict(model_auth='subscription', harness='codex', max_active_workers=2)
        with self.assertRaisesRegex(ValueError, '1 are ready: .*--workers 2'):
            deepswe.check_credentials(config)
        self.host(1, 2)
        deepswe.check_credentials(config)


if __name__ == '__main__':
    unittest.main()
