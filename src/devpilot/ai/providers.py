"""Bounded HTTP inference routing. Prompts are text data; no shell, tools or CLI processes."""

import json
import re
import time

DEFAULTS = {
    "provider": "magpie",
    "magpie_model": "devin/swe-2",
    "magpie_models": ["devin/swe-2"],
    "magpie_default_model": "devin/swe-2",
    "magpie_base_url": "http://127.0.0.1:3425",
    "magpie_api_style": "openai",
    "deepseek_model": "deepseek-flash",
    "zhipu_model": "glm-4.7-flash",
    "custom_model": "glm-5.3",
    "custom_base_url": "",
    "retries": 2,
    "fallback_enabled": False,
}

LEGACY_PROVIDERS = {"codex": "magpie", "devin": "magpie"}
LEGACY_KEYS = ("codex_model", "devin_model")
MODEL_PATTERN = r"[a-z0-9][a-z0-9._-]{0,79}"
EXTENDED_MODEL_PATTERN = r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}"
MODEL_ID_PATTERN = r"[A-Za-z0-9._:/-]{1,200}"
API_PROVIDERS = ("magpie", "deepseek", "zhipu", "custom")
# 网关连接方式属于部署级全局配置，只有公司级字段才随 company_settings 保存。
GLOBAL_KEYS = ("magpie_base_url", "magpie_api_style")
COMPANY_KEYS = tuple(key for key in DEFAULTS if key not in (*GLOBAL_KEYS, "magpie_default_model"))


def normalize_legacy(value):
    """Read-side tolerance: map removed CLI engines to magpie and drop their fields."""
    if not isinstance(value, dict):
        return value
    value = dict(value)
    value["provider"] = LEGACY_PROVIDERS.get(value.get("provider"), value.get("provider"))
    for key in LEGACY_KEYS + GLOBAL_KEYS:
        value.pop(key, None)
    return value


def global_settings(value):
    """Validate the deployment-level magpie gateway connection shared by every company."""
    if not isinstance(value, dict) or set(value) - set(GLOBAL_KEYS):
        raise ValueError("无效网关配置")
    result = {}
    if "magpie_base_url" in value:
        from devpilot.ai.magpie import normalize_base

        result["magpie_base_url"] = normalize_base(value["magpie_base_url"])
    if "magpie_api_style" in value:
        if value["magpie_api_style"] not in ("openai", "anthropic"):
            raise ValueError("无效接口风格")
        result["magpie_api_style"] = value["magpie_api_style"]
    return result


def _validate_model_whitelist(whitelist):
    if (
        not isinstance(whitelist, list)
        or not whitelist
        or len(whitelist) > 50
        or len(set(whitelist)) != len(whitelist)
    ):
        raise ValueError("启用模型白名单需为 1–50 个不重复模型")
    if any(
        not isinstance(item, str) or not re.fullmatch(MODEL_ID_PATTERN, item) for item in whitelist
    ):
        raise ValueError("模型标识只能包含字母、数字和 . _ : / -，长度不超过 200")


def _normalize_endpoints(result):
    if result["custom_base_url"]:
        from devpilot.ai.custom_endpoint import normalize_base

        result["custom_base_url"] = normalize_base(result["custom_base_url"])
    elif result["provider"] == "custom":
        raise ValueError("请输入自定义 API 地址")
    if result["magpie_base_url"]:
        from devpilot.ai.magpie import normalize_base

        result["magpie_base_url"] = normalize_base(result["magpie_base_url"])
    elif result["provider"] == "magpie":
        raise ValueError("请输入 Magpie 网关地址")


def settings(value):
    if not isinstance(value, dict) or set(value) - set(DEFAULTS):
        raise ValueError("无效 AI 设置")
    result = dict(DEFAULTS, **value)
    if result["provider"] not in API_PROVIDERS or type(result["fallback_enabled"]) is not bool:
        raise ValueError("无效引擎或备用引擎设置")
    if result["magpie_api_style"] not in ("openai", "anthropic"):
        raise ValueError("无效接口风格")
    for key in ("deepseek_model", "zhipu_model"):
        if not isinstance(result[key], str) or not re.fullmatch(MODEL_PATTERN, result[key]):
            raise ValueError("模型名称只能包含小写字母、数字、点、下划线和短横线")
    if not isinstance(result["custom_model"], str) or not re.fullmatch(
        EXTENDED_MODEL_PATTERN, result["custom_model"]
    ):
        raise ValueError("模型标识格式无效")
    for key in ("magpie_model", "magpie_default_model"):
        if not isinstance(result[key], str) or not re.fullmatch(MODEL_ID_PATTERN, result[key]):
            raise ValueError("模型标识格式无效")
    _validate_model_whitelist(result["magpie_models"])
    if not isinstance(result["custom_base_url"], str) or not isinstance(
        result["magpie_base_url"], str
    ):
        raise ValueError("API 地址格式无效")
    _normalize_endpoints(result)
    if type(result["retries"]) is not int or not 0 <= result["retries"] <= 2:
        raise ValueError("重试次数限 0–2")
    return result


def redact(message):
    text = str(message)
    text = re.sub(r'https?://[^\s"<>]+', "[链接已隐藏]", text)
    text = re.sub(r"(?i)(bearer|basic)\s+[\w+/=._-]+", r"\1 [已隐藏]", text)
    text = re.sub(
        r'(?i)((?:api[_-]?key|token|password|secret|authorization|code_challenge|code)\s*[=:]\s*["\']?)[^\s,"\'}]+',
        r"\1[已隐藏]",
        text,
    )
    text = re.sub(
        r"""(?i)(["']?(?:access_token|refresh_token|id_token|api_?key|authorization|password|secret)["']?\s*[:=]\s*["']?)[^\s,"'}]+""",
        r"\1[已隐藏]",
        text,
    )
    text = re.sub(r"\b(?:sk-|ghp_|gsk_)[A-Za-z0-9_-]+", "[已隐藏]", text)
    text = re.sub(r"\b[a-fA-F0-9]{32}\.[A-Za-z0-9_-]{16,}\b", "[已隐藏]", text)
    text = re.sub(r"-----BEGIN [\s\S]*?-----END [^-]+-----", "[私钥已隐藏]", text)
    return text[:1600]


class InferenceError(ValueError):
    def __init__(self, message, provider="unknown", exit_code=None):
        raw = str(message).lower()
        rules = [
            (
                "quota_exhausted",
                ("usage_limit", "usagelimit", "quota", "insufficient_quota", "usage limit", "额度"),
            ),
            ("auth_failed", ("unauthorized", "not logged", "authentication", "401")),
            ("model_unavailable", ("model_not_found", "model not found", "unsupported model")),
            ("rate_limited", ("rate_limit", "rate limit", "429")),
            ("timeout", ("timeout", "timed out", "超时")),
            ("network", ("connection", "network", "502", "503", "504", "connect")),
            ("invalid_result", ("schema", "json", "引用", "格式")),
        ]
        self.code = next((code for code, terms in rules if any(t in raw for t in terms)), "unknown")
        self.provider, self.exit_code = provider, exit_code
        self.provider_code = None
        try:
            detail = json.loads(str(message))
            if isinstance(detail, dict):
                code = detail.get("codexErrorInfo") or detail.get("code")
                if isinstance(code, (str, int)):
                    self.provider_code = redact(str(code))[:80]
        except ValueError:
            pass
        delay = re.search(r'(?i)(?:retry_after|retry-after|retry after)["\s:=]+(\d+)', str(message))
        self.retry_after = min(30, int(delay[1])) if delay else None
        self.retryable = self.code in {"rate_limited", "timeout", "network"}
        self.message = redact(message)
        super().__init__(self.message)

    def public(self):
        return {
            "code": self.code,
            "provider": self.provider,
            "exit_code": self.exit_code,
            "provider_code": self.provider_code,
            "retry_after": self.retry_after,
            "retryable": self.retryable,
            "message": self.message,
        }


def _decode_unicode_escape(text, i):
    """Decode a \\u escape at position i; return (char, next_i) or (None, i) if incomplete."""
    if i + 6 > len(text):
        return None, i
    try:
        point = int(text[i + 2 : i + 6], 16)
        if 0xD800 <= point <= 0xDBFF:
            if i + 12 > len(text):
                return None, i
            point2 = int(text[i + 8 : i + 12], 16)
            if text[i + 6 : i + 8] != "\\u" or not 0xDC00 <= point2 <= 0xDFFF:
                return None, i
            return chr(0x10000 + (point - 0xD800) * 1024 + point2 - 0xDC00), i + 12
        if 0xDC00 <= point <= 0xDFFF:
            return None, i
        return chr(point), i + 6
    except ValueError:
        return None, i


def markdown_prefix(text):
    """Decode only a JSON string's available prefix, including split escape sequences."""
    match = re.search(r'"markdown"\s*:\s*"', text)
    if not match:
        return ""
    result, i = [], match.end()
    escapes = {
        "n": "\n",
        "r": "\r",
        "t": "\t",
        "b": "\b",
        "f": "\f",
        '"': '"',
        "\\": "\\",
        "/": "/",
    }
    while i < len(text):
        char = text[i]
        if char == '"':
            break
        if char != "\\":
            result.append(char)
            i += 1
            continue
        if i + 1 >= len(text):
            break
        esc = text[i + 1]
        if esc == "u":
            decoded, advanced = _decode_unicode_escape(text, i)
            if decoded is None:
                break
            result.append(decoded)
            i = advanced
            continue
        if esc not in escapes:
            break
        result.append(escapes[esc])
        i += 2
    return "".join(result)


class Router:
    """Retry the configured HTTP engine. Diagnostics are data, never executable repair instructions."""

    def __init__(self, jobs, job, run_root, policy, call=None, sleep=time.sleep, turn_call=None):
        self.jobs, self.job, self.root, self.policy, self.call, self.sleep = (
            jobs,
            job,
            run_root,
            policy,
            call,
            sleep,
        )
        self.turn_call = turn_call
        if not isinstance(job.get("config", "{}"), str) or len(job.get("config", "{}")) > 2048:
            raise ValueError("无效模型配置快照")
        snapshot = json.loads(job.get("config") or "{}")
        self.credential_revision = snapshot.pop("credential_revision", "")
        snapshot.pop("config_revision", None)
        # 网关连接是部署级配置：快照只固定公司级选项，连接方式以当前全局配置为准。
        gateway = getattr(self.jobs, "gateway", None)
        self.config = settings(
            {**(gateway() if callable(gateway) else {}), **normalize_legacy(snapshot)}
        )
        # Internal inference requests snapshot configuration when claimed, rather than
        # entering the public jobs queue. Bind their API credential at the same point.
        if (
            not self.credential_revision
            and job.get("id", "").startswith("inbox-")
            and self.config["provider"] in API_PROVIDERS
        ):
            self.credential_revision = jobs.settings(company=job["company"])[
                self.config["provider"] + "_credential_revision"
            ]
        self.provider = self.config["provider"]
        self.model_used = None
        self.attempts = []
        self.started = time.monotonic()
        self.last_error = None

    def cancelled(self):
        return self.jobs.cancelled(self.job["id"])

    def emit(self, kind, payload):
        self.jobs.event(self.job["id"], kind, payload)

    def _candidates(self):
        provider = self.provider
        models = [self.config[provider + "_model"]]
        default = self.config.get("magpie_default_model")
        # 模型不存在的明确错误可回退到默认模型；仅当管理员打开回退开关时启用。
        if (
            provider == "magpie"
            and self.config["fallback_enabled"]
            and isinstance(default, str)
            and default
            and default != models[0]
        ):
            models.append(default)
        return models

    def _call_kwargs(self, provider):
        kwargs = {
            "api_key": self.jobs.api_key(
                self.credential_revision, self.job.get("company", "acme-travel"), provider=provider
            )
        }
        if provider == "custom":
            kwargs["base_url"] = self.config["custom_base_url"]
        if provider == "magpie":
            kwargs["base_url"] = self.config["magpie_base_url"]
            kwargs["api_style"] = self.config["magpie_api_style"]
        return kwargs

    def _run(self, models, stage, invoke):
        provider = self.provider
        for index, model in enumerate(models):
            advance = False
            for attempt in range(1, self.config["retries"] + 2):
                if self.cancelled():
                    raise ValueError("任务已取消")
                remaining = 900 - (time.monotonic() - self.started)
                if remaining <= 0:
                    raise InferenceError("任务总处理超时", provider)
                self.emit(
                    "stage",
                    {"stage": stage, "provider": provider, "model": model, "attempt": attempt},
                )
                stamp = time.time()
                try:
                    result = invoke(model, min(180, remaining))
                    self.model_used = model
                    usage = result.pop("_usage", None) if isinstance(result, dict) else None
                    self.attempts.append(
                        {
                            "provider": provider,
                            "model": model,
                            "stage": stage,
                            "attempt": attempt,
                            "at": stamp,
                            "status": "done",
                            "usage": usage,
                        }
                    )
                    self.emit("attempt", self.attempts[-1])
                    return result
                except (InferenceError, OSError) as caught:
                    if self.cancelled():
                        raise ValueError("任务已取消") from None
                    error = (
                        caught
                        if isinstance(caught, InferenceError)
                        else InferenceError(
                            type(caught).__name__ + ": inference transport unavailable", provider
                        )
                    )
                    self.last_error = error.public()
                    self.attempts.append(
                        dict(
                            self.last_error,
                            model=model,
                            stage=stage,
                            attempt=attempt,
                            at=stamp,
                            status="failed",
                        )
                    )
                    self.emit("attempt", self.attempts[-1])
                    self.emit("reset", {"reason": "本次生成未完成，正在处理失败"})
                    if error.code == "model_unavailable" and index + 1 < len(models):
                        self.emit(
                            "fallback",
                            {"from": model, "to": models[index + 1], "reason": error.code},
                        )
                        advance = True
                        break
                    if not error.retryable or attempt > self.config["retries"]:
                        break
                    wait = (
                        error.retry_after
                        if error.retry_after is not None
                        else (2 if attempt == 1 else 8)
                    )
                    self.emit("retry", {"provider": provider, "wait_seconds": wait})
                    for _ in range(wait * 4):
                        if self.cancelled():
                            raise ValueError("任务已取消") from None
                        self.sleep(0.25)
            if not advance:
                break
        failure = InferenceError(json.dumps(self.last_error, ensure_ascii=False), provider)
        failure.code = self.last_error["code"]
        failure.retryable = self.last_error["retryable"]
        failure.provider_code = self.last_error.get("provider_code")
        failure.retry_after = self.last_error.get("retry_after")
        raise failure

    def __call__(self, prompt, schema, *_):
        stage = "select" if {"files", "query"} & schema.get("properties", {}).keys() else "answer"
        provider = self.provider

        def invoke(model, timeout):
            call = self.call
            if call is None:
                from devpilot.ai.chat_completions import invoke_api

                call = invoke_api
            return call(
                provider,
                model,
                self.policy + "\n" + prompt,
                schema,
                self.cancelled,
                self.emit if stage == "answer" else lambda *_: None,
                timeout=timeout,
                **self._call_kwargs(provider),
            )

        return self._run(self._candidates(), stage, invoke)

    def turn(self, messages, tools=None, response_format=None, stage="agent"):
        """One native function-calling round through the configured HTTP engine."""
        provider = self.provider
        system = [{"role": "system", "content": self.policy}] if self.policy else []

        def invoke(model, timeout):
            call = self.turn_call
            if call is None:
                from devpilot.ai.chat_completions import invoke_turn

                call = invoke_turn
            return call(
                provider,
                model,
                system + list(messages),
                tools,
                self.cancelled,
                timeout=timeout,
                response_format=response_format,
                **self._call_kwargs(provider),
            )

        result = self._run(self._candidates(), stage, invoke)
        # _run 会把 _usage 摘到 attempts；工具循环仍需要按轮累加，这里补回。
        if isinstance(result, dict):
            result["_usage"] = self.attempts[-1].get("usage")
        return result
