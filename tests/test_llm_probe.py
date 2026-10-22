"""Model probes exercise generation without changing the saved selection."""

from __future__ import annotations

import json
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from meet.config import Settings, local_settings_path, save_local_settings
from meet.web.app import create_app


@pytest.fixture()
def probe_client(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path, llm_provider="openai", llm_model="saved-model")
    save_local_settings({"llm_provider": settings.llm_provider, "llm_model": settings.llm_model}, settings)
    monkeypatch.setattr("meet.web.app.load_settings", lambda: settings)
    with TestClient(create_app()) as client:
        yield client, settings


def test_probe_rejects_unavailable_unsaved_model_without_changing_settings(probe_client):
    client, settings = probe_client
    before = local_settings_path(settings).read_bytes()

    def generate(url, *, json, **kwargs):
        if json["model"] == "unavailable-model":
            return httpx.Response(404, json={"error": "model unavailable"}, request=httpx.Request("POST", url))
        return httpx.Response(200, json={"message": {"content": "OK"}}, request=httpx.Request("POST", url))

    with patch("httpx.post", side_effect=generate):
        result = client.post("/api/settings/llm/test", json={
            "provider": "ollama", "model": "unavailable-model",
        })

    assert result.status_code == 200
    assert result.json()["ok"] is False
    assert "model unavailable" in result.json()["detail"]
    assert result.json()["response"] == ""
    assert local_settings_path(settings).read_bytes() == before
    assert (settings.llm_provider, settings.llm_model) == ("openai", "saved-model")


def test_automatic_probe_uses_current_catalog_not_saved_selection(probe_client):
    client, settings = probe_client
    before = local_settings_path(settings).read_bytes()

    def generate(url, *, json, **kwargs):
        if json["model"] != "available-from-account":
            return httpx.Response(404, json={"error": "model unavailable"}, request=httpx.Request("POST", url))
        return httpx.Response(200, json={"message": {"content": "  OK\n"}}, request=httpx.Request("POST", url))

    with (
        patch("meet.web.app.get_model_catalog", return_value={"default_model": "available-from-account"}),
        patch("httpx.post", side_effect=generate),
    ):
        result = client.post("/api/settings/llm/test", json={"provider": "ollama", "model": ""})

    data = result.json()
    assert data["ok"] is True
    assert data["model"] == "available-from-account"
    assert data["response"] == "OK"
    assert local_settings_path(settings).read_bytes() == before
    assert settings.llm_model == "saved-model"


@pytest.mark.parametrize("text", ["", " \n\t "])
def test_probe_does_not_report_success_without_text(probe_client, text):
    client, _ = probe_client
    response = httpx.Response(200, json={"message": {"content": text}})
    with patch("httpx.post", return_value=response):
        result = client.post("/api/settings/llm/test", json={"provider": "ollama", "model": "available"})
    assert result.json()["ok"] is False
    assert result.json()["response"] == ""


@pytest.mark.parametrize("fails", [False, True])
def test_probe_redacts_credentials_from_upstream_output(probe_client, fails):
    client, settings = probe_client
    settings.openai_api_key = "opaque-private-credential"
    secret = settings.openai_api_key
    response = httpx.Response(
        404 if fails else 200,
        json={"error": secret} if fails else {"message": {"content": secret}},
        request=httpx.Request("POST", "http://localhost:11434/api/chat"),
    )
    with patch("httpx.post", return_value=response):
        result = client.post("/api/settings/llm/test", json={"provider": "ollama", "model": "available"})
    assert result.json()["ok"] is not fails
    assert secret not in json.dumps(result.json())
    assert "[redigido]" in json.dumps(result.json())


def test_probe_rejects_non_llm_provider(probe_client):
    client, _ = probe_client
    result = client.post("/api/settings/llm/test", json={"provider": "hf", "model": "anything"})
    assert result.status_code == 400
