import asyncio
import json
from decimal import Decimal
from time import monotonic
from uuid import uuid4

import httpx
from sqlalchemy import text
from starlette.concurrency import run_in_threadpool

from app.genie import timing
from app.genie.model_output import invalid_number, unique_object
from app.genie.provider import Attempts, ProviderConnectionError, Unavailable


def cost(prompt, completion):
    return Decimal(10 * prompt + 25 * completion) * Decimal("0.0000012")


def reserve(engine, balance, prompt, completion):
    if not balance or balance < 30:
        raise Unavailable
    amount = cost(prompt, completion)
    key = uuid4()
    with engine.begin() as db:
        db.execute(text("LOCK TABLE model_usage IN SHARE ROW EXCLUSIVE MODE"))
        total = (
            db.scalar(text("SELECT coalesce(sum(estimate),0) FROM model_usage"))
            + amount
        )
        if total > 20 or total + 30 > Decimal(str(balance)):
            raise Unavailable
        db.execute(
            text(
                "INSERT INTO model_usage(id,model,estimate) VALUES (:id,'sarvam-105b',:amount)"
            ),
            {"id": key, "amount": amount},
        )
    return key


def settle(engine, key, usage, ms):
    if not isinstance(usage, dict):
        raise Unavailable
    a, b = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if any(type(n) != int or n < 1 for n in (a, b)):
        raise Unavailable
    for key_name, category, total in (
        ("prompt_tokens_details", "cached_tokens", a),
        ("completion_tokens_details", "reasoning_tokens", b),
    ):
        details = usage.get(key_name)
        if details is not None:
            if not isinstance(details, dict):
                raise Unavailable
            value = details.get(category)
            if value is not None and (type(value) != int or not 0 <= value <= total):
                raise Unavailable
    with engine.begin() as db:
        db.execute(
            text("""UPDATE model_usage SET prompt=:a,completion=:b,latency_ms=:ms,
          cached=:cached,reasoning=:reasoning,estimate=:cost WHERE id=:id AND prompt IS NULL"""),
            {
                "a": a,
                "b": b,
                "id": key,
                "ms": ms,
                "cost": cost(a, b),
                "cached": (usage.get("prompt_tokens_details") or {}).get(
                    "cached_tokens"
                ),
                "reasoning": (usage.get("completion_tokens_details") or {}).get(
                    "reasoning_tokens"
                ),
            },
        )


def record_response(engine, key, status, ms):
    """Retain status for rejected requests without recording the response body."""
    with engine.begin() as db:
        db.execute(
            text(
                "UPDATE model_usage SET http_status=:status,latency_ms=:ms WHERE id=:id"
            ),
            {"id": key, "status": status, "ms": ms},
        )


def provider(engine, settings):
    async def send(body):
        if not settings.genie_live or not settings.sarvam_api_key:
            raise Unavailable
        bound = len(json.dumps(body).encode()) + 1024
        key = await run_in_threadpool(
            reserve, engine, settings.verified_balance, bound, body["max_tokens"]
        )
        start = monotonic()
        # Slow first responses were timing out twice. Leave room for tools and retry.
        timeout = timing.MODEL_SECONDS[attempts.used - 1]
        try:
            async with (
                asyncio.timeout(timeout),
                httpx.AsyncClient(
                    timeout=timeout, trust_env=False, follow_redirects=False
                ) as client,
            ):
                r = await client.post(
                    "https://api.sarvam.ai/v2/chat/completions",
                    json=body,
                    headers={
                        "api-subscription-key": settings.sarvam_api_key.get_secret_value()
                    },
                )
        except TimeoutError as exc:
            raise ProviderConnectionError("Timed out") from exc
        await run_in_threadpool(
            record_response,
            engine,
            key,
            r.status_code,
            int((monotonic() - start) * 1000),
        )
        if r.status_code >= 500:
            raise ProviderConnectionError("Provider unavailable")
        if r.status_code != 200:
            raise Unavailable
        try:
            data = r.json(
                object_pairs_hook=unique_object, parse_constant=invalid_number
            )
        except (ValueError, RecursionError):
            raise Unavailable from None
        if not isinstance(data, dict):
            raise Unavailable
        await run_in_threadpool(
            settle, engine, key, data.get("usage"), int((monotonic() - start) * 1000)
        )
        return data

    attempts = Attempts(send)
    return attempts
