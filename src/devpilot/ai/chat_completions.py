"""Official DeepSeek / Zhipu / custom / magpie Chat Completions, bounded SSE, no tool execution or redirects."""

import json
import re
import time

import httpx
from jsonschema import ValidationError, validate

from devpilot.ai.providers import InferenceError, markdown_prefix, redact

ENDPOINTS = {
    "deepseek": ("https://api.deepseek.com/chat/completions", "DeepSeek"),
    "zhipu": ("https://open.bigmodel.cn/api/paas/v4/chat/completions", "智谱"),
    "custom": ("", "自定义 API"),
    "magpie": ("", "Magpie 网关"),
}

ANTHROPIC_CODES = {
    "authentication_error": "auth_failed",
    "permission_error": "auth_failed",
    "rate_limit_error": "rate_limited",
    "overloaded_error": "network",
    "not_found_error": "model_unavailable",
    "invalid_request_error": "invalid_result",
    "request_too_large": "invalid_result",
    "billing_error": "quota_exhausted",
}


def _zhipu_classify(result, business):
    if business in {"1000", "1001", "1003", "1005"}:
        result.code = "auth_failed"
        result.retryable = False
    elif business in {"1302", "1305"}:
        result.code = "rate_limited"
        result.retryable = True
    elif business == "1313":
        result.code = "fair_usage_restricted"
        result.retryable = False


def response_error(provider, status, raw, api_key, retry_after=""):
    """Keep official business codes, but never trust an upstream error as secret-free."""
    message = ""
    business = ""
    try:
        error = json.loads(raw).get("error", {})
        if isinstance(error, dict):
            if isinstance(error.get("message"), str):
                message = redact(error["message"].replace(api_key, "[Key已隐藏]"))
            code = error.get("code")
            if isinstance(code, (str, int)) and str(code).isalnum() and len(str(code)) <= 40:
                business = str(code)
    except (ValueError, AttributeError):
        pass
    label = ENDPOINTS[provider][1]
    summary = label + " HTTP " + str(status)
    if status == 402 or (
        provider == "zhipu"
        and business
        in {"1113", "1308", "1309", "1310", "1314", "1316", "1317", "1318", "1319", "1320", "1321"}
    ):
        summary += " quota exhausted"
    elif provider == "zhipu" and business == "1211":
        summary += " model_not_found"
    elif provider == "zhipu" and business in {"1220", "1311", "1315"}:
        summary += " unsupported model or product permission"
    if retry_after.isdigit():
        summary += " retry_after=" + str(min(30, int(retry_after)))
    result = InferenceError(summary + (": " + message if message else ""), provider)
    # Business codes also arrive inside HTTP 200 SSE frames. Classification must
    # not depend on the outer status or translated free-form error text.
    if provider == "zhipu":
        _zhipu_classify(result, business)
    result.provider_code = business or None
    return result


def anthropic_error(provider, status, raw, api_key):
    """Anthropic-style {"error":{"type","message"}} bodies and SSE error frames."""
    message = ""
    kind = ""
    try:
        error = json.loads(raw).get("error", {})
        if isinstance(error, dict):
            if isinstance(error.get("message"), str):
                message = redact(error["message"].replace(api_key, "[Key已隐藏]"))
            typed = error.get("type")
            if isinstance(typed, str) and re.fullmatch(r"[a-z_]{1,40}", typed):
                kind = typed
    except (ValueError, AttributeError):
        pass
    label = ENDPOINTS[provider][1]
    result = InferenceError(
        label + " HTTP " + str(status) + (": " + message if message else ""), provider
    )
    if kind in ANTHROPIC_CODES:
        result.code = ANTHROPIC_CODES[kind]
        result.retryable = result.code in {"rate_limited", "network", "timeout"}
    result.provider_code = kind or None
    return result


def emit_delta(text, emitted, emit):
    prefix = markdown_prefix(text)
    if prefix.startswith(emitted) and len(prefix) > len(emitted):
        emit("delta", {"text": prefix[len(emitted) :]})
        return prefix
    return emitted


def _payload(provider, model, prompt, schema):
    payload = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": prompt
                + "\n只输出 JSON，遵循以下 JSON Schema：\n"
                + json.dumps(schema, ensure_ascii=False),
            }
        ],
        "response_format": {"type": "json_object"},
        "thinking": {"type": "disabled"},
        "max_tokens": 8192,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if provider == "custom":
        # 自定义端点能力未知：可选字段一律不发，保证旧方案路径行为不变。
        payload.pop("thinking")
        payload.pop("response_format")
        payload.pop("stream_options")
    if provider == "magpie":
        payload.pop("thinking")
    return payload


def _append_piece(text, piece, label, provider):
    text += piece
    if len(text.encode()) > 180000:
        raise InferenceError(label + " JSON output limit exceeded", provider)
    return text


def _sse_data_line(line, label, provider):
    if len(line) > 65536:
        raise InferenceError(label + " SSE line limit exceeded", provider)
    if not line.startswith(b"data:"):
        return None
    return line[5:].strip()


def _guard_stream(cancelled, deadline, provider, label):
    if cancelled():
        raise InferenceError("任务已取消", provider)
    if time.monotonic() > deadline:
        raise InferenceError(label + " 响应超时", provider)


def _error_body(response, cancelled, deadline, provider, label):
    raw = b""
    for chunk in response.iter_bytes():
        _guard_stream(cancelled, deadline, provider, label)
        raw += chunk[: max(0, 8192 - len(raw))]
        if len(raw) >= 8192:
            break
    return raw


def _frame_piece(data, provider, api_key):
    """Parse one SSE data frame; return (piece, usage, finish_reason), piece None when no choices."""
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ValueError("Invalid SSE frame")
    if value.get("error"):
        raise response_error(provider, 200, data, api_key)
    usage = value["usage"] if isinstance(value.get("usage"), dict) else None
    choices = value.get("choices") or []
    if not choices:
        return None, usage, None
    if not isinstance(choices, list) or not isinstance(choices[0], dict):
        raise ValueError("Invalid choices")
    choice = choices[0]
    reason = choice.get("finish_reason") or None
    delta = choice.get("delta") or {}
    if not isinstance(delta, dict):
        raise ValueError("Invalid delta")
    piece = delta.get("content") or ""
    if not isinstance(piece, str):
        raise ValueError("Invalid content")
    return piece, usage, reason


def _consume_stream(response, cancelled, deadline, provider, label, api_key, emit):
    text = emitted = ""
    buffer = b""
    total = 0
    completed = False
    reason = None
    usage = None
    for chunk in response.iter_bytes():
        _guard_stream(cancelled, deadline, provider, label)
        total += len(chunk)
        buffer += chunk
        if total > 2 * 1024 * 1024:
            raise InferenceError(label + " SSE output limit exceeded", provider)
        while b"\n" in buffer:
            line, buffer = buffer.split(b"\n", 1)
            line = line.strip()
            if len(line) > 65536:
                raise InferenceError(label + " SSE line limit exceeded", provider)
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                completed = True
                break
            piece, frame_usage, frame_reason = _frame_piece(data, provider, api_key)
            if frame_usage is not None:
                usage = frame_usage
            if piece is None:
                continue
            reason = frame_reason or reason
            text += piece
            if len(text.encode()) > 180000:
                raise InferenceError(label + " JSON output limit exceeded", provider)
            emitted = emit_delta(text, emitted, emit)
        if completed:
            break
        if len(buffer) > 65536:
            raise InferenceError(label + " SSE line limit exceeded", provider)
    return text, completed, reason, usage


def _stream_request(
    body,
    url,
    api_key,
    extra_headers,
    extensions,
    transport,
    timeout,
    deadline,
    provider,
    label,
    cancelled,
    emit,
    schema,
):
    try:
        with (
            httpx.Client(
                trust_env=False,
                follow_redirects=False,
                transport=transport,
                timeout=httpx.Timeout(min(10, timeout), connect=min(10, timeout)),
            ) as client,
            client.stream(
                "POST",
                url,
                headers={"Authorization": "Bearer " + api_key, **extra_headers},
                json=body,
                extensions=extensions,
            ) as response,
        ):
            if response.status_code != 200:
                # Only a bounded, scrubbed error message; never raw bodies or headers.
                raw = _error_body(response, cancelled, deadline, provider, label)
                raise response_error(
                    provider,
                    response.status_code,
                    raw,
                    api_key,
                    response.headers.get("retry-after", ""),
                )
            text, completed, reason, usage = _consume_stream(
                response, cancelled, deadline, provider, label, api_key, emit
            )
        if not completed or reason != "stop":
            raise InferenceError(
                label + " response incomplete: " + str(reason).replace(api_key, "[Key已隐藏]"),
                provider,
            )
        result = json.loads(text)
        validate(result, schema)
        if isinstance(usage, dict):
            result["_usage"] = usage
        return result
    except httpx.TimeoutException:
        raise InferenceError(label + " request timeout", provider) from None
    except httpx.HTTPError:
        raise InferenceError(label + " network error", provider) from None
    except (ValueError, KeyError, TypeError, UnicodeError, ValidationError) as error:
        if isinstance(error, InferenceError):
            raise
        raise InferenceError(label + " JSON Schema 校验失败", provider) from None


def invoke_api(
    provider,
    model,
    prompt,
    schema,
    cancelled,
    emit,
    timeout=180,
    api_key=None,
    transport=None,
    base_url=None,
    api_style="openai",
):
    if provider not in ENDPOINTS:
        raise ValueError("无效 API 引擎")
    url, label = ENDPOINTS[provider]
    if not api_key:
        raise InferenceError("API Key 未配置", provider)
    extra_headers = {}
    extensions = {}
    if provider == "custom":
        from devpilot.ai.custom_endpoint import pinned_endpoint

        try:
            url, host, sni = pinned_endpoint(base_url, "chat/completions")
        except ValueError as error:
            raise InferenceError(str(error), provider) from None
        extra_headers = {"Host": host}
        extensions = {"sni_hostname": sni}
    if provider == "magpie":
        from devpilot.ai.magpie import normalize_base

        try:
            base = normalize_base(base_url)
        except ValueError as error:
            raise InferenceError(str(error), provider) from None
        if api_style == "anthropic":
            return invoke_anthropic(
                provider,
                model,
                prompt,
                schema,
                cancelled,
                emit,
                timeout=timeout,
                api_key=api_key,
                transport=transport,
                base_url=base,
            )
        url = base + "/v1/chat/completions"
    deadline = time.monotonic() + timeout
    payload = _payload(provider, model, prompt, schema)

    try:
        return _stream_request(
            payload,
            url,
            api_key,
            extra_headers,
            extensions,
            transport,
            timeout,
            deadline,
            provider,
            label,
            cancelled,
            emit,
            schema,
        )
    except InferenceError as error:
        # Some gateways/upstreams reject optional request fields; degrade once per
        # named field. The Schema stays embedded in the prompt and local validation
        # is unchanged, usage capture stays best-effort.
        degraded = dict(payload)
        if "stream_options" in degraded and "stream_options" in error.message.lower():
            degraded.pop("stream_options")
        if (
            provider == "magpie"
            and "response_format" in degraded
            and "response_format" in error.message.lower()
        ):
            degraded.pop("response_format")
        if degraded != payload:
            return _stream_request(
                degraded,
                url,
                api_key,
                extra_headers,
                extensions,
                transport,
                timeout,
                deadline,
                provider,
                label,
                cancelled,
                emit,
                schema,
            )
        raise


def _anthropic_event(data, provider, api_key):
    """Parse one anthropic SSE frame -> (kind, piece, stop_reason, usage_update, usage_start)."""
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ValueError("Invalid SSE frame")
    kind = value.get("type")
    if kind == "error":
        raise anthropic_error(provider, 200, data, api_key)
    piece = stop = usage_update = usage_start = None
    if kind == "content_block_delta":
        delta = value.get("delta") or {}
        if not isinstance(delta, dict):
            raise ValueError("Invalid delta")
        piece = delta.get("text") if delta.get("type") == "text_delta" else ""
        if not isinstance(piece, str):
            raise ValueError("Invalid content")
    elif kind == "message_delta":
        stop = (value.get("delta") or {}).get("stop_reason") or None
        delta_usage = value.get("usage") or {}
        if isinstance(delta_usage, dict):
            usage_update = delta_usage
    elif kind == "message_start":
        raw_usage = (value.get("message") or {}).get("usage")
        if isinstance(raw_usage, dict):
            usage_start = dict(raw_usage)
    return kind, piece, stop, usage_update, usage_start


def _consume_anthropic_stream(response, cancelled, deadline, provider, label, api_key, emit):
    text = emitted = ""
    buffer = b""
    total = 0
    completed = False
    reason = None
    usage = None
    for chunk in response.iter_bytes():
        _guard_stream(cancelled, deadline, provider, label)
        total += len(chunk)
        buffer += chunk
        if total > 2 * 1024 * 1024:
            raise InferenceError(label + " SSE output limit exceeded", provider)
        while b"\n" in buffer:
            line, buffer = buffer.split(b"\n", 1)
            line = line.strip()
            data_line = _sse_data_line(line, label, provider)
            if data_line is None:
                continue
            kind, piece, stop, usage_update, usage_start = _anthropic_event(
                line[5:].strip(), provider, api_key
            )
            if piece is not None:
                text = _append_piece(text, piece, label, provider)
                emitted = emit_delta(text, emitted, emit)
            if stop:
                reason = stop
            if usage_update is not None and isinstance(usage, dict):
                usage.update(usage_update)
            if usage_start is not None:
                usage = usage_start
            if kind == "message_stop":
                completed = True
                break
        if completed:
            break
        if len(buffer) > 65536:
            raise InferenceError(label + " SSE line limit exceeded", provider)
    return text, completed, reason, usage


def invoke_anthropic(
    provider,
    model,
    prompt,
    schema,
    cancelled,
    emit,
    timeout=180,
    api_key=None,
    transport=None,
    base_url=None,
):
    """Anthropic-compatible POST {base}/v1/messages via the magpie gateway."""
    label = ENDPOINTS[provider][1]
    url = base_url + "/v1/messages"
    deadline = time.monotonic() + timeout
    payload = {
        "model": model,
        "max_tokens": 8192,
        "stream": True,
        "messages": [
            {
                "role": "user",
                "content": prompt
                + "\n只输出 JSON，遵循以下 JSON Schema：\n"
                + json.dumps(schema, ensure_ascii=False),
            }
        ],
    }
    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    try:
        with (
            httpx.Client(
                trust_env=False,
                follow_redirects=False,
                transport=transport,
                timeout=httpx.Timeout(min(10, timeout), connect=min(10, timeout)),
            ) as client,
            client.stream("POST", url, headers=headers, json=payload) as response,
        ):
            if response.status_code != 200:
                raw = _error_body(response, cancelled, deadline, provider, label)
                raise anthropic_error(provider, response.status_code, raw, api_key)
            text, completed, reason, usage = _consume_anthropic_stream(
                response, cancelled, deadline, provider, label, api_key, emit
            )
        if not completed or reason != "end_turn":
            raise InferenceError(
                label + " response incomplete: " + str(reason).replace(api_key, "[Key已隐藏]"),
                provider,
            )
        result = json.loads(text)
        validate(result, schema)
        if isinstance(usage, dict):
            result["_usage"] = {
                "prompt_tokens": usage.get("input_tokens"),
                "completion_tokens": usage.get("output_tokens"),
                "total_tokens": (usage.get("input_tokens") or 0)
                + (usage.get("output_tokens") or 0),
            }
        return result
    except httpx.TimeoutException:
        raise InferenceError(label + " request timeout", provider) from None
    except httpx.HTTPError:
        raise InferenceError(label + " network error", provider) from None
    except (ValueError, KeyError, TypeError, UnicodeError, ValidationError) as error:
        if isinstance(error, InferenceError):
            raise
        raise InferenceError(label + " JSON Schema 校验失败", provider) from None


def _valid_tool_call(item):
    """Structural check of one tool_call entry; the caller enforces the whitelist."""
    if not isinstance(item, dict) or item.get("type") != "function":
        return False
    function = item.get("function")
    return (
        isinstance(item.get("id"), str)
        and 1 <= len(item["id"]) <= 128
        and re.fullmatch(r"[A-Za-z0-9_.-]+", item["id"]) is not None
        and isinstance(function, dict)
        and isinstance(function.get("name"), str)
        and 1 <= len(function["name"]) <= 64
        and re.fullmatch(r"[A-Za-z0-9_-]+", function["name"]) is not None
        and (
            (
                isinstance(function.get("arguments"), str)
                and len(function["arguments"].encode()) <= 65536
            )
            or (
                isinstance(function.get("arguments"), dict)
                and len(json.dumps(function["arguments"]).encode()) <= 65536
            )
        )
    )


def _turn_result(data):
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ValueError("Invalid choices")
    choice = choices[0]
    message = choice.get("message")
    if not isinstance(message, dict):
        raise ValueError("Invalid message")
    content = message.get("content")
    if content is not None and (not isinstance(content, str) or len(content.encode()) > 180000):
        raise ValueError("Invalid content")
    calls = message.get("tool_calls") or []
    if (
        not isinstance(calls, list)
        or len(calls) > 20
        or not all(_valid_tool_call(c) for c in calls)
    ):
        raise ValueError("Invalid tool_calls")
    parsed = [
        {
            "id": c["id"],
            "name": c["function"]["name"],
            "arguments": (
                c["function"]["arguments"]
                if isinstance(c["function"]["arguments"], str)
                else json.dumps(c["function"]["arguments"], ensure_ascii=False)
            ),
        }
        for c in calls
    ]
    usage = data.get("usage")
    return {
        "content": content,
        "tool_calls": parsed,
        "finish_reason": choice.get("finish_reason"),
        "_usage": usage if isinstance(usage, dict) else None,
    }


def _check_turn_response(response, provider, label, api_key, cancelled):
    if response.status_code != 200:
        raise response_error(
            provider,
            response.status_code,
            response.content[:8192],
            api_key,
            response.headers.get("retry-after", ""),
        )
    if len(response.content) > 1024 * 1024:
        raise InferenceError(label + " response limit exceeded", provider)
    if cancelled():
        raise InferenceError("任务已取消", provider)


def _turn_body(model, messages, tools, response_format):
    if not isinstance(messages, list) or not messages or len(messages) > 200:
        raise ValueError("无效消息列表")
    body = {"model": model, "messages": messages, "max_tokens": 8192, "stream": False}
    if tools:
        if not isinstance(tools, list) or len(tools) > 20:
            raise ValueError("无效工具定义")
        body["tools"] = tools
        body["tool_choice"] = "auto"
    if response_format:
        body["response_format"] = response_format
    return body


def _turn_endpoint(provider, url, base_url):
    extra_headers = {}
    extensions = {}
    if provider == "custom":
        from devpilot.ai.custom_endpoint import pinned_endpoint

        try:
            url, host, sni = pinned_endpoint(base_url, "chat/completions")
        except ValueError as error:
            raise InferenceError(str(error), provider) from None
        extra_headers = {"Host": host}
        extensions = {"sni_hostname": sni}
    if provider == "magpie":
        from devpilot.ai.magpie import normalize_base

        try:
            url = normalize_base(base_url) + "/v1/chat/completions"
        except ValueError as error:
            raise InferenceError(str(error), provider) from None
    return url, extra_headers, extensions


def invoke_turn(
    provider,
    model,
    messages,
    tools,
    cancelled,
    timeout=180,
    api_key=None,
    transport=None,
    base_url=None,
    response_format=None,
    api_style="openai",
):
    """One non-streaming chat.completions round with optional native tool calling.

    Returns {'content', 'tool_calls', 'finish_reason', '_usage'} where
    tool_calls entries are {'id', 'name', 'arguments'} (arguments stays a JSON
    string for the whitelist dispatcher to validate). Raises InferenceError.
    """
    if provider not in ENDPOINTS:
        raise ValueError("无效 API 引擎")
    if api_style == "anthropic":
        # Anthropic tool_use/tool_result 消息结构与 OpenAI 不同；如实报不支持，不伪造。
        error = InferenceError("该引擎的 Anthropic 风格接口暂未支持 Agent 工具轮次", provider)
        error.code = "invalid_result"
        error.retryable = False
        raise error
    if not api_key:
        raise InferenceError("API Key 未配置", provider)
    url, label = ENDPOINTS[provider]
    url, extra_headers, extensions = _turn_endpoint(provider, url, base_url)
    body = _turn_body(model, messages, tools, response_format)
    time.monotonic() + timeout
    try:
        with httpx.Client(
            trust_env=False,
            follow_redirects=False,
            transport=transport,
            timeout=httpx.Timeout(timeout, connect=min(10, timeout)),
        ) as client:
            if cancelled():
                raise InferenceError("任务已取消", provider)
            response = client.post(
                url,
                headers={"Authorization": "Bearer " + api_key, **extra_headers},
                json=body,
                extensions=extensions,
            )
            _check_turn_response(response, provider, label, api_key, cancelled)
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError("Invalid response")
            if data.get("error"):
                raise response_error(provider, 200, response.content[:8192], api_key)
            return _turn_result(data)
    except httpx.TimeoutException:
        raise InferenceError(label + " request timeout", provider) from None
    except httpx.HTTPError:
        raise InferenceError(label + " network error", provider) from None
    except (ValueError, KeyError, TypeError, UnicodeError) as error:
        if isinstance(error, InferenceError):
            raise
        raise InferenceError(label + " 响应格式无效", provider) from None
