"""LLM client: LLM_MODE, circuit breaker, health check, env timeouts."""
from unittest import mock

import pytest
import requests

from app import ai, config


from pydantic import BaseModel


class Reply(BaseModel):
    ok: bool


READER = {"provider": "openai", "model": "m", "url": "http://llm:8080/v1"}


def resp(code=200, body='{"choices":[{"message":{"content":"{\\"ok\\": true}"}}]}'):
    r = mock.Mock(status_code=code)
    r.json.return_value = __import__("json").loads(body)
    r.raise_for_status.side_effect = requests.HTTPError("x") if code >= 400 else None
    return r


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    ai.breaker.ok()
    monkeypatch.setattr(config, "LLM_MODE", "local")
    monkeypatch.setattr(config, "LLM_BREAKER_FAILS", 3)
    monkeypatch.setattr(config, "LLM_BREAKER_COOLDOWN", 300)
    yield
    ai.breaker.ok()


def test_success_and_env_timeouts(monkeypatch):
    monkeypatch.setattr(config, "LLM_CONNECT_TIMEOUT", 1.5)
    monkeypatch.setattr(config, "LLM_TIMEOUT", 42.0)
    with mock.patch("requests.post", return_value=resp()) as post:
        assert ai.openai_chat(READER, "s", "u", Reply).ok is True
    assert post.call_args.kwargs["timeout"] == (1.5, 42.0)


def test_breaker_opens_then_skips_calls():
    with mock.patch("requests.post", side_effect=requests.ConnectionError()) as post:
        for _ in range(3):
            with pytest.raises(ai.LLMDown):
                ai.openai_chat(READER, "s", "u", Reply)
        with pytest.raises(ai.LLMBreakerOpen) as e:
            ai.openai_chat(READER, "s", "u", Reply)
        assert post.call_count == 3  # the 4th made no network call
    assert isinstance(e.value, ai.LLMUnusable)  # extract() turns this into "Needs review"


def test_breaker_half_open_after_cooldown_and_5xx_counts(monkeypatch):
    t = [0.0]
    monkeypatch.setattr(ai, "breaker", ai.Breaker(clock=lambda: t[0]))
    with mock.patch("requests.post", return_value=resp(503)):
        for _ in range(3):
            with pytest.raises(ai.LLMDown):
                ai.openai_chat(READER, "s", "u", Reply)
    with pytest.raises(ai.LLMBreakerOpen):
        ai.openai_chat(READER, "s", "u", Reply)
    t[0] = 301
    with mock.patch("requests.post", return_value=resp()):
        assert ai.openai_chat(READER, "s", "u", Reply).ok
    assert ai.breaker.state() == {"open": False, "failures": 0}


def test_4xx_does_not_trip_breaker():
    with mock.patch("requests.post", return_value=resp(400)):
        for _ in range(5):
            with pytest.raises(ai.LLMUnusable):
                ai.openai_chat(READER, "s", "u", Reply)
    assert not ai.breaker.state()["open"]


def test_mode_off_never_calls(monkeypatch):
    monkeypatch.setattr(config, "LLM_MODE", "off")
    with mock.patch("requests.post") as post, mock.patch("requests.get") as get:
        with pytest.raises(ai.LLMUnusable):
            ai.openai_chat(READER, "s", "u", Reply)
        assert ai.health()["ok"] is False
    post.assert_not_called()
    get.assert_not_called()


def test_remote_needs_explicit_url(monkeypatch):
    monkeypatch.setattr(config, "LLM_MODE", "remote")
    monkeypatch.setattr(config, "LLM_URL", "http://llm:8080/v1")
    with mock.patch("app.db.setting", return_value="openai"):
        with pytest.raises(RuntimeError, match="WG_IP"):
            ai.resolve(None)
    monkeypatch.setattr(config, "LLM_URL", "http://10.77.0.2:8080/v1")
    with mock.patch("app.db.setting", side_effect=lambda c, k: "openai" if k == "ai_provider" else "m"):
        assert ai.resolve(None)["url"].startswith("http://10.77.0.2")


def test_health():
    with mock.patch("requests.get", return_value=mock.Mock(status_code=200)) as get:
        h = ai.health("http://10.77.0.2:8080/v1")
    assert h["ok"] and get.call_args.args[0] == "http://10.77.0.2:8080/health"
    with mock.patch("requests.get", side_effect=requests.ConnectTimeout()):
        assert ai.health()["ok"] is False
    with mock.patch("requests.get", return_value=mock.Mock(status_code=503)):
        assert ai.health()["detail"] == "HTTP 503"
