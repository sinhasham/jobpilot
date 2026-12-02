"""LLM client (any OpenAI-compatible provider: OpenAI, Gemini, Groq, OpenRouter...)."""
import os
from functools import lru_cache

from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()


@lru_cache(maxsize=1)
def client() -> OpenAI:
    key = os.getenv("LLM_API_KEY")
    if not key:
        raise RuntimeError("LLM_API_KEY is not set. Copy .env.example to .env and fill it in.")
    # Short timeout + one retry: fail fast instead of hanging for minutes.
    return OpenAI(
        api_key=key,
        base_url=os.getenv("LLM_BASE_URL") or None,
        timeout=float(os.getenv("LLM_TIMEOUT", "45")),
        max_retries=1,
    )


def model_name() -> str:
    return os.getenv("LLM_MODEL", "gpt-4o-mini")


def extra_args() -> dict:
    """Optional speed knob: LLM_REASONING_EFFORT=low makes 'thinking' models answer faster.
    Only sent when set, because not every provider/model accepts it."""
    effort = os.getenv("LLM_REASONING_EFFORT")
    return {"reasoning_effort": effort} if effort else {}
