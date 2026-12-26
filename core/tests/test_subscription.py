"""Workers signed in with their owner's subscription: who gets the token, where requests can go, what is refused. The
logins of Codex have tests of their own (test_codex_logins.py).

    python3 -m unittest discover -s core/tests
"""

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'core/agent')]
import harness_config  # noqa: E402
from skills.infra.docker_host import DockerHost  # noqa: E402
from skills.infra.host import RunConfig, SkillError  # noqa: E402
from tasks.deepswe.scripts import settings as deepswe  # noqa: E402

TOKEN = 'sk-ant-oat01-' + 'x' * 40
SETTINGS = dict(AGENT_HARNESS='claude', HARNESS_VERSION='2.1.341', LLM_MODEL='claude-sonnet-5-6')
CODEX = dict(AGENT_HARNESS='codex', HARNESS_VERSION='0.174.0', LLM_MODEL='gpt-6.2-sol')
GATEWAY = dict(ANTHROPIC_BASE_URL='http://egress-proxy:4180', ANTHROPIC_API_KEY='local-proxy-team-worker1')


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


generator = load('generator', 'core/tools/gen_compose_prod.py')
egress_filter = load('egress_filter', 'core/proxy/egress_filter.py')
subscription = load('subscription', 'core/scripts/subscription.py')
# acp.py imports its harness's own `config`.
sys.modules['config'] = claude_config = load('config', 'core/agent/claude/config.py')
claude_acp = load('claude_acp', 'core/agent/claude/acp.py')


def executable(path, text):
    path.write_text(text)
    path.chmod(0o755)
    return str(path)


class Case(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.token = self.directory / 'token'
        self.token.write_text(TOKEN + '\n')
        self.token.chmod(0o600)

    def environment(self, **values):
        base = dict(PATH=os.environ['PATH'], HOME=str(self.directory), CLAUDE_CONFIG_DIR=str(self.directory / 'claude'))
        patch = mock.patch.dict(os.environ, base | SETTINGS | values, clear=True)
        patch.start()
        self.addCleanup(patch.stop)


class Token(Case):
    def test_only_a_private_file_with_a_setup_token_is_read(self):
        self.assertEqual(harness_config.subscription_token(self.token), TOKEN)
        self.token.chmod(0o640)
        with self.assertRaisesRegex(ValueError, 'mode 600'):
            harness_config.subscription_token(self.token)
        with self.assertRaisesRegex(ValueError, 'missing'):
            harness_config.subscription_token(self.directory / 'none')

    def test_what_is_not_a_token_is_not_quoted(self):
        self.token.write_text('sk-ant-api03-another-secret')
        with self.assertRaises(ValueError) as caught:
            harness_config.subscription_token(self.token)
        self.assertNotIn('another-secret', str(caught.exception))

    def test_the_harness_gets_it_only_on_a_subscription(self):
        self.assertEqual(harness_config.subscription_environment({}, self.token), {})
        self.assertEqual(harness_config.subscription_environment(dict(AGENSH_MODEL_AUTH='subscription'), self.token),
                         dict(CLAUDE_CODE_OAUTH_TOKEN=TOKEN))


class ClaudeCode(Case):
    def spawned(self):
        """The environment Claude Code is started with, as a stand-in for it sees it."""
        seen = self.directory / 'seen.json'
        os.environ['CLAUDE_BIN'] = executable(self.directory / 'claude-code', (
            f'#!{sys.executable}\nimport json, os\njson.dump(dict(os.environ), open({str(seen)!r}, "w"))\n'))
        adapter = claude_acp.Adapter()
        adapter.closing = True  # its end is no failure here
        adapter.session_id = 'session'
        with contextlib.redirect_stdout(io.StringIO()), open(os.devnull, 'w') as log, contextlib.redirect_stderr(log):
            adapter.start_native()
            adapter.process.wait(30)
            adapter.reader.join(30)
        adapter.process.stdin.close()
        adapter.process.stdout.close()
        return json.loads(seen.read_text())

    def test_a_subscription_is_the_only_access_and_never_in_the_settings_file(self):
        self.environment(AGENSH_MODEL_AUTH='subscription', CLAUDE_CODE_OAUTH_TOKEN=TOKEN, ANTHROPIC_AUTH_TOKEN='other',
                         **GATEWAY)
        claude_config.configure()
        written = (self.directory / 'claude/settings.json').read_text()
        self.assertNotIn(TOKEN, written)
        self.assertFalse({'ANTHROPIC_BASE_URL', 'ANTHROPIC_API_KEY'} & set(json.loads(written)['env']))
        seen = self.spawned()
        self.assertEqual(seen['CLAUDE_CODE_OAUTH_TOKEN'], TOKEN)
        self.assertEqual(seen['CLAUDE_CODE_ENTRYPOINT'], 'agensh')
        self.assertFalse({'ANTHROPIC_BASE_URL', 'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN'} & set(seen))

    def test_a_gateway_is_as_before(self):
        self.environment(CLAUDE_CODE_OAUTH_TOKEN=TOKEN, **GATEWAY)
        seen = self.spawned()
        self.assertEqual({key: seen[key] for key in GATEWAY}, GATEWAY)
        self.assertFalse({'CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDE_CODE_ENTRYPOINT', 'CLAUDE_CODE_RETRY_WATCHDOG'} & set(seen))


class Stack(unittest.TestCase):
    def render(self, benchmark='deepswe', **environ):
        return generator.build(2, benchmark=benchmark, environ=SETTINGS | environ)

    def service(self, text, name):
        return re.search(rf'^  {name}:\n(?:(?:    .*)?\n)*', text, flags=re.M)[0]

    def test_a_gateway_is_the_default(self):
        self.assertEqual(self.render(), self.render(AGENSH_MODEL_AUTH='gateway'))
        self.assertNotIn('subscription', self.render())

    def test_no_part_of_a_subscription_stack_has_the_gateway(self):
        for network in generator.NETWORK_MODES:
            with self.subTest(network=network):
                text = self.render(AGENSH_MODEL_AUTH='subscription', AGENSH_NETWORK=network)
                for name in ('ANTHROPIC_BASE_URL', 'ANTHROPIC_API_KEY', 'UPSTREAM', 'env_file', 'model_proxy'):
                    self.assertNotIn(name, text)
                self.assertIn('ONLY_HOSTS: "api.anthropic.com"', self.service(text, 'egress-proxy'))

    def test_the_workers_alone_mount_the_token_and_read_only(self):
        text = self.render(AGENSH_MODEL_AUTH='subscription')
        mounts = [line for line in text.splitlines() if str(harness_config.SUBSCRIPTION_TOKEN) in line]
        self.assertEqual(len(mounts), 2)
        for worker in ('agent-worker1', 'agent-worker2'):
            self.assertIn(mounts[0], self.service(text, worker))
        self.assertTrue(all(line.endswith(':ro') for line in mounts))

    def test_each_codex_worker_mounts_its_own_login_alone(self):
        text = self.render(**CODEX, AGENSH_MODEL_AUTH='subscription')
        for worker, other in (('worker1', 'worker2'), ('worker2', 'worker1')):
            service = self.service(text, f'agent-{worker}')
            self.assertRegex(service, rf'- \$\{{AGENSH_CODEX_LOGIN_{worker}:\?[^}}]*\}}:{harness_config.CODEX_LOGIN}\n')
            self.assertNotIn(f'AGENSH_CODEX_LOGIN_{other}', service)
        self.assertEqual(text.count('{AGENSH_CODEX_LOGIN_'), 2)
        self.assertNotIn(str(harness_config.SUBSCRIPTION_TOKEN), text)
        self.assertIn('ONLY_HOSTS: "chatgpt.com,auth.openai.com"', self.service(text, 'egress-proxy'))
        allowlist = self.render(**CODEX, AGENSH_MODEL_AUTH='subscription', AGENSH_NETWORK='allowlist')
        self.assertIn('ALLOW_DOMAINS: "${AGENSH_ALLOW_DOMAINS:-},chatgpt.com,auth.openai.com"',
                      self.service(allowlist, 'egress-filter'))

    def test_the_way_out_by_network(self):
        offline, allowlist, open_ = (self.render(AGENSH_MODEL_AUTH='subscription', AGENSH_NETWORK=mode)
                                     for mode in ('offline', 'allowlist', 'open'))
        self.assertIn('HTTPS_PROXY: "http://egress-proxy:3128"', offline)
        self.assertNotIn('HTTP_PROXY:', offline)  # plain HTTP is the task's own business
        self.assertIn('HTTPS_PROXY: "http://egress-filter:3128"', allowlist)
        self.assertIn('ALLOW_DOMAINS: "${AGENSH_ALLOW_DOMAINS:-},api.anthropic.com"', self.service(allowlist, 'egress-filter'))
        self.assertNotIn('HTTPS_PROXY', open_)

    def test_a_benchmark_whose_scripts_expect_a_gateway_is_refused(self):
        for benchmark in ('programbench', 'software_project_example'):
            with self.subTest(benchmark), self.assertRaisesRegex(ValueError, f'{benchmark} cannot run on a subscription'):
                self.render(benchmark, AGENSH_MODEL_AUTH='subscription')

    def test_what_needs_the_model_proxy_is_refused(self):
        for environ, reason in ((dict(AGENT_HARNESS='pi', HARNESS_VERSION='1.8.0'), 'pi cannot run'),
                                (CODEX | dict(AGENSH_MAX_MODEL_TOKENS='1000'), 'AGENSH_MAX_MODEL_TOKENS'),
                                (dict(AGENSH_MODEL_ROUTE='1'), 'AGENSH_MODEL_ROUTE'),
                                (dict(AGENSH_MAX_MODEL_TOKENS='1000'), 'AGENSH_MAX_MODEL_TOKENS'),
                                (dict(AGENSH_MODEL_AUTH='plan'), 'gateway or subscription')):
            with self.subTest(reason), self.assertRaisesRegex(ValueError, reason):
                self.render(**dict(AGENSH_MODEL_AUTH='subscription') | environ)

    def test_the_filter_lets_out_to_the_vendor_alone(self):
        def allowed(method, host, port):
            return egress_filter.is_allowed(method, host, port, only=('api.anthropic.com', 'auth.anthropic.com'))
        self.assertTrue(allowed('CONNECT', 'api.anthropic.com', 443))
        self.assertTrue(allowed('CONNECT', 'auth.anthropic.com', 443))
        for request in (('CONNECT', 'pypi.org', 443), ('CONNECT', 'anthropic.com', 443), ('CONNECT', 'claude.ai', 443),
                        ('CONNECT', 'x.api.anthropic.com', 443), ('CONNECT', 'api.anthropic.com.example.org', 443),
                        ('CONNECT', 'api.anthropic.com', 80), ('GET', 'api.anthropic.com', 80),
                        ('GET', 'api.anthropic.com', 443)):
            self.assertFalse(allowed(*request), request)

    def test_the_allowlist_is_as_before(self):
        self.assertTrue(egress_filter.is_allowed('CONNECT', 'pypi.org', 443))
        self.assertTrue(egress_filter.is_allowed('GET', 'deb.debian.org', 80))
        self.assertFalse(egress_filter.is_allowed('CONNECT', 'api.anthropic.com', 443))


class SkillAgents(Case):
    def spec(self, auth, harness='claude', **agent):
        environment = dict(AGENT_HARNESS=harness) | (dict(AGENSH_MODEL_AUTH=auth) if auth else {})
        host = DockerHost(RunConfig(data=self.directory, directory=self.directory / 'skills',
                                    agent=dict(image='image', environment=environment, **agent)))
        return host.agentic_env('lab', environment=dict(TASK='1'), mounts=[('/a', '/b', 'ro')])

    def test_they_mount_the_token_and_leave_through_the_stack(self):
        spec = self.spec('subscription', subscription_token_file=str(self.token))
        self.assertIn((str(self.token), str(harness_config.SUBSCRIPTION_TOKEN), 'ro'), spec.mounts)
        self.assertIn(('/a', '/b', 'ro'), spec.mounts)
        self.assertEqual(spec.environment['HTTPS_PROXY'], harness_config.SUBSCRIPTION_PROXY)
        self.assertEqual(spec.environment['TASK'], '1')
        self.assertNotIn(TOKEN, str(spec))

    def test_codex_has_no_login_for_them(self):
        with self.assertRaisesRegex(SkillError, 'only the team'):
            self.spec('subscription', 'codex')
        self.spec(None, 'codex')

    def test_a_missing_file_is_refused_and_a_gateway_needs_none(self):
        with self.assertRaisesRegex(SkillError, 'subscription_token_file'):
            self.spec('subscription')
        spec = self.spec(None)
        self.assertNotIn('HTTPS_PROXY', spec.environment)
        self.assertNotIn(str(harness_config.SUBSCRIPTION_TOKEN), str(spec.mounts))


class DeepSWE(unittest.TestCase):
    def test_each_way_to_pay_has_its_credential_file(self):
        self.assertEqual(deepswe.check_model_auth(dict(model_env_file='gateway.env')), 'model_env_file')
        value = dict(model_auth='subscription')
        self.assertEqual(deepswe.check_model_auth(value), 'subscription_token_file')
        self.assertEqual(value['subscription_token_file'], harness_config.SUBSCRIPTION_TOKEN_FILE)

        self.assertIsNone(deepswe.check_model_auth(dict(model_auth='subscription', harness='codex')))

    def test_settings_of_the_other_way_are_refused(self):
        for value in (dict(model_auth='subscription', model_env_file='gateway.env'),
                      dict(model_auth='subscription', wire_model='alias'),
                      dict(model_auth='subscription', harness='codex', subscription_token_file='token'),
                      dict(model_env_file='gateway.env', subscription_token_file='token'),
                      dict(model_auth='plan')):
            with self.subTest(value), self.assertRaises(ValueError):
                deepswe.check_model_auth(value)

    def test_a_token_budget_that_nothing_would_keep_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            pack = Path(directory, 'pack.py')
            pack.write_text('from skills import register_token_budget\nfrom tasks.deepswe.skill_pack import config\n'
                            'register_token_budget(config)\n')

            def skills(auth='subscription', **value):
                return deepswe.skill_settings(dict(model_auth=auth, skill_config=str(pack), **value), {},
                                              default_skill_config='', prompt_dirs=[deepswe.PROMPTS])['skills']
            budget = dict(skill_params=dict(max_model_tokens=1000))
            with self.assertRaisesRegex(ValueError, 'max_model_tokens'):
                skills(**budget)
            with self.assertRaisesRegex(ValueError, 'max_model_tokens'):
                skills(skills=['deadline', 'token_budget'], **budget)
            self.assertIn('token_budget', skills('gateway', **budget))
            # Without a limit of its own, or left out of the run, the skill has nothing to keep.
            self.assertIn('token_budget', skills())
            self.assertEqual(skills(skills=['deadline'], **budget), ['deadline'])


class SignIn(Case):
    def claude(self, answer):
        """A stand-in for the CLI that keeps what it was given and prints `answer`."""
        return executable(self.directory / 'claude-code', (
            f'#!{sys.executable}\nimport json, os, sys\n'
            f'json.dump([sys.argv, dict(os.environ)], open({str(self.directory / "seen.json")!r}, "w"))\n'
            f'print({json.dumps(answer)!r})\n'))

    def test_a_token_is_saved_for_its_owner_alone(self):
        path = self.directory / 'new/token'
        subscription.save(path, f'  {TOKEN}\n')
        self.assertEqual((path.read_text(), path.stat().st_mode & 0o777), (TOKEN + '\n', 0o600))
        with self.assertRaisesRegex(ValueError, 'nothing was saved'):
            subscription.save(path, 'not a token')
        self.assertEqual(path.read_text(), TOKEN + '\n')
        self.assertEqual([entry.name for entry in path.parent.iterdir()], ['token'])

    def test_the_check_uses_the_plan_and_not_a_key_of_the_shell(self):
        self.environment(ANTHROPIC_API_KEY='key', ANTHROPIC_BASE_URL='http://elsewhere', CLAUDE_CODE_USE_BEDROCK='1')
        with contextlib.redirect_stdout(io.StringIO()) as said:
            subscription.check(self.token, self.claude(dict(is_error=False, result='ready')), 'haiku')
        arguments, seen = json.loads((self.directory / 'seen.json').read_text())
        self.assertEqual(seen['CLAUDE_CODE_OAUTH_TOKEN'], TOKEN)
        self.assertFalse({'ANTHROPIC_API_KEY', 'ANTHROPIC_BASE_URL', 'CLAUDE_CODE_USE_BEDROCK'} & set(seen))
        self.assertNotIn(TOKEN, str(arguments) + said.getvalue())

    def test_a_saved_token_that_cannot_be_checked_here_says_why(self):
        path, missing = self.directory / 'new/token', str(self.directory / 'no-cli')
        self.environment()

        def said(*arguments):
            with mock.patch.object(sys, 'argv', ['subscription.py', 'login', *arguments]), \
                    mock.patch.object(sys, 'stdin', io.StringIO(TOKEN)), contextlib.redirect_stdout(io.StringIO()), \
                    self.assertRaises(SystemExit) as caught:
                subscription.main()
            return str(caught.exception)
        claude = ('--stdin', '--file', str(path), '--claude', missing)
        with mock.patch.object(subscription.tempfile, 'mkstemp', side_effect=FileNotFoundError(2, 'No such file', 'gone')):
            self.assertRegex(said(*claude), "No such file.*'gone'$")
        self.assertFalse(path.exists())
        self.assertRegex(said(*claude), f'{re.escape(missing)} is not installed.*token is saved')
        self.assertEqual(path.read_text(), TOKEN + '\n')
        # Codex's sign-in saves no token and has no use for --stdin.
        self.assertRegex(said('codex', '--stdin', '--yes', '--codex', missing), 'is not installed here, or not on PATH.$')

    def test_a_refusal_is_reported_without_the_token(self):
        self.environment()
        with self.assertRaises(ValueError) as caught:
            subscription.check(self.token, self.claude(dict(is_error=True, result=f'401 {TOKEN}')), 'haiku')
        self.assertIn('401', str(caught.exception))
        self.assertNotIn(TOKEN, str(caught.exception))


if __name__ == '__main__':
    unittest.main()
