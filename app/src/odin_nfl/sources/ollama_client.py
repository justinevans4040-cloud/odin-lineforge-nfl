from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Any

DEFAULT_MODEL = os.environ.get('ODIN_OLLAMA_MODEL', 'ministral-3:3b')
OLLAMA_URL = os.environ.get('ODIN_OLLAMA_URL', 'http://127.0.0.1:11434')


def ollama_generate_json(
    prompt: str,
    *,
    model: str | None = None,
    timeout: float = 180.0,
    num_predict: int = 1024,
) -> tuple[dict[str, Any] | None, str | None]:
    body = json.dumps(
        {
            'model': model or DEFAULT_MODEL,
            'prompt': prompt,
            'stream': False,
            'format': 'json',
            'options': {'temperature': 0, 'num_predict': num_predict},
        }
    ).encode()
    req = urllib.request.Request(
        f'{OLLAMA_URL}/api/generate',
        data=body,
        headers={'Content-Type': 'application/json'},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.load(resp)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        return None, f'ollama_unreachable: {exc}'

    raw = (data.get('response') or '').strip()
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed, None
    except json.JSONDecodeError:
        pass
    match = re.search(r'\{.*\}', raw, re.DOTALL)
    if not match:
        return None, f'ollama_bad_json: {raw[:200]}'
    try:
        parsed = json.loads(match.group())
    except json.JSONDecodeError:
        return None, f'ollama_bad_json: {raw[:200]}'
    return parsed if isinstance(parsed, dict) else None, None
