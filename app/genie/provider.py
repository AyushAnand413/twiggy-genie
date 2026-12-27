import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx

from app.genie.model_output import customer_input, decode, instruction_for

DEFAULT_REASONING = "medium"


class ProviderConnectionError(ValueError):
    """Retryable language service failure before a validated action exists."""


class Unavailable(Exception):
    """Non-retryable provider error or exhausted turn."""


def truncation_evidence(result, choice):
    """Keep only structural diagnostics. Never use truncated content as an action."""
    message = choice.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    text = content if isinstance(content, str) else ""
    usage = result.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    details = usage.get("completion_tokens_details")
    reasoning = details.get("reasoning_tokens") if isinstance(details, dict) else None
    completion = usage.get("completion_tokens")
    identifier = result.get("id")
    try:
        complete = isinstance(json.loads(text), dict)
    except (ValueError, RecursionError):
        complete = False
    return {
        "id": identifier
        if isinstance(identifier, str)
        and re.fullmatch(r"\d{8}_[0-9a-fA-F-]{36}", identifier)
        else None,
        "completion_tokens": completion if type(completion) is int else None,
        "reasoning_tokens": reasoning if type(reasoning) is int else None,
        "visible_chars": len(text),
        "trailing_space": len(text) - len(text.rstrip()),
        "max_space": max(map(len, re.findall(r"\s+", text)), default=0),
        "json_complete": complete,
        "repeated_tail": any(
            text[-n:] * 4 == text[-4 * n :]
            for n in range(1, min(128, len(text) // 4) + 1)
        ),
    }


@dataclass
class Attempts:
    send: Callable[[dict], Awaitable[dict]]
    used: int = 0
    dish_words: frozenset[str] = frozenset()
    finish_reason: str | None = None
    truncation: dict | None = None

    async def ask(self, model, instruction, data):
        # Two interpretation attempts leave room for one verified ranking.
        if self.used >= 3:
            raise Unavailable
        self.used += 1
        self.finish_reason = None
        self.truncation = None
        payload = {
            "model": "sarvam-105b",
            "reasoning_effort": DEFAULT_REASONING,
            "temperature": 0.1,
            "max_tokens": 2048,
            "n": 1,
            "messages": [
                {"role": "system", "content": instruction_for(model, instruction)},
                {"role": "user", "content": customer_input(data)},
            ],
            "response_format": {"type": "json_object"},
        }
        try:
            result = await self.send(payload)
            if not isinstance(result, dict) or not isinstance(
                result.get("choices"), list
            ):
                raise TypeError("Missing provider choices")
            (choice,) = result["choices"]
            reason = choice["finish_reason"]
            self.finish_reason = (
                reason
                if reason in ("stop", "length", "content_filter", "tool_calls")
                else "other"
            )
            if self.finish_reason == "length":
                self.truncation = truncation_evidence(result, choice)
            if self.finish_reason != "stop":
                raise ValueError(f"Incomplete response: {self.finish_reason}")
            return decode(choice["message"], model)
        except httpx.TransportError as exc:
            raise ProviderConnectionError("Connection failed") from exc
        except (KeyError, TypeError, IndexError) as exc:
            raise ValueError("Invalid provider response") from exc
