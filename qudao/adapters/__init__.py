from .anthropic import Anthropic
from .bedrock import Bedrock
from .gemini import Gemini
from .openai_chat import AzureOpenAI, OpenAIChat
from .openai_responses import OpenAIResponses

ADAPTERS = {a.protocol: a for a in (OpenAIChat, AzureOpenAI, OpenAIResponses, Anthropic, Gemini, Bedrock)}


def make_adapter(channel: dict):
    proto = channel.get("protocol", "openai_chat")
    if proto not in ADAPTERS:
        raise ValueError(f"未知协议 {proto}，可选: {', '.join(ADAPTERS)}")
    return ADAPTERS[proto](channel)
