#!/usr/bin/env python3
"""Sign in with ChatGPT, for a team of Codex workers on the owner's own ChatGPT plan. A module of subscription.py and
of a task's runner, not a command.

OpenAI lets an open-source app that runs on its user's own machine use that user's ChatGPT plan:
https://developers.openai.com/siwc/token-sharing-open-source/sign-in.md. This is that sign-in, for the one owner of
this machine: `core/scripts/subscription.py login codex` runs it, and a runner keeps the access token fresh while its
team works (keep_fresh).

Everything stays in one private directory (SESSION):

    session.json     the registration (client and host IDs), the refresh token and the current access token
    lock             one refresh at a time, whoever asks: a refresh token is spent by its first use
    access/token     the current access token and when it expires, an hour at most: all that a stack's proxy is given

Workers never get any of it. No token is printed, logged or put on a command line.
"""

import base64
import contextlib
import datetime
import fcntl
import hashlib
import hmac
import http.server
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'core/agent'))
from harness_config import APP_NAME  # noqa: E402

ISSUER = 'https://auth.openai.com'
AUTHORIZE = ISSUER + '/api/accounts/authorize'
TOKEN = ISSUER + '/api/accounts/oauth/token'
REVOKE = ISSUER + '/api/accounts/oauth/revoke'
JWKS = ISSUER + '/.well-known/jwks.json'
API = 'https://api.openai.com'
RESOURCE = API + '/v1'
PLAN_SCOPE = 'chatgpt.tokens.use.direct'
SCOPES = 'openid profile email offline_access resource.invoke ' + PLAN_SCOPE
# What a first sign-in registers with; OpenAI answers with a client ID of this installation's own.
NEW_CLIENT = 'dynamic_agent_client'
CALLBACK = '/auth/callback'
SESSION = Path('~/.config/agensh/chatgpt')
USAGE_PAGE = 'https://chatgpt.com/settings/usage'
SIGN_IN_SECONDS = 3600
REQUEST_SECONDS = 30
ANSWER_SECONDS = 180
# How long before its end an access token is renewed. An expired one is answered with a 400 as often as a 401, so
# nothing waits for that answer.
RENEW_SECONDS = 600
NOT_ELIGIBLE = 'subscription_sharing_user_not_eligible'
# What the token endpoint says of a refresh token that is of no more use: only a new sign-in helps.
SIGNED_OUT = {'invalid_grant', 'invalid_refresh_token', 'token_expired', 'refresh_token_expired',
              'refresh_token_invalidated', 'refresh_token_reused'}


class SignInNeeded(ValueError):
    """The owner has to sign in (again): `core/scripts/subscription.py login codex`."""


class Unavailable(OSError):
    """OpenAI could not be asked just now; what is saved stays as it is."""


def moment(value):
    """A time of an answer, as seconds or as a date (OpenAI does not say which), in seconds; None for no time."""
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            try:
                value = datetime.datetime.fromisoformat(value.replace('Z', '+00:00'))
            except ValueError:
                return None
            return value.replace(tzinfo=value.tzinfo or datetime.timezone.utc).timestamp()
    return value if isinstance(value, (int, float)) else None


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def unb64(text):
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A token is sent to the address it is meant for and to no other."""

    def redirect_request(self, *_):
        return None


_OPENER = urllib.request.build_opener(_NoRedirects())


def request(url, form=None, headers=None):
    """(status, JSON body) of a request; `form` is sent as a form."""
    data = None if form is None else urllib.parse.urlencode(form).encode()
    try:
        with _OPENER.open(urllib.request.Request(url, data, dict(headers or {}, Accept='application/json')),
                          timeout=REQUEST_SECONDS) as response:
            status, body = response.status, response.read()
    except urllib.error.HTTPError as error:
        with error:
            status, body = error.code, error.read()
    except OSError as error:  # no route, a timeout, TLS: URLError is one too
        raise Unavailable(f'{urllib.parse.urlsplit(url).hostname} could not be reached: {error}') from None
    try:
        value = json.loads(body) if body.strip() else {}
    except ValueError:
        value = {}
    return status, value if isinstance(value, dict) else {}


def failure(value):
    """The error code of an answer, in either of the forms OpenAI's endpoints use."""
    error = value.get('error')
    return str((error.get('code') or error.get('type')) if isinstance(error, dict) else error or '')


# ---- the ID token: who signed in
SHA256_PREFIX = bytes.fromhex('3031300d060960864801650304020105000420')


def verify_rs256(message, signature, key):
    """RSASSA-PKCS1-v1_5 with SHA-256 (RFC 8017, 8.2.2), by comparing with the one encoding it can have."""
    modulus, exponent = (int.from_bytes(unb64(key[name]), 'big') for name in ('n', 'e'))
    size = (modulus.bit_length() + 7) // 8
    if size < 256 or len(signature) != size:
        return False
    digest = SHA256_PREFIX + hashlib.sha256(message).digest()
    expected = b'\x00\x01' + b'\xff' * (size - len(digest) - 3) + b'\x00' + digest
    return hmac.compare_digest(pow(int.from_bytes(signature, 'big'), exponent, modulus).to_bytes(size, 'big'), expected)


def identity(id_token, client_id, nonce=None, signed=True):
    """The claims of an ID token that OpenAI signed for this client and has not expired. `signed` false leaves the
    signature alone, which OpenID Connect allows for a token straight from the issuer over TLS (Core, 3.1.3.7)."""
    try:
        head, payload, signature = id_token.split('.')
        header, claims = json.loads(unb64(head)), json.loads(unb64(payload))
        if header['alg'] != 'RS256':
            raise ValueError('its algorithm is not RS256')
        if signed:
            key = next(key for key in request(JWKS)[1]['keys']
                       if key.get('kid') == header['kid'] and key.get('kty') == 'RSA')
            if not verify_rs256(f'{head}.{payload}'.encode(), unb64(signature), key):
                raise ValueError('its signature is wrong')
        audience = claims['aud'] if isinstance(claims['aud'], list) else [claims['aud']]
        if claims['iss'] != ISSUER or client_id not in audience:
            raise ValueError('it is not for this app')
        if claims['exp'] < time.time() - 60:
            raise ValueError('it has expired')
        if nonce is not None and not hmac.compare_digest(str(claims.get('nonce')), nonce):
            raise ValueError('it is not of this sign-in')
        if not claims.get('sub'):
            raise ValueError('it names nobody')
        return claims
    except Unavailable:
        raise
    except (AttributeError, KeyError, StopIteration, TypeError) as error:
        raise ValueError(f'OpenAI\'s ID token cannot be used: {type(error).__name__}') from None
    except ValueError as error:
        raise ValueError(f'OpenAI\'s ID token cannot be used: {error}') from None


# ---- the private directory
def private(directory):
    directory = Path(directory).expanduser().absolute()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if directory.stat().st_mode & 0o077:
        raise ValueError(f'{directory} must be private to its owner (mode 700)')
    return directory


def write(path, text):
    """Replace a file in one step; it is its owner's alone from the first byte on."""
    descriptor, temporary = tempfile.mkstemp(prefix='.' + path.name + '.', dir=path.parent)  # mode 600
    try:
        with os.fdopen(descriptor, 'w') as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class Session:
    def __init__(self, directory=SESSION):
        self.directory = private(directory)
        self.file = self.directory / 'session.json'
        self.access = private(self.directory / 'access')

    @contextlib.contextmanager
    def locked(self):
        """One process and thread at a time, from reading what is saved to saving what replaces it."""
        descriptor = os.open(self.directory / 'lock', os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            os.close(descriptor)

    def read(self):
        try:
            value = json.loads(self.file.read_text())
        except FileNotFoundError:
            return {}
        except ValueError:
            raise ValueError(f'{self.file} is damaged; sign in again after moving it away') from None
        return value if isinstance(value, dict) else {}

    def save(self, value, publish=True):
        """Keep the session; `publish` its access token to the stacks as well, if it is good for the plan."""
        write(self.file, json.dumps(value, indent=1) + '\n')
        if not publish:
            return
        token = value.get('access_token')
        if token and PLAN_SCOPE in value.get('scopes', []):
            write(self.access / 'token', f"{token}\n{value['expires_at']:.0f}\n")
        else:
            (self.access / 'token').unlink(missing_ok=True)

    def end(self, value):
        """Drop the tokens. The registration stays: the next sign-in is this installation's again."""
        self.save({key: value[key] for key in ('client_id', 'host_id', 'subject', 'email') if key in value})

    def forget(self):
        """Make the next sign-in register a new app; whoever is signed in is signed out first."""
        logout(self)
        with self.locked():
            self.save({key: value for key, value in self.read().items() if key == 'host_id'})

    @staticmethod
    def rotated(value, answer):
        """What is saved after the token endpoint's `answer`: the new tokens, their scopes and end, together."""
        if not answer.get('access_token') or not answer.get('refresh_token'):
            raise ValueError('OpenAI\'s answer has no tokens')
        scopes = str(answer.get('scope') or ' '.join(value.get('scopes', []))).split()
        lifetime = answer.get('expires_in')
        lifetime = lifetime if isinstance(lifetime, (int, float)) and lifetime > 0 else 3600
        return value | dict(access_token=answer['access_token'], refresh_token=answer['refresh_token'], scopes=scopes,
                            saved_at=time.time(), expires_at=time.time() + lifetime,
                            earliest_refresh_at=moment(answer.get('earliest_refresh_at')))

    def refresh(self, margin=RENEW_SECONDS):
        """The saved session with an access token good for `margin` seconds more, renewed if need be."""
        with self.locked():
            value = self.read()
            if not value.get('refresh_token'):
                raise SignInNeeded('nobody has signed in with ChatGPT yet')
            require_plan(value)
            now, expires = time.time(), value.get('expires_at', 0)
            if expires - now > margin or now < min(expires, value.get('earliest_refresh_at') or 0):
                return value
            status, answer = request(TOKEN, dict(
                grant_type='refresh_token', client_id=value['client_id'], refresh_token=value['refresh_token'],
                resource=RESOURCE))
            if status != 200:
                code = failure(answer)
                if code in SIGNED_OUT:
                    self.end(value)
                    raise SignInNeeded(f'the ChatGPT sign-in has ended ({code})')
                raise Unavailable(f'OpenAI did not renew the sign-in ({status} {code})')
            # Saved before anything else can fail: the refresh token before this one is spent.
            value = self.rotated(value, answer)
            self.save(value, publish=False)
            if answer.get('id_token'):
                try:
                    try:
                        claims = identity(answer['id_token'], value['client_id'])
                    except Unavailable:  # OpenAI's keys could not be had just now
                        claims = identity(answer['id_token'], value['client_id'], signed=False)
                    if claims['sub'] != value['subject']:
                        raise ValueError('OpenAI renewed the sign-in for another account')
                except ValueError as error:
                    self.end(value)
                    raise SignInNeeded(f'the ChatGPT sign-in has ended: {error}') from None
            self.save(value)
            require_plan(value)
            return value


def require_plan(value):
    if PLAN_SCOPE not in value.get('scopes', []):
        raise SignInNeeded('the ChatGPT sign-in does not allow the use of the plan; sign in again and allow it')


# ---- signing in
def authorization(value, redirect, state, nonce, verifier):
    """The page the owner signs in on. A first sign-in registers this installation under the app's name."""
    query = dict(response_type='code', redirect_uri=redirect, scope=SCOPES, resource=RESOURCE, state=state, nonce=nonce,
                 code_challenge_method='S256', code_challenge=b64(hashlib.sha256(verifier.encode()).digest()),
                 ext_agent_host_id=value['host_id'], client_id=value.get('client_id') or NEW_CLIENT)
    if not value.get('client_id'):
        query['agent_name_hint'] = APP_NAME
    elif PLAN_SCOPE not in value.get('scopes', [PLAN_SCOPE]):
        query['prompt'] = 'consent'
    if value.get('email'):
        query['login_hint'] = value['email']
    return AUTHORIZE + '?' + urllib.parse.urlencode(query)


def callback(target, state):
    """The parameters of the browser's return, or None when it is not this sign-in's."""
    parts = urllib.parse.urlsplit(target)
    given = {key: values[0] for key, values in urllib.parse.parse_qs(parts.query).items()}
    if parts.path != CALLBACK or not hmac.compare_digest(given.get('state', ''), state):
        return None
    return given


class Return(http.server.ThreadingHTTPServer):
    """Waits on this machine's loopback address for the browser to come back."""
    daemon_threads = True

    def __init__(self, state):
        self.state, self.given, self.arrived = state, None, threading.Event()
        super().__init__(('127.0.0.1', 0), ReturnHandler)

    def accept(self, target):
        given = callback(target, self.state)
        if given is not None and not self.arrived.is_set():
            self.given = given
            self.arrived.set()
        return given is not None


class ReturnHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass  # the request has the code in it

    def do_GET(self):
        mine = self.headers.get('Host') == f'127.0.0.1:{self.server.server_port}' and self.server.accept(self.path)
        text = 'You can close this page and go back to the terminal.' if mine else 'Not found.'
        body = f'<!doctype html><meta charset="utf-8"><title>Agensh</title><p>{text}</p>'.encode()
        self.send_response(200 if mine else 404)
        for name, content in (('Content-Type', 'text/html; charset=utf-8'), ('Content-Length', str(len(body))),
                              ('Cache-Control', 'no-store'), ('Referrer-Policy', 'no-referrer')):
            self.send_header(name, content)
        self.end_headers()
        self.wfile.write(body)


def login(session, show, pasted=None, seconds=SIGN_IN_SECONDS):
    """Sign the owner in and keep the session. `show(url)` puts the page before them; `pasted()`, when given, waits
    for the address the browser ended on, for a browser on another machine, and returns it."""
    with session.locked():
        value = session.read()
        value.setdefault('host_id', 'urn:uuid:' + str(uuid.uuid4()))
        session.save(value)
    state, nonce, verifier = (secrets.token_urlsafe(48) for _ in range(3))
    server = Return(state)
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    try:
        redirect = f'http://127.0.0.1:{server.server_port}{CALLBACK}'
        show(authorization(value, redirect, state, nonce, verifier))
        if pasted is not None:
            def paste():
                while not server.arrived.is_set():
                    address = pasted()
                    if address is None:
                        return
                    if not server.accept(address.strip()):
                        print('That is not the address this sign-in ends on.', file=sys.stderr)
            threading.Thread(target=paste, daemon=True).start()
        if not server.arrived.wait(seconds):
            raise ValueError('nobody signed in in time')
    finally:
        server.shutdown()
        server.server_close()
    given = server.given
    if given.get('error'):
        raise ValueError(f'the sign-in was not completed ({given["error"]})')
    if given.get('iss', ISSUER) != ISSUER or not given.get('code'):
        raise ValueError('the sign-in came back incomplete')
    known, issued = value.get('client_id'), given.get('client_id')
    if (known and issued and issued != known) or not (known or issued) or issued == NEW_CLIENT:
        raise ValueError('the sign-in came back for another registration')
    with session.locked():
        # Kept before the code is used: if that fails, the next sign-in is this registration's again.
        value = session.read() | dict(client_id=known or issued)
        session.save(value)
        status, answer = request(TOKEN, dict(
            grant_type='authorization_code', client_id=value['client_id'], code=given['code'], code_verifier=verifier,
            redirect_uri=redirect, resource=RESOURCE))
        if status != 200:
            raise ValueError(f'OpenAI did not accept the sign-in ({status} {failure(answer)})')
        claims = identity(answer.get('id_token'), value['client_id'], nonce)
        if value.get('subject') and value['subject'] != claims['sub']:
            raise ValueError(f'this installation is registered for {value.get("email") or "another account"}; '
                             'to use another one, sign in with --register-again')
        value = session.rotated(value, answer) | dict(subject=claims['sub'], email=claims.get('email'))
        session.save(value)
        require_plan(value)
        return value


def logout(session):
    """End the sign-in at OpenAI and here. The registration and the host's ID stay for the next one."""
    with session.locked():
        value = session.read()
        if value.get('refresh_token'):
            status, answer = request(REVOKE, dict(token=value['refresh_token'], token_type_hint='refresh_token',
                                                  client_id=value['client_id']))
            if status != 200:
                raise Unavailable(f'OpenAI did not confirm the sign-out ({status} {failure(answer)}); try again, or '
                                  'disconnect the app in ChatGPT\'s settings, under Security and login')
        session.end(value)


def models(value):
    """The names of the models the signed-in account can choose."""
    status, answer = request(RESOURCE + '/models', headers=dict(Authorization='Bearer ' + value['access_token']))
    if status != 200:
        raise Unavailable(f'OpenAI did not list the plan\'s models ({status} {failure(answer)})')
    return [model['slug'] for model in answer.get('models', [])
            if isinstance(model, dict) and model.get('slug') and model.get('visibility', 'list') == 'list']


def ask(value, model):
    """One small request on the plan: whether it can be used, which the list of its models does not say."""
    body = dict(model=model, store=False, stream=True, instructions='Answer with one word.',
                input=[dict(type='message', role='user', content=[dict(type='input_text', text='Say ready.')])])
    request_ = urllib.request.Request(RESOURCE + '/responses', json.dumps(body).encode(), {
        'Authorization': 'Bearer ' + value['access_token'], 'Content-Type': 'application/json',
        'User-Agent': APP_NAME})
    try:
        with _OPENER.open(request_, timeout=ANSWER_SECONDS) as response:
            lines = response.read().splitlines()
    except urllib.error.HTTPError as error:
        with error:
            lines = [b'data: ' + b' '.join(error.read().splitlines())]
    except OSError as error:
        raise Unavailable(f'the plan did not answer: {error}') from None
    problem = ''
    for line in lines:
        try:
            event = json.loads(line[5:]) if line.startswith(b'data:') else {}
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get('type') == 'response.completed':
            return
        response = event.get('response')
        problem = (failure(event) or failure(response if isinstance(response, dict) else {})
                   or str(event.get('code') or event.get('detail') or '') or problem)
    if problem == NOT_ELIGIBLE:
        raise ValueError(
            f'OpenAI does not let this ChatGPT account use its plan in other apps ({problem}). It does not say why: it '
            'can be the plan, the workspace that was chosen at the sign-in, or a policy of OpenAI\'s or the '
            'workspace\'s. Signing in again does not change it; another account or workspace may work (subscription.py '
            'login codex --register-again)')
    raise ValueError(f'the plan did not answer: {problem or "the answer broke off"}')


@contextlib.contextmanager
def keep_fresh(session, log=print, every=60):
    """Keep the access token good for as long as the caller's stacks run, also while no worker asks for anything."""
    session.refresh()
    stop = threading.Event()

    def renew():
        said = type(None)
        while not stop.wait(every):
            try:
                session.refresh()
                problem = None
            except (OSError, ValueError) as error:
                problem = error
            if type(problem) is not said:  # one line for each kind of trouble, and one for its end
                said = type(problem)
                log('[chatgpt-plan] ' + (f'WARNING {problem}; a new sign-in (subscription.py login codex) takes effect '
                                         'at once' if problem else 'the sign-in is good again'))
    thread = threading.Thread(target=renew, daemon=True)
    thread.start()
    try:
        yield session.access
    finally:
        stop.set()
        thread.join(REQUEST_SECONDS + 5)
