"""model_catalog — discovery/fallback paths without live network when mocked."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from meet.config import Settings
from meet.llm_providers import OpenAIOAuthProvider, get_provider
from meet.model_catalog import (
    CODEX_FALLBACK_MODEL,
    _fetch_anthropic_models,
    _merge_models,
    fetch_codex_models,
    get_model_catalog,
)


def _settings(tmp_path: Path, **kwargs) -> Settings:
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    return Settings(data_dir=data, output_dir=tmp_path / "out", **kwargs)


def test_merge_models_discovered_wins_and_appends() -> None:
    base = [{"id": "a", "name": "A", "recommended": True}]
    disc = [
        {"id": "a", "name": "A-new", "recommended": False},
        {"id": "b", "name": "B", "recommended": True},
    ]
    merged = _merge_models(base, disc)
    assert [m["id"] for m in merged] == ["a", "b"]
    assert merged[0]["name"] == "A-new"


def test_get_model_catalog_invalid_provider(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="inválido"):
        get_model_catalog(_settings(tmp_path), "nope")


def test_get_model_catalog_openai_discovery_error_stale_bundled(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    with (
        patch("meet.openai_oauth.load_tokens", return_value={"access": "x", "refresh": "r"}),
        patch("meet.openai_oauth.get_access_token", side_effect=RuntimeError("down")),
    ):
        cat = get_model_catalog(settings, "openai")
    assert cat["stale"] is True
    assert cat["source"] == "bundled"
    assert cat["warning"]
    assert any(m["id"] == CODEX_FALLBACK_MODEL for m in cat["models"])


def test_get_model_catalog_ollama_discovery(tmp_path: Path) -> None:
    settings = _settings(tmp_path, ollama_url="http://ollama.test:11434")
    discovered = [
        {"id": "llama3:8b", "name": "llama3:8b", "recommended": False},
        {"id": "qwen3:14b", "name": "qwen3:14b", "recommended": True},
    ]
    with patch("meet.model_catalog._fetch_ollama_models", return_value=discovered):
        cat = get_model_catalog(settings, "ollama")
    assert cat["source"] == "provider"
    ids = {m["id"] for m in cat["models"]}
    assert "llama3:8b" in ids
    assert "qwen3:14b" in ids


@pytest.mark.parametrize("provider", ["anthropic", "openai"])
@pytest.mark.parametrize("oauth", [False, True])
def test_catalog_and_runtime_agree_without_rewriting_explicit_models(
    tmp_path: Path, provider: str, oauth: bool,
) -> None:
    settings = _settings(
        tmp_path, llm_provider=provider, anthropic_api_key="api-key", openai_api_key="api-key",
    )
    tokens = {"access": "oauth-access"} if oauth else None
    with (
        patch(f"meet.{provider}_oauth.load_tokens", return_value=tokens),
        patch(f"meet.{provider}_oauth.get_access_token", return_value="oauth-access"),
        patch("meet.model_catalog._fetch_anthropic_models", side_effect=OSError("offline")),
        patch("meet.model_catalog._fetch_openai_api_models", side_effect=OSError("offline")),
        patch("meet.model_catalog.fetch_codex_models", side_effect=OSError("offline")),
        patch("meet.llm_providers.fetch_codex_models", side_effect=OSError("offline")),
    ):
        catalog = get_model_catalog(settings, provider)
        runtime = get_provider(settings)
        selected = (
            runtime._resolve_model("oauth-access", tokens)
            if isinstance(runtime, OpenAIOAuthProvider) else runtime._model
        )
        assert selected == catalog["default_model"]
        settings.llm_model = "custom/Exact-Model:revision"
        runtime = get_provider(settings)
        selected = (
            runtime._resolve_model("oauth-access", tokens)
            if isinstance(runtime, OpenAIOAuthProvider) else runtime._model
        )
        assert selected == settings.llm_model


@pytest.mark.parametrize("oauth", [False, True])
def test_anthropic_discovery_auth_pagination_and_new_ids(
    tmp_path: Path, oauth: bool,
) -> None:
    settings = _settings(tmp_path, anthropic_api_key="api-key")
    request = httpx.Request("GET", "https://api.anthropic.com/v1/models")
    pages = [
        httpx.Response(200, request=request, json={
            "data": [{"id": "claude-new-line-9", "display_name": "New model"}],
            "has_more": True, "last_id": "claude-new-line-9",
        }),
        httpx.Response(200, request=request, json={
            "data": [{"id": "claude-custom-snapshot", "display_name": "Snapshot"}],
            "has_more": False,
        }),
    ]
    with (
        patch("meet.anthropic_oauth.load_tokens", return_value={"access": "old"} if oauth else None),
        patch("meet.anthropic_oauth.get_access_token", return_value="oauth-access") as refresh,
        patch("httpx.get", side_effect=pages) as get,
    ):
        catalog = get_model_catalog(settings, "anthropic")
    assert catalog["source"] == "provider"
    assert catalog["stale"] is False
    discovered = {model["id"]: model for model in catalog["models"]}
    assert discovered["claude-new-line-9"]["name"] == "New model"
    assert discovered["claude-custom-snapshot"]["name"] == "Snapshot"
    assert [model["id"] for model in catalog["models"] if model["recommended"]] == [
        catalog["default_model"],
    ]
    first, second = get.call_args_list
    assert first.args == ("https://api.anthropic.com/v1/models",)
    assert first.kwargs["params"] == {"limit": 1000}
    assert second.kwargs["params"]["after_id"] == "claude-new-line-9"
    headers = first.kwargs["headers"]
    assert headers["anthropic-version"] == "2023-06-01"
    if oauth:
        refresh.assert_called_once_with(settings)
        assert headers["Authorization"] == "Bearer oauth-access"
        assert "oauth-2025-04-20" in headers["anthropic-beta"]
        assert "x-api-key" not in headers
        assert catalog["warning"]  # API discovery does not promise subscription access.
    else:
        refresh.assert_not_called()
        assert headers["x-api-key"] == "api-key"
        assert "Authorization" not in headers
        assert catalog["warning"] is None


@pytest.mark.parametrize("failure", ["refresh", "rejected", "empty", "bad-pagination"])
def test_anthropic_discovery_failure_keeps_safe_usable_fallback(
    tmp_path: Path, failure: str,
) -> None:
    settings = _settings(tmp_path, anthropic_api_key="secret-api-key")
    request = httpx.Request("GET", "https://api.anthropic.com/v1/models")
    response = httpx.Response(
        403 if failure == "rejected" else 200,
        request=request,
        json={
            "data": [], "has_more": failure == "bad-pagination",
            "error": {"message": "secret-oauth-token"},
        },
    )
    with (
        patch("meet.anthropic_oauth.load_tokens", return_value={"access": "secret-oauth-token"}),
        patch(
            "meet.anthropic_oauth.get_access_token",
            side_effect=ValueError("secret-oauth-token") if failure == "refresh" else None,
            return_value="secret-oauth-token",
        ),
        patch("httpx.get", return_value=response) as get,
    ):
        catalog = get_model_catalog(settings, "anthropic")
    assert catalog["source"] == "bundled"
    assert catalog["stale"] is True
    assert catalog["warning"]
    assert "secret" not in catalog["warning"]
    assert any(
        model["id"] == catalog["default_model"] and model["recommended"]
        for model in catalog["models"]
    )
    if failure == "refresh":
        get.assert_not_called()


def test_anthropic_discovery_repeated_cursor_fails_instead_of_looping() -> None:
    request = httpx.Request("GET", "https://api.anthropic.com/v1/models")
    response = httpx.Response(200, request=request, json={
        "data": [{"id": "a"}], "has_more": True, "last_id": "a",
    })
    with patch("httpx.get", return_value=response) as get:
        with pytest.raises(ValueError, match="Paginação"):
            _fetch_anthropic_models({})
    assert get.call_count == 2


def test_codex_discovery_filters_and_prioritizes_account_models() -> None:
    from meet.model_catalog import CODEX_CLIENT_VERSION

    request = httpx.Request("GET", "https://chatgpt.com/backend-api/codex/models")
    response = httpx.Response(200, request=request, json={"models": [
        {"slug": "account-secondary", "visibility": "list", "priority": 2},
        {"slug": "hidden", "visibility": "hide", "priority": 0},
        {"slug": "unusable", "visibility": "list", "supported_in_api": False},
        {"slug": "account-first", "visibility": "list", "priority": 1},
    ]})
    with patch("httpx.get", return_value=response) as get:
        models = fetch_codex_models("access", {"account_id": "account"})
    assert [model["id"] for model in models] == ["account-first", "account-secondary"]
    assert models[0]["recommended"] is True
    assert get.call_args.kwargs["params"] == {"client_version": CODEX_CLIENT_VERSION}
    assert get.call_args.kwargs["headers"]["version"] == CODEX_CLIENT_VERSION
    assert get.call_args.kwargs["headers"]["ChatGPT-Account-ID"] == "account"


@pytest.mark.parametrize("discovered", [
    [],
    [{"id": "account-only/custom", "name": "Account model", "recommended": True}],
])
def test_openai_automatic_selection_matches_authoritative_catalog(
    tmp_path: Path, discovered: list[dict],
) -> None:
    settings = _settings(tmp_path, llm_provider="openai", openai_api_key="api-key")
    with (
        patch("meet.openai_oauth.load_tokens", return_value={"access": "access"}),
        patch("meet.openai_oauth.get_access_token", return_value="access"),
        patch("meet.model_catalog.fetch_codex_models", return_value=discovered),
        patch("meet.llm_providers.fetch_codex_models", return_value=discovered) as fetch,
    ):
        catalog = get_model_catalog(settings, "openai")
        runtime = get_provider(settings)
        assert runtime._resolve_model("access", {}) == catalog["default_model"]
        assert runtime._resolve_model("access", {}) == catalog["default_model"]
        fetch.assert_called_once()
        if discovered:
            assert [model["id"] for model in catalog["models"]] == [discovered[0]["id"]]
        else:
            assert catalog["stale"] is True
            assert catalog["warning"]
        settings.llm_model = "manual/Exact"
        assert get_provider(settings)._resolve_model("access", {}) == settings.llm_model
        fetch.assert_called_once()
