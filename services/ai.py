"""The one place that talks to Groq."""

import json
import os

# Groq retires models with about two months' notice: https://console.groq.com/docs/deprecations
# Set GROQ_MODEL to switch without changing code.
DEFAULT_MODEL = "openai/gpt-oss-120b"


class AIError(Exception):
    """The AI couldn't be reached, or its answer couldn't be used."""


def ask_ai(prompt: str, name: str, schema: dict, max_tokens: int) -> dict:
    """Send a prompt and return an answer in the shape of the given JSON schema."""
    api_key = (os.getenv("GROQ_API_KEY") or "").strip()
    if not api_key:
        print("[AI] GROQ_API_KEY isn't set")
        raise AIError("api_error")
    try:
        from groq import Groq

        client = Groq(api_key=api_key, timeout=25.0, max_retries=1)
        response = client.chat.completions.create(
            model=(os.getenv("GROQ_MODEL") or "").strip() or DEFAULT_MODEL,
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_schema", "json_schema": {"name": name, "strict": True, "schema": schema}},
            temperature=0,
            max_completion_tokens=max_tokens,
            reasoning_effort="low",
        )
        content = response.choices[0].message.content or ""
    except Exception as e:
        print(f"[AI] {name} request failed: {type(e).__name__}: {str(e)[:300]}")
        raise AIError("rate_limited" if getattr(e, "status_code", None) in (413, 429) else "api_error") from e
    try:
        data = json.loads(content)
    except ValueError as e:
        raise AIError("json_parse_failed") from e
    if not isinstance(data, dict):
        raise AIError("json_parse_failed")
    return data


def object_schema(**properties) -> dict:
    """A JSON schema object in the form strict mode needs: every key required, no others."""
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


TEXT = {"type": "string"}
TEXTS = {"type": "array", "items": TEXT}
