"""Bounded, non-persistent checks using the administrator's current inputs."""

import json
import re
import time

import httpx

from devpilot.ai.catalog import model_rows
from devpilot.ai.chat_completions import ENDPOINTS


def _test_result(result, operation, provider, key, pattern, anthropic):
    if operation == "models":
        models = model_rows(result.get("data", []), pattern=pattern)
        if provider == "custom":
            models = [
                {"id": row["id"], "name": row["id"]} for row in models if key not in row["id"]
            ]
        return {
            "ok": bool(models),
            "models": models,
            "message": "模型列表已读取" if models else "模型列表为空",
        }
    if anthropic:
        if not isinstance(result, dict) or result.get("error") or not result.get("content"):
            return {"ok": False, "message": "服务未返回有效的模型响应，请检查模型和账号权限"}
        return {"ok": True, "message": "连接成功，Key 和模型调用已通过"}
    if not isinstance(result, dict) or result.get("error") or not result.get("choices"):
        return {"ok": False, "message": "服务未返回有效的模型响应，请检查模型和账号权限"}
    return {"ok": True, "message": "连接成功，Key 和模型调用已通过"}


def _status_error(status, provider):
    detail = {
        401: "Key 无效或未获授权",
        403: "无权访问此模型或接口",
        404: "模型或接口不存在",
        402: "余额或额度不足",
        429: "请求受限，请稍后重试",
    }.get(status, "服务返回错误")
    if status == 401 and provider == "zhipu":
        detail += "；请检查是否使用智谱标准 API Key，Coding Plan Key 不适用"
    return f"{detail}（HTTP {status}）"


def _resolve_key(jobs, company, body, provider):
    key = body.get("api_key", "")
    if not isinstance(key, str):
        raise ValueError("API Key 格式无效")
    config = None
    if not key:
        config = jobs.settings(company=company)
        if not config[provider + "_key_configured"]:
            raise ValueError("请输入 API Key，或先保存对应的 Key")
        key = jobs.api_key(config[provider + "_credential_revision"], company, provider)
    minimum = 1 if provider == "magpie" else 8
    if not minimum <= len(key) <= 512 or any(ord(c) < 33 or ord(c) > 126 for c in key):
        raise ValueError(f"API Key 必须为 {minimum}–512 位可见英文字符，不含空白")
    return key, config


def _test_endpoint(jobs, company, body, provider, operation, config, key):
    extra_headers = {}
    extensions = {}
    headers = {"Authorization": "Bearer " + key}
    anthropic = False
    if provider == "custom":
        from devpilot.ai.custom_endpoint import pinned_endpoint

        base = body.get("base_url") or jobs.settings(company=company)["custom_base_url"]
        url, host, sni = pinned_endpoint(
            base, "models" if operation == "models" else "chat/completions"
        )
        extra_headers = {"Host": host}
        extensions = {"sni_hostname": sni}
    elif provider == "magpie":
        from devpilot.ai.magpie import normalize_base

        if config is None:
            config = jobs.settings(company=company)
        base = normalize_base(body.get("base_url") or config["magpie_base_url"])
        style = body.get("api_style") or config.get("magpie_api_style", "openai")
        if style not in ("openai", "anthropic"):
            raise ValueError("无效接口风格")
        anthropic = operation == "test" and style == "anthropic"
        if operation == "models":
            url = base + "/v1/models"
        elif anthropic:
            url = base + "/v1/messages"
            headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
        else:
            url = base + "/v1/chat/completions"
    else:
        url = "https://api.deepseek.com/models" if operation == "models" else ENDPOINTS[provider][0]
    return url, headers, extra_headers, extensions, anthropic


def check(jobs, company, body):
    provider = body.get("provider")
    if provider not in ("deepseek", "zhipu", "custom", "magpie"):
        raise ValueError("当前仅支持测试 API 引擎")
    operation = body.get("operation")
    if operation not in ("test", "models") or (operation == "models" and provider == "zhipu"):
        raise ValueError("该引擎不支持此操作")
    model = body.get("model", "")
    pattern = (
        r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}"
        if provider in ("custom", "magpie")
        else r"[a-z0-9][a-z0-9._-]{0,79}"
    )
    if operation == "test" and (not isinstance(model, str) or not re.fullmatch(pattern, model)):
        raise ValueError("模型标识格式无效")
    key, config = _resolve_key(jobs, company, body, provider)
    url, headers, extra_headers, extensions, anthropic = _test_endpoint(
        jobs, company, body, provider, operation, config, key
    )
    if anthropic:
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": "Reply OK."}],
            "max_tokens": 32,
            "stream": False,
        }
    else:
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": "Reply OK."}],
            "max_tokens": 32,
            "stream": False,
        }
    try:
        deadline = time.monotonic() + 30
        with (
            httpx.Client(
                trust_env=False, follow_redirects=False, timeout=httpx.Timeout(20, connect=10)
            ) as client,
            client.stream(
                "GET" if operation == "models" else "POST",
                url,
                headers={**headers, **extra_headers},
                extensions=extensions,
                **({"json": payload} if operation == "test" else {}),
            ) as response,
        ):
            if response.status_code != 200:
                return {"ok": False, "message": _status_error(response.status_code, provider)}
            raw = bytearray()
            for chunk in response.iter_bytes():
                if time.monotonic() > deadline:
                    return {"ok": False, "message": "连接超时，请检查网络后重试"}
                raw.extend(chunk)
                if len(raw) > 1024 * 1024:
                    return {"ok": False, "message": "服务响应过大"}
        result = json.loads(raw)
        return _test_result(result, operation, provider, key, pattern, anthropic)
    except httpx.TimeoutException:
        return {"ok": False, "message": "连接超时，请检查网络后重试"}
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        return {"ok": False, "message": "连接失败或服务响应无效，请检查网络和配置"}
