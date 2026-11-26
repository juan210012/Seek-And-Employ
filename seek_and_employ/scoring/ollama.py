"""Scores with a local model through Ollama (http://localhost:11434), so there
are no usage limits. Ollama's `format` option constrains the reply to the JSON
schema; replies are still checked and retried once if invalid."""

from __future__ import annotations

import json

import requests


class OllamaError(RuntimeError):
    pass


class OllamaBackend:
    def __init__(self, model: str, url: str = "http://localhost:11434", num_ctx: int = 12288,
                 think=False, timeout: int = 600, keep_alive: str = "30m"):
        self.model = model
        self.name = f"ollama:{model}"   # stored in scores.model
        self.url = url.rstrip("/")
        self.num_ctx = num_ctx
        self.think = think
        self.timeout = timeout
        self.keep_alive = keep_alive

    def score(self, system_prompt: str, message: str, schema: dict) -> dict:
        last_error = None
        for _ in range(2):
            try:
                resp = requests.post(f"{self.url}/api/chat", timeout=self.timeout, json={
                    "model": self.model,
                    "stream": False,
                    "format": schema,
                    "think": self.think,
                    "keep_alive": self.keep_alive,
                    "messages": [{"role": "system", "content": system_prompt},
                                 {"role": "user", "content": message}],
                    "options": {"temperature": 0, "num_ctx": self.num_ctx},
                })
            except requests.ConnectionError:
                raise OllamaError(f"can't reach Ollama at {self.url}; is the Ollama app running?") from None
            data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
            if resp.status_code != 200 or "error" in data:
                raise OllamaError(f"Ollama error: {data.get('error') or resp.text[:300]}")
            if data.get("prompt_eval_count", 0) >= self.num_ctx:
                raise OllamaError(f"prompt filled the {self.num_ctx}-token context; raise num_ctx")
            try:
                result = json.loads((data.get("message") or {}).get("content") or "")
                _check(result, schema)
                return result
            except (ValueError, TypeError) as e:
                last_error = e
        raise OllamaError(f"invalid reply after retry: {last_error}")


def _check(result: dict, schema: dict):
    if not isinstance(result, dict):
        raise ValueError("reply is not a JSON object")
    missing = [k for k in schema["required"] if k not in result]
    if missing:
        raise ValueError(f"missing fields: {missing}")
    for key, spec in schema["properties"].items():
        if "enum" in spec and result.get(key) not in spec["enum"]:
            raise ValueError(f"{key}={result.get(key)!r} not one of {spec['enum']}")
    int(result["score"])
