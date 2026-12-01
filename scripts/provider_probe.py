"""Opt-in authenticated live smoke test; never print credentials or raw provider errors."""

import argparse
import getpass
from typing import Any

from devpilot.ai.providers import DEFAULTS, InferenceError

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("provider", choices=["magpie", "deepseek", "zhipu", "custom"])
    parser.add_argument("--model", help="模型标识；API Key 使用隐藏输入，不作为命令参数")
    parser.add_argument("--base-url", help="magpie/custom 引擎的接口地址")
    parser.add_argument(
        "--api-style", choices=["openai", "anthropic"], default="openai", help="magpie 接口风格"
    )
    args = parser.parse_args()
    try:
        events = []
        model = args.model or DEFAULTS[args.provider + "_model"]
        from devpilot.ai.chat_completions import invoke_api

        kwargs: dict[str, Any] = {"api_key": getpass.getpass("API Key (hidden): ").strip()}
        if args.provider in ("custom", "magpie"):
            kwargs["base_url"] = args.base_url or DEFAULTS[args.provider + "_base_url"]
        if args.provider == "magpie":
            kwargs["api_style"] = args.api_style
        value = invoke_api(
            args.provider,
            model,
            '仅返回 JSON: {"markdown":"连接正常"}',
            {
                "type": "object",
                "properties": {"markdown": {"type": "string"}},
                "required": ["markdown"],
                "additionalProperties": False,
            },
            lambda: False,
            lambda kind, data: events.append(kind),
            timeout=90,
            **kwargs,
        )
        print(
            {
                "provider": args.provider,
                "model": model,
                "ok": bool(value.get("markdown")),
                "delta_events": events.count("delta"),
            }
        )
    except InferenceError as error:
        print(error.public())
        raise SystemExit(1) from None
