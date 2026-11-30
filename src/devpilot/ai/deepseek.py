"""Compatibility entry point for the bounded official DeepSeek transport."""

from devpilot.ai.chat_completions import invoke_api

URL = "https://api.deepseek.com/chat/completions"


def invoke_deepseek(
    provider, model, prompt, schema, cancelled, emit, timeout=180, api_key=None, transport=None
):
    if provider != "deepseek":
        raise ValueError("无效 DeepSeek 引擎")
    return invoke_api(
        provider,
        model,
        prompt,
        schema,
        cancelled,
        emit,
        timeout=timeout,
        api_key=api_key,
        transport=transport,
    )
