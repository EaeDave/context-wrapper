"""Provider-aware LLM model catalog for the web settings UI.

Uses a small bundled fallback plus runtime discovery where the provider exposes
an account-specific catalog. Display names are UI-only; canonical IDs are saved
unchanged in ``Settings.llm_model``.
"""

from __future__ import annotations

from typing import Any

from .config import Settings

CODEX_BACKEND = "https://chatgpt.com/backend-api/codex"
CODEX_CLIENT_VERSION = "0.163.0"
CODEX_FALLBACK_MODEL = "gpt-6.1-sol"
ANTHROPIC_DEFAULT_MODEL = "claude-sonnet-5-5"

ModelOption = dict[str, str | bool]

_BUNDLED_MODELS: dict[str, list[ModelOption]] = {
    "claude-code": [
        {"id": "sonnet", "name": "Claude Sonnet", "recommended": True},
        {"id": "opus", "name": "Claude Opus", "recommended": False},
        {"id": "haiku", "name": "Claude Haiku", "recommended": False},
    ],
    "anthropic": [
        {"id": ANTHROPIC_DEFAULT_MODEL, "name": "Claude Sonnet 5.5", "recommended": True},
        {"id": "claude-opus-5-5", "name": "Claude Opus 5.5", "recommended": False},
        {"id": "claude-haiku-5-5", "name": "Claude Haiku 5.5", "recommended": False},
        {"id": "claude-fable-5-1", "name": "Claude Fable 5.1", "recommended": False},
    ],
    "openai": [
        {"id": CODEX_FALLBACK_MODEL, "name": "GPT-6.1 Sol", "recommended": True},
        {"id": "gpt-6-astra", "name": "GPT-6 Astra", "recommended": False},
        {"id": "gpt-6-sol", "name": "GPT-6 Sol", "recommended": False},
        {"id": "gpt-6-luna", "name": "GPT-6 Luna", "recommended": False},
    ],
    "ollama": [
        {"id": "qwen3:14b", "name": "Qwen 3 14B", "recommended": True},
    ],
}

_DEFAULT_MODELS = {
    "claude-code": "sonnet",
    "anthropic": ANTHROPIC_DEFAULT_MODEL,
    "openai": CODEX_FALLBACK_MODEL,
    "ollama": "qwen3:14b",
}


def _model_option(model_id: str, name: str | None = None) -> ModelOption:
    return {"id": model_id, "name": name or model_id, "recommended": False}


def _merge_models(base: list[ModelOption], discovered: list[ModelOption]) -> list[ModelOption]:
    """Merge by canonical model id; discovered metadata wins without reordering."""
    merged = {str(model["id"]): dict(model) for model in base}
    order = [str(model["id"]) for model in base]
    for model in discovered:
        model_id = str(model["id"])
        if model_id not in merged:
            order.append(model_id)
        merged[model_id] = dict(model)
    return [merged[model_id] for model_id in order]


def fetch_codex_models(access_token: str, tokens: dict[str, Any]) -> list[ModelOption]:
    """Fetch models enabled for the connected ChatGPT/Codex account."""
    import httpx

    headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json",
        "originator": "context-wrapper",
        "User-Agent": "context-wrapper/0.1.0",
        "version": CODEX_CLIENT_VERSION,
    }
    if tokens.get("account_id"):
        headers["ChatGPT-Account-ID"] = str(tokens["account_id"])
    response = httpx.get(
        f"{CODEX_BACKEND}/models",
        params={"client_version": CODEX_CLIENT_VERSION},
        headers=headers,
        timeout=30,
    )
    response.raise_for_status()
    candidates = [
        model
        for model in response.json().get("models", [])
        if (model.get("slug") or model.get("id"))
        and model.get("visibility") == "list"
        and model.get("supported_in_api", True)
    ]
    candidates.sort(key=lambda model: (model.get("priority", 10_000), model.get("slug", "")))
    return [
        {
            "id": str(model.get("slug") or model["id"]),
            "name": str(model.get("display_name") or model.get("name") or model.get("slug") or model["id"]),
            "recommended": index == 0,
        }
        for index, model in enumerate(candidates)
    ]


def _fetch_openai_api_models(api_key: str) -> list[ModelOption]:
    import httpx

    response = httpx.get(
        "https://api.openai.com/v1/models",
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=30,
    )
    response.raise_for_status()
    ids = sorted(
        {
            str(model.get("id"))
            for model in response.json().get("data", [])
            if model.get("id")
            and str(model["id"]).lower().startswith(("gpt-", "chatgpt-", "o1", "o3", "o4"))
        },
        reverse=True,
    )
    return [_model_option(model_id) for model_id in ids]


def _fetch_anthropic_models(headers: dict[str, str]) -> list[ModelOption]:
    import httpx

    models: list[ModelOption] = []
    params: dict[str, str | int] = {"limit": 1000}
    cursors: set[str] = set()
    while True:
        response = httpx.get(
            "https://api.anthropic.com/v1/models",
            headers=headers,
            params=dict(params),
            timeout=30,
        )
        response.raise_for_status()
        page = response.json()
        models.extend(
            _model_option(str(model["id"]), model.get("display_name"))
            for model in page["data"]
            if model.get("id")
        )
        if not page.get("has_more"):
            return models
        cursor = page.get("last_id")
        if not cursor or cursor in cursors:
            raise ValueError("Paginação inválida no catálogo Anthropic.")
        cursors.add(cursor)
        params["after_id"] = cursor


def _fetch_ollama_models(url: str) -> list[ModelOption]:
    import httpx

    response = httpx.get(f"{url.rstrip('/')}/api/tags", timeout=10)
    response.raise_for_status()
    result: list[ModelOption] = []
    for model in response.json().get("models", []):
        model_id = model.get("name") or model.get("model")
        if model_id:
            result.append(
                {
                    "id": str(model_id),
                    "name": str(model.get("name") or model_id),
                    "recommended": str(model_id) == _DEFAULT_MODELS["ollama"],
                }
            )
    return result


def get_model_catalog(settings: Settings, provider: str) -> dict[str, Any]:
    """Return UI-ready models, falling back to bundled entries on discovery errors."""
    provider = provider.strip().lower()
    if provider not in _BUNDLED_MODELS:
        raise ValueError(f"Provider inválido: {provider!r}")

    bundled = [dict(model) for model in _BUNDLED_MODELS[provider]]
    models = bundled
    default_model = _DEFAULT_MODELS[provider]
    source = "bundled"
    stale = False
    warning: str | None = None

    if provider == "openai":
        from . import openai_oauth

        try:
            tokens = openai_oauth.load_tokens(settings)
            if tokens:
                access = openai_oauth.get_access_token(settings)
                discovered = fetch_codex_models(access, tokens)
                if not discovered:
                    raise ValueError("Nenhum modelo disponível no catálogo Codex.")
                models = discovered
                source = "provider"
                default_model = str(discovered[0]["id"])
            elif settings.openai_api_key:
                discovered = _fetch_openai_api_models(settings.openai_api_key)
                if discovered:
                    models = _merge_models(bundled, discovered)
                    source = "provider"
            else:
                warning = "Conecte a OpenAI para carregar os modelos disponíveis na sua conta."
        except Exception:
            stale = True
            warning = "Catálogo OpenAI indisponível; exibindo modelos de referência."
    elif provider == "anthropic":
        from . import anthropic_oauth

        try:
            tokens = anthropic_oauth.load_tokens(settings)
            headers = {"anthropic-version": "2023-06-01"}
            if tokens:
                access = anthropic_oauth.get_access_token(settings)
                headers.update({
                    "Authorization": f"Bearer {access}",
                    "anthropic-beta": "oauth-2025-04-20,claude-code-20250219",
                    "User-Agent": "claude-cli/2.0.0 (external, cli)",
                })
            elif settings.anthropic_api_key:
                headers["x-api-key"] = settings.anthropic_api_key
            if tokens or settings.anthropic_api_key:
                discovered = _fetch_anthropic_models(headers)
                if not discovered:
                    raise ValueError("Nenhum modelo disponível no catálogo Anthropic.")
                models = _merge_models(bundled, discovered)
                source = "provider"
                if tokens:
                    warning = (
                        "Catálogo da API Anthropic; o acesso pela assinatura pode variar. "
                        "Teste o modelo antes de usar."
                    )
        except Exception:
            stale = True
            warning = "Catálogo Anthropic indisponível; exibindo modelos de referência."
    elif provider == "ollama":
        try:
            discovered = _fetch_ollama_models(settings.ollama_url or "http://localhost:11434")
            if discovered:
                models = _merge_models(bundled, discovered)
                source = "provider"
            else:
                warning = "Nenhum modelo instalado no Ollama; você ainda pode informar um ID manualmente."
        except Exception:
            stale = True
            warning = "Ollama indisponível; exibindo o modelo padrão e permitindo ID manual."

    models = [
        {**model, "recommended": str(model["id"]) == default_model}
        for model in models
    ]

    return {
        "provider": provider,
        "default_model": default_model,
        "models": models,
        "source": source,
        "stale": stale,
        "warning": warning,
        "allows_custom": True,
    }
