"""What the model proxy does differently when the team runs on its owner's ChatGPT plan (UPSTREAM_PLAN_TOKEN_FILE).

OpenAI's rules for these requests: https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations.md
and errors-and-recovery.md beside it. The proxy adds the owner's access token to the requests of this team's Codex
workers, to OpenAI and for nothing else: no other endpoint, no /raw route.
"""

import json
import os
import re
import threading
import time

UPSTREAM = 'https://api.openai.com'
ENDPOINTS = {'POST': '/v1/responses', 'GET': '/v1/models'}
# Fields the plan refuses in a request. A value of the proxy's own (an output limit) goes with the workers'.
REFUSED_FIELDS = ('background', 'conversation', 'max_output_tokens', 'max_tool_calls', 'metadata', 'moderation',
                  'multi_agent', 'previous_response_id', 'prompt', 'prompt_cache_retention', 'safety_identifier',
                  'temperature', 'top_logprobs', 'top_p', 'truncation', 'user')
LIMIT_CODES = ('subscription_sharing_usage_limit_exceeded',
               'subscription_sharing_workplace_individual_usage_limit_exceeded')
# OpenAI asks an app to pause at the plan's limit and does not say when the limit ends: one request finds out, this
# often. The others wait this long for how it fares before the next one tries.
PAUSE_SECONDS = 300
TRY_SECONDS = 30
# What a stream may say before the model says anything, or before the event that ends it with the reason.
PREAMBLE = ('', 'error', 'response.created', 'response.in_progress', 'response.metadata', 'response.queued')
PREAMBLE_BYTES = 8 * 1024 * 1024  # its first event repeats the request's instructions and tools
EVENT_END = re.compile(rb'\r?\n\r?\n')


def allowed(method, target):
    return ENDPOINTS.get(method) == target.split('?', 1)[0].rstrip('/')


def fit_request(payload):
    """Make a Responses request one the plan takes; whether anything changed."""
    changed = False
    for name in REFUSED_FIELDS:
        if name in payload:
            del payload[name]
            changed = True
    for name, value in (('store', False), ('stream', True)):
        if payload.get(name) is not value:
            payload[name] = value
            changed = True
    return changed


def event_data(raw):
    """The JSON object of an event of a stream, or of a whole body; {} when it is neither."""
    lines = [line[5:] for line in raw.splitlines() if line.startswith(b'data:')]
    try:
        value = json.loads(b'\n'.join(lines) if lines else raw)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def reached_limit(raw):
    """Whether an answer's body, or an event of a stream, reports that the plan's limit is reached. The report's own
    fields are read: a model may write the same words in its text."""
    if not any(code.encode() in raw for code in LIMIT_CODES):
        return False
    value = event_data(raw)
    response = value.get('response')
    for holder in (value, response if isinstance(response, dict) else {}):
        error = holder.get('error')
        if (error.get('code') if isinstance(error, dict) else error) in LIMIT_CODES:
            return True
    return value.get('type') == 'error' and value.get('code') in LIMIT_CODES


def opening(read):
    """The start of a streamed answer, up to its first event of substance, and whether that says that the plan's
    limit is reached. `read()` gives the next bytes, b'' at the end. None of it has been passed on: the request can
    still be sent again."""
    head, start = b'', 0
    while len(head) < PREAMBLE_BYTES and (chunk := read()):
        head += chunk
        while end := EVENT_END.search(head, start):
            event, start = head[start:end.end()], end.end()
            if reached_limit(event):
                return head, True
            if event_data(event).get('type', '') not in PREAMBLE:
                return head, False
    return head, reached_limit(head[start:])


class Plan:
    """The access token, which the owner's side renews every hour, and what the whole team waits for: the end of the
    plan's limit, or a new sign-in."""

    def __init__(self, path, log=print, pause=PAUSE_SECONDS, poll=1.0):
        self.path, self.log, self.pause, self.poll = path, log, pause, poll
        self.until, self.signed_in = 0.0, True
        self.lock = threading.Lock()

    def token(self):
        """The current access token; None when there is none, or it has expired. Read for each request, because the
        file is replaced while the team works."""
        try:
            with open(self.path) as stream:
                token, expires = stream.read().split()
            return token if float(expires) - time.time() > 10 else None
        except (OSError, ValueError):
            return None

    def ready(self, wanted, asks=True):
        """The access token, once the plan can take a request; None when the request is no longer `wanted()`. One that
        `asks` a model waits for the end of the plan's limit, and may be the one that finds out."""
        while True:
            token = self.token()
            with self.lock:
                if self.signed_in != bool(token):
                    self.signed_in = bool(token)
                    self.log('[chatgpt-plan] the sign-in is good again' if token else
                             '[chatgpt-plan] the sign-in has run out: the team\'s requests wait for a new one '
                             '(core/scripts/subscription.py login codex, on the host)')
                now = time.monotonic()
                if token and (self.until <= now or not asks):
                    if self.until and asks:
                        self.until = now + TRY_SECONDS
                    return token
            if not wanted():
                return None
            time.sleep(self.poll)

    def limited(self):
        """The plan's limit is reached: the team pauses."""
        with self.lock:
            now = time.monotonic()
            if self.until <= now + TRY_SECONDS:
                self.log('[chatgpt-plan] the plan\'s usage limit is reached: the team\'s requests wait, and one tries '
                         f'again in {self.pause:.0f} seconds (https://chatgpt.com/settings/usage)')
            self.until = now + self.pause

    def answered(self):
        """The model answers: the limit, if there was one, is over."""
        with self.lock:
            if self.until:
                self.log('[chatgpt-plan] the plan answers again')
            self.until = 0.0


def from_environment(log):
    path = os.environ.get('UPSTREAM_PLAN_TOKEN_FILE', '').strip()
    return Plan(path, log) if path else None
