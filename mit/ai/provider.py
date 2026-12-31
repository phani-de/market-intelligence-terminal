"""Model providers behind one small interface.

Default: a free local model through Ollama (https://ollama.com) on 127.0.0.1.
No paid service is wired in. Another provider can be added by implementing
`complete_json`; the agents don't change.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request


class Provider:
    name = "none"

    def available(self) -> bool:
        return False

    def complete_json(self, system: str, user: str) -> dict:
        raise RuntimeError("no AI model configured")

    def status(self) -> dict:
        return {"provider": self.name, "available": self.available(), "detail": "AI model turned off"}


class NoProvider(Provider):
    pass


class OllamaProvider(Provider):
    name = "ollama"

    def __init__(self, url: str = "http://127.0.0.1:11434", model: str = "qwen2.5:7b", timeout: int = 180):
        if not (url.startswith("http://127.0.0.1") or url.startswith("http://localhost")):
            raise ValueError("Ollama must run on this computer (127.0.0.1 or localhost)")
        self.url, self.model, self.timeout = url.rstrip("/"), model, timeout
        self._checked, self._ok, self._detail = 0.0, False, ""

    def _check(self):
        if time.time() - self._checked < 30:
            return
        self._checked = time.time()
        try:
            with urllib.request.urlopen(self.url + "/api/tags", timeout=3) as r:
                tags = json.load(r)
            names = {m.get("name", "") for m in tags.get("models", [])}
            self._ok = self.model in names or f"{self.model}:latest" in names
            self._detail = "ready" if self._ok else f"Ollama is running but model {self.model} is not pulled (ollama pull {self.model})"
        except (urllib.error.URLError, OSError, ValueError):
            self._ok, self._detail = False, "Ollama is not running on this computer"

    def available(self) -> bool:
        self._check()
        return self._ok

    def status(self) -> dict:
        self._check()
        return {"provider": "ollama", "model": self.model, "available": self._ok, "detail": self._detail}

    def complete_json(self, system: str, user: str) -> dict:
        body = json.dumps({"model": self.model, "stream": False, "format": "json",
                           "options": {"temperature": 0.1},
                           "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
        req = urllib.request.Request(self.url + "/api/chat", data=body.encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            out = json.load(r)
        text = out.get("message", {}).get("content", "")
        return json.loads(text)


class FakeProvider(Provider):
    """For tests: returns canned answers, records prompts."""
    name = "fake"

    def __init__(self, answers: dict | None = None):
        self.answers = answers or {}
        self.prompts: list[tuple[str, str]] = []

    def available(self) -> bool:
        return True

    def complete_json(self, system: str, user: str) -> dict:
        self.prompts.append((system, user))
        for key, ans in self.answers.items():
            if key in system:
                return ans
        return {}


def from_settings(s) -> Provider:
    if s.ai_provider == "ollama":
        return OllamaProvider(s.ollama_url, s.ollama_model, s.ai_timeout)
    return NoProvider()
