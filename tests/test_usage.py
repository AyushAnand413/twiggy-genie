from concurrent.futures import ThreadPoolExecutor

import pytest


def test_usage_continues_above_twenty_rupees(seeded):
    from sqlalchemy import text

    from app.genie.provider import Unavailable
    from app.genie.usage import reserve, settle

    key = reserve(seeded, 2_000_000, 512)
    with pytest.raises(Unavailable):
        settle(seeded, key, {}, 1)
    settle(seeded, key, {"prompt_tokens": 2_000_000, "completion_tokens": 25}, 20)
    with ThreadPoolExecutor(max_workers=3) as pool:
        keys = list(pool.map(lambda _: reserve(seeded, 10000, 512), range(3)))
    assert len(set(keys)) == 3
    with seeded.connect() as db:
        assert (
            db.scalar(
                text("SELECT estimate FROM model_usage WHERE id=:id"), {"id": key}
            )
            > 20
        )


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
        Settings(genie_live=True, sarvam_api_key="fixture"),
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
        Settings(genie_live=True, sarvam_api_key="fixture"),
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
        Settings(genie_live=True, sarvam_api_key="fixture"),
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
        Settings(genie_live=True, sarvam_api_key="fixture"),
    )
    with pytest.raises(Unavailable):
        asyncio.run(interpret("show idli", {}, attempts))
    assert attempts.used == 1
