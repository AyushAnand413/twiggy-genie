"""Short voice clips only. Never persist audio or text in the usage ledger."""

import asyncio
import base64
import io
import re
import wave
from decimal import Decimal
from time import monotonic
from uuid import uuid4

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.security import browser_user, throttle
from app.genie.usage import record_response

router = APIRouter(prefix="/api/voice")
RATE = 16000
PRIVATE = {"Cache-Control": "no-store"}


def authorize(request):
    state = request.app.state
    with Session(state.engine) as db:
        actor = browser_user(request, db)
        throttle(request, db, "voice", 30)
        throttle(request, db, "voice-owner", 12, owner=actor.user_id)
    if not state.settings.genie_live or not state.settings.sarvam_api_key:
        raise HTTPException(503, "Voice unavailable")


async def body(request, mime, limit):
    await run_in_threadpool(authorize, request)
    if request.headers.get("content-type", "").split(";")[0] != mime:
        raise HTTPException(415)
    result = bytearray()
    async for chunk in request.stream():
        if len(result) + len(chunk) > limit:
            raise HTTPException(413)
        result.extend(chunk)
    return bytes(result)


def reserve(engine, key, model, amount):
    with engine.begin() as db:
        db.execute(
            text(
                "INSERT INTO model_usage(id,model,estimate) VALUES (:id,:model,:amount)"
            ),
            {"id": key, "model": model, "amount": amount},
        )


async def sarvam(state, path, model, amount, **kwargs):
    key = uuid4()
    await run_in_threadpool(reserve, state.engine, key, model, amount)
    start = monotonic()
    try:
        async with asyncio.timeout(20):
            response = await state.voice_client.post(
                "https://api.sarvam.ai/" + path,
                headers={
                    "api-subscription-key": state.settings.sarvam_api_key.get_secret_value()
                },
                **kwargs,
            )
        await run_in_threadpool(
            record_response,
            state.engine,
            key,
            response.status_code,
            int((monotonic() - start) * 1000),
        )
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, TimeoutError, ValueError):
        raise HTTPException(502, "Voice unavailable") from None


@router.post("/transcribe")
async def transcribe(request: Request, response: Response):
    # Fixed mono PCM makes the duration limit independent of client metadata.
    pcm = await body(request, "application/octet-stream", 15 * RATE * 2)
    if not pcm or len(pcm) % 2:
        raise HTTPException(422)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as clip:
        clip.setparams((1, 2, RATE, 0, "NONE", ""))
        clip.writeframes(pcm)
    model = "saaras:v4"
    data = await sarvam(
        request.app.state,
        "speech-to-text",
        model,
        Decimal("0.49") * len(pcm) / (60 * RATE * 2),
        files={"file": ("voice.wav", buffer.getvalue(), "audio/wav")},
        data={"model": model, "mode": "codemix"},
    )
    if not isinstance(data, dict) or not isinstance(data.get("transcript"), str):
        raise HTTPException(502)
    response.headers.update(PRIVATE)
    return {"text": data["transcript"].strip()}


@router.post("/speak")
async def speak(request: Request):
    raw = await body(request, "text/plain", 960)
    try:
        message = raw.decode().strip()
    except UnicodeError:
        raise HTTPException(422) from None
    if not 1 <= len(message) <= 240:
        raise HTTPException(422)
    model = "bulbul:v4-flash"
    data = await sarvam(
        request.app.state,
        "text-to-speech",
        model,
        Decimal("0.002") * len(message),
        json={
            "model": model,
            "text": message,
            "speech_sample_rate": 16000,
            "language_code": "hi-IN"
            if re.search(r"[\u0900-\u097f]", message)
            else "en-IN",
        },
    )
    try:
        audio = base64.b64decode(data["audios"][0], validate=True)
        if audio[:4] != b"RIFF" or audio[8:12] != b"WAVE":
            raise ValueError
    except (KeyError, IndexError, TypeError, ValueError):
        raise HTTPException(502) from None
    return Response(audio, media_type="audio/wav", headers=PRIVATE)
