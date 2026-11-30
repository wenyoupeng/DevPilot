"""Read-only model discovery while the inference worker is idle; no prompt turns."""

import json
import re
import time

import httpx


def model_rows(items, id_key="id", label_key="name", pattern="[a-z0-9][a-z0-9._-]{0,79}"):
    result = {}
    for row in items:
        if not isinstance(row, dict):
            continue
        ident = row.get(id_key)
        if isinstance(ident, str) and re.fullmatch(pattern, ident):
            result[ident] = {"id": ident, "name": str(row.get(label_key) or ident)[:120]}
        if len(result) >= 1000:
            break
    return list(result.values())


def fetch_models(url, key, deadline):
    with httpx.Client(trust_env=False, follow_redirects=False, timeout=10) as client:
        with client.stream("GET", url, headers={"Authorization": "Bearer " + key}) as response:
            if response.status_code != 200:
                raise ValueError("目录获取失败")
            raw = b""
            for chunk in response.iter_bytes():
                if time.monotonic() > deadline:
                    raise ValueError("目录读取超时")
                raw += chunk
                if len(raw) > 1024 * 1024:
                    raise ValueError("目录体积超限")
    return json.loads(raw).get("data", [])


def refresh_models(jobs, company="acme-travel"):
    for provider in ("magpie", "deepseek", "zhipu"):
        try:
            if provider == "zhipu":
                from devpilot.ai.zhipu import documented_models

                models = documented_models()
                source = "official_docs"
            else:
                source = "official_api"
                config = jobs.settings(company=company)
                if not config[provider + "_key_configured"]:
                    jobs.save_models(
                        provider,
                        {"models": [], "error": "请先保存 API Key，再刷新模型目录"},
                        company,
                    )
                    continue
                key = jobs.api_key(
                    config[provider + "_credential_revision"], company, provider=provider
                )
                if provider == "deepseek":
                    url = "https://api.deepseek.com/models"
                    pattern = "[a-z0-9][a-z0-9._-]{0,79}"
                else:
                    from devpilot.ai.magpie import normalize_base

                    url = normalize_base(config["magpie_base_url"]) + "/v1/models"
                    pattern = "[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}"
                models = model_rows(fetch_models(url, key, time.monotonic() + 25), pattern=pattern)
            if not models:
                raise ValueError("目录为空")
            jobs.save_models(provider, {"models": models, "error": None, "source": source}, company)
        except (ValueError, OSError, KeyError, TypeError, AttributeError, httpx.HTTPError):
            old = jobs.models(company).get(provider, {})
            jobs.save_models(
                provider,
                {
                    "models": old.get("models", []),
                    "error": "模型目录刷新失败；已保留上次目录，可填写模型标识后重试",
                    "source": old.get("source"),
                },
                company,
            )
