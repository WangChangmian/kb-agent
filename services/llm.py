"""配置 OpenAI 兼容的对话模型。"""
from urllib.parse import urlsplit

from langchain_openai import ChatOpenAI

from config import settings


def get_llm() -> ChatOpenAI:
    options = {}
    if urlsplit(settings.llm_base_url).hostname == "api.deepseek.com":
        # 官方思考模式需要在工具调用的后续请求回放 reasoning_content。
        options["extra_body"] = {"thinking": {"type": "disabled"}}

    return ChatOpenAI(
        model=settings.llm_model,
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,   # DeepSeek 等 OpenAI 兼容厂商填这行；OpenAI 官方可不填
        temperature=settings.llm_temperature,
        max_tokens=1024,
        timeout=60,
        max_retries=2,
        **options,
    )
