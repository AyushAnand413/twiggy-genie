from concurrent.futures import ThreadPoolExecutor

import pytest


def test_reservation(seeded):
    from app.genie.provider import Unavailable
    from app.genie.usage import reserve, settle

    def attempt(n):
        try:
            return reserve(seeded, 30.1, 10000, 512)
        except Unavailable:
            return None

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(attempt, range(3)))
    assert not any(results)
    key = reserve(seeded, 31, 10000, 512)
    with pytest.raises(Unavailable):
        settle(seeded, key, {}, 1)
    with pytest.raises(Unavailable):
        reserve(seeded, 30.2, 10000, 512)
    settle(seeded, key, {"prompt_tokens": 100, "completion_tokens": 25}, 20)
    assert reserve(seeded, 30.2, 10000, 512)


@pytest.mark.parametrize("status", [401, 402, 429])
def test_terminal_provider_errors(status, seeded, monkeypatch):
    import asyncio

    import httpx

    from app.core.settings import Settings
    from app.genie.intent import interpret
    from app.genie.provider import Unavailable
    from app.genie.usage import provider

    async def fake(self, url, **kwargs):
        assert url == "https://api.sarvam.ai/v2/chat/completions"
        assert kwargs["headers"]["api-subscription-key"] == "fixture"
        return httpx.Response(status)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake)
    attempts = provider(
        seeded,
        Settings(genie_live=True, verified_balance=100, sarvam_api_key="fixture"),
    )
    with pytest.raises(Unavailable):
        asyncio.run(interpret("suggest rice", {}, attempts))
    assert attempts.used == 1
    from sqlalchemy import text

    with seeded.connect() as db:
        assert (
            db.scalar(
                text(
                    "SELECT http_status FROM model_usage ORDER BY created DESC LIMIT 1"
                )
            )
            == status
        )


@pytest.mark.parametrize(
    "data",
    [
        [],
        {},
        {
            "usage": {
                "prompt_tokens": 3,
                "completion_tokens": 1,
                "prompt_tokens_details": "invalid",
            }
        },
    ],
)
def test_invalid_usage_fails_closed(data, seeded, monkeypatch):
    import asyncio

    import httpx

    from app.core.settings import Settings
    from app.genie.intent import interpret
    from app.genie.provider import Unavailable
    from app.genie.usage import provider

    async def fake(*args, **kwargs):
        return httpx.Response(200, json=data)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake)
    attempts = provider(
        seeded,
        Settings(genie_live=True, verified_balance=100, sarvam_api_key="fixture"),
    )
    with pytest.raises(Unavailable):
        asyncio.run(interpret("show rice", {}, attempts))
    assert attempts.used == 1


def test_slow_first_request_leaves_retry_time(seeded, monkeypatch):
    import asyncio

    import httpx

    from app.core.settings import Settings
    from app.genie.intent import interpret
    from app.genie.usage import provider

    timeouts = []

    async def fake(self, url, **kwargs):
        timeouts.append(self.timeout.read)
        raise httpx.ReadTimeout("fixture")

    monkeypatch.setattr(httpx.AsyncClient, "post", fake)
    attempts = provider(
        seeded,
        Settings(genie_live=True, verified_balance=100, sarvam_api_key="fixture"),
    )
    with pytest.raises(ValueError):
        asyncio.run(interpret("show rice", {}, attempts))
    assert timeouts == [12, 5]


def test_duplicate_response_envelope_fails_closed(seeded, monkeypatch):
    import asyncio

    import httpx

    from app.core.settings import Settings
    from app.genie.intent import interpret
    from app.genie.provider import Unavailable
    from app.genie.usage import provider

    async def fake(*args, **kwargs):
        return httpx.Response(
            200,
            content=b'{"choices":[],"choices":[{"finish_reason":"stop","message":{"content":"{}"}}],"usage":{"prompt_tokens":1,"completion_tokens":1}}',
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake)
    attempts = provider(
        seeded,
        Settings(genie_live=True, verified_balance=100, sarvam_api_key="fixture"),
    )
    with pytest.raises(Unavailable):
        asyncio.run(interpret("show idli", {}, attempts))
    assert attempts.used == 1
