import base64

import httpx
from pydantic import SecretStr
from sqlalchemy import text
from test_events import signup


def test_voice_access(client):
    url = "/api/voice/speak"
    assert client.post(url, content="Hello").status_code == 401
    headers = signup(client)
    assert client.post(url, content="Hello").status_code == 403
    assert client.post(url, headers=headers, content="Hello").status_code == 503


def test_voice_roundtrip(client, monkeypatch):
    headers = signup(client)
    settings = client.app.state.settings
    settings.genie_live = True
    settings.sarvam_api_key = SecretStr("fake")
    calls = []

    async def respond(self, url, **kwargs):
        calls.append(url)
        assert kwargs["headers"]["api-subscription-key"] == "fake"
        if url.endswith("speech-to-text"):
            assert kwargs["data"] == {"model": "saaras:v4", "mode": "codemix"}
            clip = kwargs["files"]["file"][1]
            assert clip.startswith(b"RIFF") and clip[44:] == pcm
            result = {"transcript": "do dosa"}
        else:
            assert kwargs["json"]["language_code"] == "hi-IN"
            assert kwargs["json"]["model"] == "bulbul:v4-flash"
            result = {"audios": [base64.b64encode(b"RIFF1234WAVE").decode()]}
        return httpx.Response(200, json=result, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", respond)
    pcm = b"\x01\x00" * 16000
    audio = {**headers, "Content-Type": "application/octet-stream"}
    url = "/api/voice/transcribe"
    assert client.post(url, headers=audio, content=pcm * 16).status_code == 413
    assert client.post(url, headers=audio, content=b"x").status_code == 422
    result = client.post(url, headers=audio, content=pcm)
    assert result.json() == {"text": "do dosa"}
    assert result.headers["cache-control"] == "no-store"
    url = "/api/voice/speak"
    plain = {**headers, "Content-Type": "text/plain"}
    assert client.post(url, headers=plain, content="x" * 241).status_code == 422
    result = client.post(url, headers=plain, content="दो डोसा")
    assert result.content == b"RIFF1234WAVE"
    assert result.headers["cache-control"] == "no-store"
    assert len(calls) == 2
    with client.app.state.engine.connect() as db:
        rows = db.execute(
            text("SELECT model FROM model_usage WHERE http_status=200 AND estimate>0")
        ).scalars()
        assert {"saaras:v4", "bulbul:v4-flash"} <= set(rows)

    async def fail(*args, **kwargs):
        raise httpx.ReadTimeout("private details")

    monkeypatch.setattr(httpx.AsyncClient, "post", fail)
    result = client.post(url, headers=plain, content="hello")
    assert result.status_code == 502
    assert "private" not in result.text
