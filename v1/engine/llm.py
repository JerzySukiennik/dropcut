"""Dropcut Claude calls: key rotation, JSON-schema answers, images and optional web search."""
import base64
import json
import os
import time
from pathlib import Path

import anthropic

import host

MODEL = os.environ.get('DROPCUT_MODEL', 'claude-opus-5-5')
KEYS = [k for k in os.environ.get('ANTHROPIC_API_KEYS', os.environ.get('ANTHROPIC_API_KEY', '')).split(',') if k]
USAGE = {'calls': 0, 'input': 0, 'output': 0}
PRICE = {'claude-opus-5-5': (4.0, 20.0), 'claude-fable-5-2': (8.0, 40.0), 'claude-sonnet-5-5': (2.0, 10.0), 'claude-haiku-5-5': (0.1, 0.5)}
SEARCH = {'type': 'web_search_20260209', 'name': 'web_search', 'max_uses': 5}


def image(path):
    data = Path(path).read_bytes()
    media = 'image/png' if str(path).lower().endswith('.png') else 'image/jpeg'
    return {'type': 'image', 'source': {'type': 'base64', 'media_type': media, 'data': base64.standard_b64encode(data).decode()}}


def cost():
    pin, pout = PRICE.get(MODEL, (4.0, 20.0))
    return USAGE['input'] / 1e6 * pin + USAGE['output'] / 1e6 * pout


def once(client, system, messages, schema, effort, max_tokens, tools):
    cfg = {'effort': effort}
    if schema:
        cfg['format'] = {'type': 'json_schema', 'schema': schema}
    kw = dict(model=MODEL, max_tokens=max_tokens, system=system, messages=messages, output_config=cfg,
              betas=['server-side-fallback-2026-07-01'], fallbacks='default')
    if tools:
        kw['tools'] = tools
    with client.beta.messages.stream(**kw) as s:
        return s.get_final_message()


def ask(system, content, schema=None, effort='medium', max_tokens=32000, tools=None):
    if not KEYS:
        raise RuntimeError('no ANTHROPIC_API_KEYS: run through `keys run anthropic -- ...` or put them in studio.env')
    if isinstance(content, str):
        content = [{'type': 'text', 'text': content}]
    messages = [{'role': 'user', 'content': content}]
    last = None
    for i in range(2 * len(KEYS)):
        client = anthropic.Anthropic(api_key=KEYS[i % len(KEYS)], max_retries=2, timeout=900)
        try:
            msg = once(client, system, messages, schema, effort, max_tokens, tools)
            for _ in range(4):
                if msg.stop_reason != 'pause_turn':
                    break
                messages = messages + [{'role': 'assistant', 'content': msg.content}]
                USAGE['input'] += msg.usage.input_tokens
                USAGE['output'] += msg.usage.output_tokens
                msg = once(client, system, messages, schema, effort, max_tokens, tools)
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError, anthropic.RateLimitError) as e:
            last = e
            if i % len(KEYS) == len(KEYS) - 1:
                time.sleep(5)
            continue
        except anthropic.APIStatusError as e:
            if e.status_code >= 500 and i < 2 * len(KEYS) - 1:
                last = e
                time.sleep(4)
                continue
            raise
        USAGE['calls'] += 1
        USAGE['input'] += msg.usage.input_tokens + (msg.usage.cache_read_input_tokens or 0) + (msg.usage.cache_creation_input_tokens or 0)
        USAGE['output'] += msg.usage.output_tokens
        if msg.stop_reason == 'refusal':
            raise RuntimeError(f'model declined the request: {getattr(msg.stop_details, "explanation", "")}')
        if msg.stop_reason == 'max_tokens':
            raise RuntimeError('answer was cut off at max_tokens')
        text = ''.join(b.text for b in msg.content if b.type == 'text')
        return json.loads(text) if schema else text
    raise last


def obj(props, required=None):
    return {'type': 'object', 'properties': props, 'required': required or list(props), 'additionalProperties': False}


def arr(items):
    return {'type': 'array', 'items': items}


STR, NUM, BOOL = {'type': 'string'}, {'type': 'number'}, {'type': 'boolean'}


def enum(*values):
    return {'type': 'string', 'enum': list(values)}
