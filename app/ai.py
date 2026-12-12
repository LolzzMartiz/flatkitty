"""Which invoice reader to use, and local Ollama management (status, model download) for the Setup page."""
import json
import threading
import time

import requests

from . import config, db

_pull = {"model": None, "status": None, "done": 0, "total": 0, "error": None, "running": False}
_lock = threading.Lock()


def anthropic_key():
    try:
        return config.ANTHROPIC_KEY_FILE.read_text().strip() or None
    except FileNotFoundError:
        return None


def ollama_models():
    """Installed model names, or None when Ollama isn't running."""
    try:
        r = requests.get(f"{config.OLLAMA_URL}/api/tags", timeout=3)
        r.raise_for_status()
        return [m["name"] for m in r.json().get("models", [])]
    except requests.RequestException:
        return None


def has_model(installed, model):
    names = set(installed or [])
    return model in names or (":" not in model and f"{model}:latest" in names)


class LLMUnusable(RuntimeError):
    """The model answered, but not with usable JSON (empty reply, e.g. a "thinking" model spent its tokens): the email
    is saved as "needs review" instead of being retried forever."""


class LLMTimeout(LLMUnusable):
    """The local model didn't answer within LLM_TIMEOUT: the email is saved as "needs review" instead."""


class LLMDown(RuntimeError):
    """The local model's server can't be reached (stopped, or the llm compose profile is off)."""


class LLMBreakerOpen(LLMUnusable):
    """The breaker is open after repeated failures: no call is made, and the email is saved as "needs review"."""


class Breaker:
    """Circuit breaker: `fails` consecutive transport failures open it for `cooldown` seconds; after that one probe
    call is let through (half-open) and a success closes it."""

    def __init__(self, clock=time.monotonic):
        self._clock, self._lock = clock, threading.Lock()
        self.failures, self.opened_at, self.probing = 0, None, False

    def before(self):
        with self._lock:
            if self.opened_at is None:
                return
            left = config.LLM_BREAKER_COOLDOWN - (self._clock() - self.opened_at)
            if left > 0 or self.probing:
                raise LLMBreakerOpen(f"AI is busy, try again later (paused {max(left, 0):.0f}s after repeated failures)")
            self.probing = True

    def ok(self):
        with self._lock:
            self.failures, self.opened_at, self.probing = 0, None, False

    def fail(self):
        with self._lock:
            self.failures += 1
            self.probing = False
            if self.failures >= config.LLM_BREAKER_FAILS:
                self.opened_at = self._clock()

    def state(self):
        with self._lock:
            return {"open": self.opened_at is not None, "failures": self.failures}


breaker = Breaker()


def _base_url(url=None):
    return (url or config.LLM_URL).rstrip("/").removesuffix("/v1")


def health(url=None):
    """GET /health on the llama-server (200 when ready, 503 while the model loads). Never raises."""
    if config.LLM_MODE == "off":
        return {"mode": "off", "ok": False, "detail": "LLM_MODE=off", "breaker": breaker.state()}
    try:
        r = requests.get(_base_url(url) + "/health", timeout=(config.LLM_CONNECT_TIMEOUT, config.LLM_HEALTH_TIMEOUT))
        ok, detail = r.status_code == 200, f"HTTP {r.status_code}"
    except requests.RequestException as e:
        ok, detail = False, type(e).__name__
    return {"mode": config.LLM_MODE, "ok": ok, "detail": detail, "breaker": breaker.state()}


def openai_chat(reader, system, user, schema, max_tokens=1000, timeout=None):
    """One call to an OpenAI-compatible chat endpoint (llama.cpp `llama-server`, Ollama /v1, vLLM...). The JSON
    schema constrains decoding (llama.cpp turns it into a grammar), so the reply parses into `schema`."""
    url = (reader.get("url") or config.LLM_URL).rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {config.LLM_API_KEY}"} if config.LLM_API_KEY else {}
    body = {"model": reader.get("model") or config.LLM_MODEL, "temperature": 0, "max_tokens": max_tokens, "stream": False,
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": schema.__name__, "schema": schema.model_json_schema(), "strict": True}},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    # server-specific knobs, e.g. {"reasoning_effort": "none"} for thinking models; never the prompt or the schema
    body.update({k: v for k, v in config.LLM_EXTRA.items() if k not in ("messages", "response_format")})
    if config.LLM_MODE == "off":
        raise LLMUnusable("AI is switched off (LLM_MODE=off)")
    breaker.before()
    read_timeout = timeout or config.LLM_TIMEOUT
    try:
        r = requests.post(url, json=body, headers=headers, timeout=(config.LLM_CONNECT_TIMEOUT, read_timeout))
        if r.status_code >= 500:
            raise requests.ConnectionError(f"HTTP {r.status_code}")
        r.raise_for_status()
    except requests.Timeout as e:
        breaker.fail()
        raise LLMTimeout(f"local model timed out after {read_timeout:.0f}s") from e
    except requests.ConnectionError as e:
        breaker.fail()
        raise LLMDown(f"local model unreachable at {url}") from e
    except requests.RequestException as e:  # a 4xx is our bad request, not an outage: no breaker, no retry
        breaker.ok()
        raise LLMUnusable(f"local model rejected the request ({type(e).__name__})") from e
    breaker.ok()
    try:
        content = r.json()["choices"][0]["message"].get("content") or ""
        return schema.model_validate_json(content)
    except (ValueError, KeyError, IndexError, TypeError) as e:  # pydantic's ValidationError is a ValueError
        raise LLMUnusable(f"local model returned no usable JSON ({type(e).__name__})") from e


def resolve(con):
    """Config for extract.extract(), or None for rules-only. Raises when the chosen reader is unavailable,
    so the sync marks those emails as errors and retries them instead of guessing."""
    provider = db.setting(con, "ai_provider")
    if config.LLM_MODE == "off":
        return None
    if provider == "openai":
        if config.LLM_MODE == "remote" and "://llm:" in config.LLM_URL:
            raise RuntimeError("LLM_MODE=remote needs LLM_URL pointing at the LLM node (http://<WG_IP>:8080/v1)")
        return {"provider": "openai", "model": db.setting(con, "ollama_model") or config.LLM_MODEL, "url": config.LLM_URL}
    if provider == "anthropic" and not config.ALLOW_CLOUD_LLM:
        return None
    if provider == "ollama":
        model = db.setting(con, "ollama_model")
        installed = ollama_models()
        if installed is None:
            raise RuntimeError("Ollama isn't running (start it with: brew services start ollama)")
        if not has_model(installed, model):
            raise RuntimeError(f"Local model {model} isn't downloaded yet (Setup → Local AI)")
        return {"provider": "ollama", "model": model}
    if provider == "anthropic":
        key = anthropic_key()
        return {"provider": "anthropic", "key": key} if key else None
    return None


def status(con):
    installed = ollama_models()
    model = db.setting(con, "ollama_model")
    with _lock:
        pull = dict(_pull)
    return {"provider": db.setting(con, "ai_provider"), "model": model, "ollama_running": installed is not None,
            "installed": installed or [], "model_ready": has_model(installed, model),
            "choices": [{"name": n, "label": l} for n, l in config.OLLAMA_MODELS],
            "anthropic_key": bool(anthropic_key()) and config.ALLOW_CLOUD_LLM, "pull": pull,
            "llm_url": config.LLM_URL if db.setting(con, "ai_provider") == "openai" else None,
            "llm_mode": config.LLM_MODE, "llm_breaker": breaker.state()}


def start_pull(model):
    with _lock:
        if _pull["running"]:
            return False
        _pull.update(model=model, status="starting", done=0, total=0, error=None, running=True)
    threading.Thread(target=_pull_worker, args=(model,), daemon=True).start()
    return True


def _pull_worker(model):
    try:
        with requests.post(f"{config.OLLAMA_URL}/api/pull", json={"model": model, "stream": True},
                           stream=True, timeout=(5, 600)) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if not line:
                    continue
                ev = json.loads(line)
                with _lock:
                    if "error" in ev:
                        _pull["error"] = ev["error"]
                    _pull["status"] = ev.get("status", _pull["status"])
                    if ev.get("total"):
                        _pull["total"], _pull["done"] = ev["total"], ev.get("completed", 0)
    except requests.RequestException as e:
        with _lock:
            _pull["error"] = f"Couldn't reach Ollama: {e}"
    finally:
        with _lock:
            _pull["running"] = False


def structured(reader, system, user, schema, max_tokens=1000, num_ctx=None):
    """One call that returns an instance of the pydantic `schema` (Ollama's `format` constrains decoding to it)."""
    if reader["provider"] == "openai":
        return openai_chat(reader, system, user, schema, max_tokens=max_tokens)
    if reader["provider"] == "ollama":
        r = requests.post(f"{config.OLLAMA_URL}/api/chat", timeout=300, json={
            "model": reader["model"], "stream": False, "format": schema.model_json_schema(),
            "keep_alive": config.OLLAMA_KEEP_ALIVE, "options": {"temperature": 0, "num_ctx": num_ctx or config.OLLAMA_NUM_CTX},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
        r.raise_for_status()
        return schema.model_validate_json(r.json()["message"]["content"])
    import anthropic
    resp = anthropic.Anthropic(api_key=reader["key"], max_retries=3).messages.parse(
        model=config.ANTHROPIC_MODEL, max_tokens=max_tokens, system=system, output_format=schema,
        messages=[{"role": "user", "content": user}])
    if resp.parsed_output is None:
        raise ValueError(f"no structured output (stop_reason={resp.stop_reason})")
    return resp.parsed_output
