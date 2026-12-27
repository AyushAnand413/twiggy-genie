import asyncio
import json

import pytest

from app.genie.intent import interpret
from app.genie.provider import Attempts
from app.genie.specialists import DiscoveryRequest


def ask(content, **extra):
    async def send(body):
        return {
            "choices": [
                {"finish_reason": "stop", "message": {"content": content, **extra}}
            ]
        }

    return asyncio.run(Attempts(send).ask(DiscoveryRequest, "", {}))


@pytest.mark.parametrize(
    "text",
    [
        '{"goal":"browse","goal":"other"}',
        '{"goal":"browse","query":"a","qu\\u0065ry":"b"}',
        '{"goal":"browse","quantity":true}',
        '{"goal":"browse","quantity":NaN}',
        '{"goal":"browse","query":"\\ud800"}',
        '{"goal":"browse","limit":"300"}',
        '{"goal":"browse","approval":true}',
        '{"goal":"browse"}{}',
        '{"goal":"browse"' + " \n " * 600,
        " " * 2048,
        "[]",
        "null",
        "[]" * 40000,
        '{"goal":"browse","query":' + "[" * 1500 + "]" * 1500 + "}",
    ],
    ids=[str(i) for i in range(14)],
)
def test_reject_ambiguous_or_invalid_output(text):
    with pytest.raises(ValueError):
        ask(text)


def test_refusal_blocks_even_well_formed_result():
    with pytest.raises(ValueError):
        ask('{"goal":"browse"}', refusal="refused")


def test_sparse_contract():
    async def send(body):
        assert body["response_format"] == {"type": "json_object"}
        assert body["reasoning_effort"] == "medium"
        contract = json.loads(body["messages"][0]["content"].splitlines()[-1])
        assert contract["required"] == ["goal"]
        return {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": '{"goal":"browse","query":"idli"}'},
                }
            ]
        }

    result = asyncio.run(Attempts(send).ask(DiscoveryRequest, "", {}))
    assert result.query == "idli" and result.quantity is None and not result.veg_only


def test_failed_output_never_becomes_an_action():
    calls = []

    async def send(body):
        calls.append(body)
        return {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "content": '{"goal":"browse","goal":"add","query":"idli"}'
                    },
                }
            ]
        }

    with pytest.raises(ValueError):
        asyncio.run(interpret("add idli", {}, Attempts(send)))
    assert len(calls) == 2
    assert calls[0]["messages"][0] != calls[1]["messages"][0]


def test_echoed_input_can_retry_without_leaking_context():
    from app.genie.model_output import InvalidProposal, decode

    csv = '{"message":"private","context":{"focus":"private"},"private_field":true}'
    with pytest.raises(InvalidProposal) as err:
        decode({"content": csv}, DiscoveryRequest)
    assert "goal:missing" in str(err.value)
    assert "private" not in str(err.value)
    calls = []

    async def fake(payload):
        calls.append(payload)
        content = csv if len(calls) == 1 else '{"goal":"browse","query":"curry"}'
        return {"choices": [{"finish_reason": "stop", "message": {"content": content}}]}

    result = asyncio.run(
        interpret(
            "I want curry",
            {"recent": [], "filters": {}, "focus": False},
            Attempts(fake),
        )
    )
    assert calls[0]["messages"][1]["content"] == "I want curry"
    assert "goal:missing" in calls[1]["messages"][0]["content"]
    assert "private" not in str(calls[1])
    assert result.query == "curry" and len(calls) == 2


def test_invalid_json_still_stops_live_audit():
    from app.genie.model_output import InvalidProposal

    with pytest.raises(ValueError) as err:
        ask('{"goal":"browse"')
    assert not isinstance(err.value, InvalidProposal)


def test_rank_input_separates_options_from_output():
    from app.genie.intent import rank

    async def fake(payload):
        text = payload["messages"][1]["content"]
        assert text.startswith("Candidate 1: ") and "Candidate 2: " in text
        assert text.endswith("Customer request: lower price")
        assert '{"positions":[2,1]}' in payload["messages"][0]["content"]
        return {
            "choices": [
                {"finish_reason": "stop", "message": {"content": '{"positions":[2,1]}'}}
            ]
        }

    options = [{"dish_name": "rice"}, {"dish_name": "soup"}]
    assert asyncio.run(rank(options, Attempts(fake), "lower price")) == options[::-1]
