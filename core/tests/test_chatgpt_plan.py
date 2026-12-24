"""Codex on its owner's ChatGPT plan: the sign-in, who holds its tokens, and the model proxy that uses them.

    python3 -m unittest discover -s core/tests

A server on this machine stands in for OpenAI's; nothing here signs in or asks a model.
"""

import contextlib
import hashlib
import http.client
import http.server
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.parse

ROOT = Path(__file__).resolve().parents[2]
# A key made for these tests, which signs nothing else.
KEY_N = int(
    'cfa8e16ae484b517e5cd84e864be66f0bbeaa297289dbcf306a5ac7228bac9ea43b557c9def1f7d6e0a9d4cceae504afe0f0'
    '2eed2ca08564b380a262995ba57bc8be1ec1a77eb74b3e0902ce8410ca65a224b18838266617945a975d9aa232a8af136f91'
    '1545f41fb3eb12dff2ab657c2aa8debf8e43901280597be8d2caa838d2ac099204f0c41573237360c02e15aeaebbd1c0c77c'
    '4d3072196382916c7992f2fd4cc8930bbfea1ae954e9c94ffb4f56024b66300e742384c1711361421d47721bd814d351de90'
    '99bb0b6caed1146c42eb4432a9bc8612e9f0c5f310f06a0fcc55805d89f1850f43d8824080f5d1157c841c08e38035dc2098'
    'd2e0a220f73f', 16)
KEY_D = int(
    '1be846cf0e41f5726e3c4601d354315265f6bcfe1283cc5a5ec8d2198f76b6df08556d2460956528d80d8adf352c2d0a93f0'
    'c365b56b273226db81373e03ee83e9b0ff422847e3cb355d91a67e6221493256bb1322f4aa20be1bc49edc42b30b2f682dc4'
    'b236b1fdb6b8bf5320723f53c609e6d1988564edcf98f7098d9695afbb41d582b68ea2e830c342aaeddc09c937258ebf9c92'
    '3a94845e831ac9699e60372bb5dea7f51df42ff667321f703afab4a8e28b8e142e3d11672f88031f8a215ba664abe2fc9df7'
    '1e94fd94001856ec4a5c0e0a4833bc01a5040fbe4c92c7fe4db407f3e2fbd9dcbc8da9b43bf42a67842218766711b73a9755'
    '625ce3fec92d', 16)
LIMIT = 'subscription_sharing_usage_limit_exceeded'


def load(name, path, **environ):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(os.environ, environ):
        spec.loader.exec_module(module)
    return module


sign_in = load('chatgpt_sign_in_test', 'core/scripts/chatgpt_sign_in.py')
proxy = load('model_proxy_test', 'core/proxy/model_proxy.py', UPSTREAM='https://api.openai.com', UPSTREAM_AUTH_TOKEN='',
             UPSTREAM_PLAN_TOKEN_FILE='/nowhere')
chatgpt_plan = proxy.chatgpt_plan


def until(condition, seconds=10):
    end = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > end:
            raise AssertionError('it did not happen in time')
        time.sleep(0.01)


def id_token(**claims):
    head = sign_in.b64(json.dumps(dict(alg='RS256', kid='key')).encode())
    body = sign_in.b64(json.dumps(claims).encode())
    digest = sign_in.SHA256_PREFIX + hashlib.sha256(f'{head}.{body}'.encode()).digest()
    padded = b'\x00\x01' + b'\xff' * (256 - len(digest) - 3) + b'\x00' + digest
    return f'{head}.{body}.' + sign_in.b64(pow(int.from_bytes(padded, 'big'), KEY_D, KEY_N).to_bytes(256, 'big'))


class Server(http.server.ThreadingHTTPServer):
    """Answers with what `answers` says for a path, one by one, the last of them from then on."""
    daemon_threads = True

    def __init__(self):
        self.answers, self.seen, self.lock = {}, [], threading.Lock()
        super().__init__(('127.0.0.1', 0), Handler)
        threading.Thread(target=self.serve_forever, args=(0.01,), daemon=True).start()
        self.address = f'http://127.0.0.1:{self.server_port}'

    def requests(self, path):
        return [seen for seen in self.seen if seen['path'] == path]


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        with self.server.lock:
            headers = {name.lower(): value for name, value in self.headers.items()}
            self.server.seen.append(dict(path=self.path, headers=headers, body=body, at=time.monotonic()))
            answers = self.server.answers[self.path]
            answer = answers.pop(0) if len(answers) > 1 else answers[0]
        status, content, *kind = answer(body) if callable(answer) else answer
        content = content if isinstance(content, bytes) else json.dumps(content).encode()
        self.send_response(status)
        for value in kind or ['application/json']:
            if value:
                self.send_header('Content-Type', value)
        self.send_header('Content-Length', str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    do_GET = do_POST


class Case(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.server = Server()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def patch(self, target, **values):
        patch = mock.patch.multiple(target, **values)
        patch.start()
        self.addCleanup(patch.stop)


class SignIn(Case):
    def setUp(self):
        super().setUp()
        self.patch(sign_in, TOKEN=self.server.address + '/token', REVOKE=self.server.address + '/revoke',
                   JWKS=self.server.address + '/jwks', RESOURCE=self.server.address + '/v1')
        self.session = sign_in.Session(self.directory / 'chatgpt')
        self.server.answers = {'/jwks': [(200, dict(keys=[dict(kty='RSA', kid='key', e='AQAB', n=sign_in.b64(
            KEY_N.to_bytes(256, 'big')))]))], '/token': [self.exchange], '/revoke': [(200, b'')]}
        self.claims, self.scope, self.query, self.granted = {}, sign_in.SCOPES, {}, 0

    def exchange(self, body):
        """The token endpoint: a code or the last refresh token gets new tokens, a spent one ends the sign-in."""
        form = dict(urllib.parse.parse_qsl(body.decode()))
        self.saved_before = self.session.read()
        if form['grant_type'] == 'refresh_token' and form['refresh_token'] != f'refresh-{self.granted}':
            return 400, dict(error='refresh_token_reused')
        self.granted += 1
        return 200, dict(access_token=f'access-{self.granted}', refresh_token=f'refresh-{self.granted}', expires_in=3600,
                         scope=self.scope, id_token=id_token(**dict(
                             iss=sign_in.ISSUER, aud=form['client_id'], exp=time.time() + 600, sub='owner',
                             email='owner@example.com', nonce=self.query.get('nonce')) | self.claims))

    def browser(self, url, **answer):
        """The owner's browser: comes back from OpenAI's page to the address the sign-in named."""
        self.query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        answer = dict(code='code', state=self.query['state'], client_id='oaiapp_1') | answer
        back = urllib.parse.urlsplit(self.query['redirect_uri'])
        connection = http.client.HTTPConnection(back.hostname, back.port, timeout=10)
        connection.request('GET', back.path + '?' + urllib.parse.urlencode(answer))
        status = connection.getresponse().status
        connection.close()
        return status

    def login(self, **answer):
        return sign_in.login(self.session, lambda url: self.browser(url, **answer), seconds=10)

    def test_the_first_sign_in_registers_this_installation(self):
        value = self.login()
        self.assertEqual({key: self.query.get(key) for key in ('client_id', 'agent_name_hint', 'scope', 'resource',
                                                               'code_challenge_method', 'response_type')},
                         dict(client_id='dynamic_agent_client', agent_name_hint=sign_in.APP_NAME, scope=sign_in.SCOPES,
                              resource=sign_in.RESOURCE, code_challenge_method='S256', response_type='code'))
        self.assertRegex(self.query['ext_agent_host_id'], r'^urn:uuid:[0-9a-f-]{36}$')
        form = dict(urllib.parse.parse_qsl(self.server.requests('/token')[0]['body'].decode()))
        self.assertEqual((form['client_id'], form['redirect_uri']), ('oaiapp_1', self.query['redirect_uri']))
        self.assertEqual(sign_in.b64(hashlib.sha256(form['code_verifier'].encode()).digest()), self.query['code_challenge'])
        # An unused registration would be left behind in the owner's settings if the exchange failed.
        self.assertEqual(self.saved_before['client_id'], 'oaiapp_1')
        self.assertEqual((value['email'], value['access_token']), ('owner@example.com', 'access-1'))

    def test_what_is_kept_is_the_owners_alone_and_a_stack_gets_the_access_token_only(self):
        self.login()
        for path in self.session.directory.rglob('*'):
            self.assertFalse(path.stat().st_mode & 0o077, path)
        self.assertEqual([path.name for path in self.session.access.iterdir()], ['token'])
        token, expires = (self.session.access / 'token').read_text().split()
        self.assertEqual(token, 'access-1')
        self.assertAlmostEqual(float(expires), time.time() + 3600, delta=60)

    def test_the_next_sign_in_is_the_same_registrations(self):
        self.login()
        host = self.query['ext_agent_host_id']
        self.login()
        self.assertEqual((self.query['client_id'], self.query['ext_agent_host_id']), ('oaiapp_1', host))
        self.assertNotIn('agent_name_hint', self.query)
        with self.assertRaisesRegex(ValueError, 'another registration'):
            self.login(client_id='oaiapp_2')

    def test_only_this_sign_ins_return_is_taken(self):
        def show(url):
            self.assertEqual(self.browser(url, state='other', code='stolen'), 404)
            self.assertEqual(self.browser(url), 200)
        sign_in.login(self.session, show, seconds=10)
        self.assertEqual(self.session.read()['access_token'], 'access-1')

    def test_a_refusal_on_the_page_ends_it(self):
        with self.assertRaisesRegex(ValueError, 'access_denied'):
            self.login(error='access_denied')
        self.assertFalse(self.server.requests('/token'))

    def test_the_address_can_be_pasted(self):
        shown = []

        def pasted():
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(shown[0]).query))
            self.query = query
            return query['redirect_uri'] + '?' + urllib.parse.urlencode(
                dict(code='code', state=query['state'], client_id='oaiapp_1')) + '\n'
        self.assertEqual(sign_in.login(self.session, shown.append, pasted, 10)['email'], 'owner@example.com')

    def test_an_id_token_that_is_not_this_sign_ins_is_refused(self):
        for claims in (dict(aud='oaiapp_2'), dict(iss='https://elsewhere'), dict(exp=time.time() - 600),
                       dict(nonce='other'), dict(sub='')):
            self.claims = claims
            with self.subTest(claims), self.assertRaisesRegex(ValueError, 'ID token cannot be used'):
                self.login()
        good = dict(iss=sign_in.ISSUER, aud='oaiapp_1', exp=time.time() + 600, sub='owner')
        self.assertEqual(sign_in.identity(id_token(**good), 'oaiapp_1')['sub'], 'owner')
        head, _, signature = id_token(**good).split('.')
        with self.assertRaisesRegex(ValueError, 'signature'):
            sign_in.identity(f"{head}.{id_token(**good | dict(sub='other')).split('.')[1]}.{signature}", 'oaiapp_1')
        self.assertNotIn('access_token', self.session.read())
        self.assertFalse((self.session.access / 'token').exists())

    def test_another_account_does_not_take_its_place(self):
        self.login()
        self.claims = dict(sub='someone')
        with self.assertRaisesRegex(ValueError, 'owner@example.com'):
            self.login()
        self.assertEqual(self.session.read()['subject'], 'owner')

    def test_a_sign_in_without_the_plan_is_no_use(self):
        self.scope = 'openid profile email offline_access'
        for attempt in (self.login, self.session.refresh):
            with self.assertRaisesRegex(sign_in.SignInNeeded, 'does not allow the use of the plan'):
                attempt()
        self.assertFalse((self.session.access / 'token').exists())  # no stack gets such a token

    def test_a_renewal_that_loses_the_plan_or_the_account_ends_it(self):
        for change, reason in ((dict(scope='openid'), 'does not allow'), (dict(claims=dict(sub='someone')), 'another account'),
                               (dict(claims=dict(aud='oaiapp_2')), 'not for this app')):
            self.scope, self.claims = sign_in.SCOPES, {}
            self.login()
            self.expire()
            self.scope, self.claims = change.get('scope', self.scope), change.get('claims', {})
            with self.subTest(reason), self.assertRaisesRegex(sign_in.SignInNeeded, reason):
                self.session.refresh()
            self.assertFalse((self.session.access / 'token').exists())

    def test_a_renewed_token_reaches_no_stack_before_it_is_checked(self):
        self.login()
        self.expire()
        keys, published = self.server.answers['/jwks'][0], []

        def answer(_):
            published.append((self.session.access / 'token').read_text().split()[0])
            return keys
        self.server.answers['/jwks'] = [answer]
        self.session.refresh()
        self.assertEqual(published, ['access-1'])
        self.assertEqual((self.session.access / 'token').read_text().split()[0], 'access-2')

    def test_a_renewal_does_not_need_openais_keys(self):
        self.login()
        for claims, outcome in (({}, contextlib.nullcontext()), (dict(sub='someone'), self.assertRaises(sign_in.SignInNeeded))):
            self.expire()
            self.claims = claims
            with mock.patch.object(sign_in, 'JWKS', 'http://127.0.0.1:1/jwks'), outcome:
                self.assertEqual(self.session.refresh()['access_token'], 'access-2')

    def expire(self, **values):
        self.session.save(self.session.read() | dict(expires_at=time.time() + 60) | values)

    def test_a_refresh_token_is_spent_once_whoever_asks(self):
        self.login()
        self.assertEqual(self.session.refresh()['access_token'], 'access-1')  # good for an hour
        self.expire()
        others = [threading.Thread(target=sign_in.Session(self.session.directory).refresh) for _ in range(8)]
        for thread in others:
            thread.start()
        for thread in others:
            thread.join(30)
        self.assertEqual(len(self.server.requests('/token')), 2)
        self.assertEqual((self.session.access / 'token').read_text().split()[0], 'access-2')

    def test_a_token_is_not_renewed_before_openai_allows_it(self):
        self.login()
        self.expire(earliest_refresh_at=time.time() + 30)
        self.assertEqual(self.session.refresh()['access_token'], 'access-1')
        for value, seconds in ((90, 90), ('90', 90), ('1970-01-01T00:01:30Z', 90), ('1970-01-01T01:01:30+01:00', 90),
                               ('1970-01-01T00:01:30', 90), ('soon', None), (None, None)):
            self.assertEqual(sign_in.moment(value), seconds, value)
        self.expire(earliest_refresh_at=time.time() - 1)
        self.assertEqual(self.session.refresh()['access_token'], 'access-2')

    def test_an_outage_keeps_the_sign_in_and_its_end_keeps_the_registration(self):
        self.login()
        self.expire()
        self.server.answers['/token'] = [(503, {}), (400, dict(error='invalid_grant'))]
        before = self.session.read()
        with self.assertRaises(sign_in.Unavailable):
            self.session.refresh()
        self.assertEqual(self.session.read(), before)
        with self.assertRaisesRegex(sign_in.SignInNeeded, 'invalid_grant'):
            self.session.refresh()
        after = self.session.read()
        self.assertEqual((after['client_id'], after['host_id']), (before['client_id'], before['host_id']))
        self.assertNotIn('refresh_token', after)
        self.assertFalse((self.session.access / 'token').exists())

    def test_a_run_keeps_the_token_fresh_and_takes_up_a_new_sign_in(self):
        self.login()
        said = []
        with sign_in.keep_fresh(self.session, said.append, every=0.02) as access:
            self.assertEqual(access, self.session.access)
            self.expire()
            until(lambda: self.session.read()['access_token'] == 'access-2')
            self.server.answers['/token'] = [(400, dict(error='invalid_grant'))]
            self.expire()
            until(lambda: said)
            self.server.answers['/token'] = [self.exchange]
            self.login()
            until(lambda: len(said) == 2)
        self.assertIn('invalid_grant', said[0])
        self.assertIn('good again', said[1])
        self.assertNotIn('refresh-', ''.join(said))

    def test_signing_out_ends_it_at_openai_first(self):
        self.login()
        self.server.answers['/revoke'] = [(503, {}), (200, b'')]
        with self.assertRaises(sign_in.Unavailable):
            sign_in.logout(self.session)
        self.assertIn('refresh_token', self.session.read())
        sign_in.logout(self.session)
        self.assertEqual(set(self.session.read()), {'client_id', 'host_id', 'subject', 'email'})
        self.assertIn(b'token=refresh-1', self.server.requests('/revoke')[1]['body'])

    def test_registering_again_is_a_new_app_on_the_same_host(self):
        self.login()
        self.session.forget()
        self.assertEqual(set(self.session.read()), {'host_id'})

    def test_the_check_is_an_answer_of_the_plan(self):
        value = dict(access_token='access')
        done = b'event: response.completed\ndata: {"type":"response.completed"}\n\n'
        failed = b'data: ' + json.dumps(dict(type='response.failed', response=dict(error=dict(code=LIMIT)))).encode() + b'\n\n'
        self.server.answers['/v1/responses'] = [(200, done, ''), (200, failed, ''), (429, dict(error=dict(code=LIMIT))),
                                                (200, b'data: {"type":"response.created"}\n\n', '')]
        sign_in.ask(value, 'model')
        self.server.answers['/v1/responses'].insert(-1, (403, dict(error=dict(code=sign_in.NOT_ELIGIBLE))))
        for reason in (LIMIT, LIMIT, 'another account or workspace', 'broke off'):
            with self.assertRaisesRegex(ValueError, reason):
                sign_in.ask(value, 'model')
        self.server.answers['/v1/models'] = [(200, dict(models=[dict(slug='a', visibility='list'),
                                                                dict(slug='b', visibility='hide')]))]
        self.assertEqual(sign_in.models(value), ['a'])


def event(kind, **values):
    return f'event: {kind}\ndata: {json.dumps(dict(type=kind) | values)}\n\n'.encode()


START = event('response.created', response=dict(id='r')) + event('response.in_progress')
ANSWER = (START + event('response.output_text.delta', delta=f'"code": "{LIMIT}"')
          + event('response.completed', response=dict(id='r', usage=dict(input_tokens=5, output_tokens=1))))
LIMITED = START + event('error', code='x') + event('response.failed', response=dict(error=dict(code=LIMIT)))


class Proxy(Case):
    def setUp(self):
        super().setUp()
        self.token = self.directory / 'token'
        self.sign('access-1')
        self.said = []
        self.plan = chatgpt_plan.Plan(self.token, self.said.append, pause=0.2, poll=0.01)
        self.patch(proxy, PLAN=self.plan, UPSTREAM=self.server.address, log=lambda text: None)
        self.proxy = proxy.ProxyServer(('127.0.0.1', 0), proxy.Handler)
        threading.Thread(target=self.proxy.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.proxy.server_close)
        self.addCleanup(self.proxy.shutdown)
        self.server.answers = {'/v1/responses': [(200, ANSWER, '')]}

    def sign(self, token, seconds=3600):
        self.token.write_text(f'{token}\n{time.time() + seconds:.0f}\n')

    def connection(self):
        connection = http.client.HTTPConnection('127.0.0.1', self.proxy.server_port, timeout=20)
        self.addCleanup(connection.close)
        return connection

    def ask(self, path='/v1/responses', method='POST', **body):
        connection = self.connection()
        payload = json.dumps(dict(model='m', input=[]) | body) if method == 'POST' else None
        connection.request(method, path, payload, {'Authorization': 'Bearer local-proxy-worker1', 'session_id': 'thread',
                                                   'Content-Type': 'application/json'})
        response = connection.getresponse()
        return response.status, response.getheader('Content-Type'), response.read()

    def sent(self):
        return self.server.requests('/v1/responses')

    def test_a_request_gets_the_token_and_only_what_the_plan_takes(self):
        fields = dict.fromkeys(chatgpt_plan.REFUSED_FIELDS, 1)
        self.assertEqual(self.ask(store=True, instructions='be good', prompt_cache_key='key', **fields),
                         (200, 'text/event-stream', ANSWER))
        sent = self.sent()[0]
        self.assertEqual((sent['headers']['authorization'], sent['headers']['session_id']), ('Bearer access-1', 'thread'))
        self.assertNotIn('local-proxy-worker1', str(sent))
        self.assertEqual(json.loads(sent['body']), dict(model='m', input=[], instructions='be good', prompt_cache_key='key',
                                                        store=False, stream=True))
        self.sign('access-2')
        self.ask()
        self.assertEqual(self.sent()[1]['headers']['authorization'], 'Bearer access-2')

    def test_an_output_limit_of_the_proxys_own_is_not_added(self):
        self.patch(proxy, MAX_OUTPUT_TOKENS=1000)
        self.ask()
        self.assertNotIn('max_output_tokens', json.loads(self.sent()[0]['body']))

    def test_nothing_but_codexs_requests_goes_to_the_plan(self):
        for method, path in (('POST', '/v1/chat/completions'), ('POST', '/v1/responses/compact'), ('POST', '/v1/embeddings'),
                             ('POST', '/raw/v1/responses'), ('POST', '/v1/messages'), ('GET', '/v1/responses'),
                             ('GET', '/v1/files')):
            with self.subTest(path):
                self.assertEqual(self.ask(path, method)[0], 404)
        self.assertEqual(self.server.seen, [])

    def test_the_token_goes_to_openai_only(self):
        for environ in (dict(UPSTREAM='https://gateway.example'), dict(UPSTREAM_AUTH_TOKEN='key')):
            with self.subTest(environ), self.assertRaisesRegex(SystemExit, 'https://api.openai.com only'):
                load('other_proxy', 'core/proxy/model_proxy.py', **dict(
                    UPSTREAM='https://api.openai.com', UPSTREAM_AUTH_TOKEN='', UPSTREAM_PLAN_TOKEN_FILE='/nowhere') | environ)

    def test_at_the_limit_a_request_waits_and_is_sent_again(self):
        refused = (429, dict(error=dict(code=LIMIT, message='limit')))
        for name, limited in (('before the answer', refused), ('within the answer', (200, LIMITED, ''))):
            with self.subTest(name):
                self.server.seen.clear()
                self.server.answers['/v1/responses'] = [limited, limited, (200, ANSWER, '')]
                self.assertEqual(self.ask()[2], ANSWER)  # nothing of the refusals
                times = [sent['at'] for sent in self.sent()]
                self.assertEqual(len(times), 3)
                self.assertTrue(all(b - a >= 0.19 for a, b in zip(times, times[1:])), times)
        self.assertIn('https://chatgpt.com/settings/usage', self.said[0])

    def test_waiting_takes_nothing_from_the_requests_own_time(self):
        self.patch(proxy, REQUEST_TIMEOUT_SECONDS=0.5)
        self.server.answers['/v1/responses'] = [(429, dict(error=dict(code=LIMIT)))] * 2 + [(200, ANSWER, '')]
        self.assertEqual(self.ask()[0], 200)

    def test_the_team_waits_and_one_request_tries(self):
        self.server.answers['/v1/responses'] = [(429, dict(error=dict(code=LIMIT)))] * 2 + [(200, ANSWER, '')]
        self.ask_in = [threading.Thread(target=self.ask) for _ in range(5)]
        self.plan.limited()
        for thread in self.ask_in:
            thread.start()
        until(lambda: len(self.sent()) == 1)
        time.sleep(0.1)
        self.assertEqual(len(self.sent()), 1)
        for thread in self.ask_in:
            thread.join(20)
        self.assertEqual(len(self.sent()), 2 + 5)

    def test_a_list_of_models_neither_waits_nor_tries(self):
        self.server.answers['/v1/models'] = [(200, dict(models=[]))]
        self.plan.pause = 60
        self.plan.limited()
        until_then = self.plan.until
        self.assertEqual(self.ask('/v1/models', 'GET')[0], 200)
        self.assertEqual(self.plan.until, until_then)

    def test_a_limit_is_seen_wherever_the_bytes_are_cut(self):
        for size in (1, 7, 100, len(LIMITED)):
            chunks = [LIMITED[at:at + size] for at in range(0, len(LIMITED), size)]
            self.assertTrue(chatgpt_plan.opening(iter([*chunks, b'']).__next__)[1], size)
        self.assertTrue(chatgpt_plan.opening(iter([LIMITED.rstrip(), b'']).__next__)[1])  # it broke off

    def test_a_model_may_write_about_the_limit(self):
        self.ask()  # ANSWER quotes the code
        self.assertEqual((self.plan.until, self.said), (0.0, []))
        self.assertFalse(chatgpt_plan.reached_limit(event('response.output_text.delta', delta=LIMIT)))

    def test_a_limit_after_the_answer_began_pauses_the_team(self):
        begun = START + event('response.output_text.delta', delta='a') + event('response.failed', response=dict(error=dict(code=LIMIT)))
        self.server.answers['/v1/responses'] = [(200, begun, '')]
        self.assertEqual(self.ask()[2], begun)
        self.assertGreater(self.plan.until, time.monotonic())

    def test_other_failures_are_passed_on(self):
        self.server.answers['/v1/responses'] = [(400, dict(error=dict(code='subscription_sharing_unsupported_capability')))]
        self.assertEqual(self.ask()[0], 400)
        failed = START + event('response.failed', response=dict(error=dict(code='server_error')))
        self.server.answers['/v1/responses'] = [(200, failed, '')]
        self.assertEqual(self.ask()[2], failed)

    def test_without_a_good_token_the_team_waits_for_a_sign_in(self):
        for change in (self.token.unlink, lambda: self.sign('old', -1)):
            self.server.seen.clear()
            change()
            thread = threading.Thread(target=self.ask)
            thread.start()
            until(lambda: self.said and 'login codex' in self.said[-1])
            self.assertEqual(self.sent(), [])
            self.sign('new')
            thread.join(20)
            self.assertEqual(self.sent()[0]['headers']['authorization'], 'Bearer new')

    def test_a_request_whose_worker_left_is_not_sent(self):
        self.plan.limited()
        connection = self.connection()
        connection.request('POST', '/v1/responses', '{"model": "m", "input": []}')
        time.sleep(0.1)
        connection.close()
        time.sleep(0.3)
        self.assertEqual(self.sent(), [])


if __name__ == '__main__':
    unittest.main()
