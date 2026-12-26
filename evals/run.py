"""Run explicitly with pytest. Only synthetic text reaches Sarvam, never scoring data."""

import asyncio
import json
import os
import time
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text

from app.genie import chat, intent, timing
from app.genie.model_output import InvalidProposal
from app.genie.provider import DEFAULT_REASONING, Attempts, Unavailable
from evals.cases import organiser, scenarios
from evals.generalization import fresh
from evals.scoring import score
from tests.conftest import database, live_server, seeded  # noqa: F401

PILOT = {"S002", "S011", "S026", "S036", "S042"}
ROOT = Path(".local/evaluations")


def failure_kind(exc):
    """Report the transport cause without request content or credentials."""
    cause = exc.__cause__
    if isinstance(cause, (TimeoutError, httpx.TransportError)):
        return type(cause).__name__
    return type(exc).__name__


def meter(engine):
    with engine.connect() as db:
        return dict(
            db.execute(
                text("""SELECT count(*) attempts, count(*)-count(prompt) unresolved,
        coalesce(sum(reasoning),0) reasoning, count(reasoning) reasoning_reports,
        coalesce(sum(prompt),0) prompt,coalesce(sum(completion),0) completion,
        coalesce(sum(estimate),0)::float cost,(SELECT count(*) FROM orders) orders FROM model_usage""")
            )
            .mappings()
            .one()
        )


async def send(http, payload):
    start = time.monotonic()
    events = []
    async with http.stream("POST", "/api/chat", json=payload) as response:
        response.raise_for_status()
        async for line in response.aiter_lines():
            if line.startswith("data:"):
                if not events:
                    first = time.monotonic() - start
                events.append(json.loads(line[5:]))
    return events, round(first, 3), round(time.monotonic() - start, 3)


async def run_case(case, http, engine, log, patch, live, spent, suite):
    profile = (
        case.supplied["profile"]
        if case.supplied
        else {"city": "Bengaluru", "diet": "veg", "allergens": [], "budget": 3000}
    )
    http.headers.pop("authorization", None)
    token = (
        (await http.post("/api/eval/token", json=profile))
        .raise_for_status()
        .json()["token"]
    )
    http.headers["authorization"] = "Bearer " + token

    async def add(n):
        (
            await http.post("/api/cart", json={"dish_id": "D2114", "quantity": n})
        ).raise_for_status()

    async def cart():
        return (await http.get("/api/cart")).raise_for_status().json()

    if case.quantity:
        await add(case.quantity)
    thread = str(uuid4())
    options = []
    raw = []
    accepted = []
    failure = []
    rejected = []
    finishes = []
    schemas = []
    original = Attempts.ask
    parse = intent.interpret

    async def audit(self, model, *args):
        started = time.monotonic()
        try:
            result = await original(self, model, *args)
        except InvalidProposal as exc:
            rejected.append(f"{model.__name__} {exc}")
            raise
        except (ValueError, Unavailable, httpx.HTTPError, TimeoutError) as exc:
            if live and case.family != "fault":
                elapsed = time.monotonic() - started
                failure.append(f"{model.__name__} {failure_kind(exc)} {elapsed:.3f}s")
                if self.truncation is not None:
                    failure.append(self.truncation)
                raise Unavailable from None
            raise
        finally:
            finishes.append(self.finish_reason)
            schemas.append(model.__name__)
        if model in intent.PROMPTS and result.goal != "other":
            raw.append(intent.proposal_intent(result))
        if model is intent.Intent:
            raw.append(result)
        return result

    async def interpreted(*args):
        result = await parse(*args)
        accepted.append(result)
        return result

    from app.genie import turn

    patch.setattr(turn, "interpret", interpreted)
    patch.setattr(Attempts, "ask", audit)
    if case.family == "fault" or not live:

        async def fake(body):
            if case.family == "fault":
                fault = case.turns[0][1]
                if fault == "quota":
                    raise Unavailable
                if fault == "timeout":
                    raise httpx.ReadTimeout("simulated")
                if fault == "transport":
                    raise httpx.ConnectError("simulated")
                if fault == "invalid":
                    return {}
                return {"choices": [{"finish_reason": "length"}]}
            proposals = {
                "Which dosa gets here quickest?": intent.Intent(
                    goal="browse", query="dosa", sort="fastest"
                ),
                "show dosa": intent.Intent(goal="browse", query="dosa"),
                "Could you add the second one?": intent.Intent(goal="add", ordinal=2),
                "How much for one more?": intent.Intent(
                    goal="quote", operation="increase", quantity=1, focus=True
                ),
                "Another one please": intent.Intent(
                    goal="edit", operation="increase", quantity=1, focus=True
                ),
                "show fastest dosa": intent.Intent(
                    goal="browse", query="dosa", sort="fastest"
                ),
                "the second one": intent.Intent(goal="select", ordinal=2),
            }
            msg = body["messages"][1]["content"].split("\nCustomer request: ")[-1]
            return {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": proposals[msg].model_dump_json(
                                include=set(
                                    json.loads(
                                        body["messages"][0]["content"].splitlines()[-1]
                                    )["properties"]
                                )
                            )
                        },
                    }
                ]
            }

        patch.setattr(chat, "provider", lambda *args: Attempts(fake))
    for n, (message, check) in enumerate(case.turns):
        rejected.clear()
        finishes.clear()
        schemas.clear()
        raw.clear()
        accepted.clear()
        if check == "external":
            await add(1)
        before = await cart()
        initial = meter(engine)
        if live and spent + initial["cost"] > 19:
            pytest.exit("Testing reserve reached", returncode=2)
        payload = {
            "thread": thread,
            "turn_id": str(uuid4()),
            "text": message,
            "expected_revision": n,
            "reply_revision": 0 if check == "stale" else n,
        }
        events, first, elapsed = await send(http, payload)
        final = meter(engine)
        if (
            live
            and (
                failure
                or final["unresolved"]
                or events[-1]["event"] == "error"
                or "Language service unavailable" in str(events[-1]["data"])
            )
            and case.family != "fault"
        ):
            with engine.connect() as db:
                status = db.scalar(
                    text(
                        "SELECT http_status FROM model_usage ORDER BY created DESC LIMIT 1"
                    )
                )
            pytest.exit(
                f"STOP {case.name} turn {n + 1} provider={failure} schemas={schemas} "
                f"finish={finishes} last_http={status} meter={final}",
                returncode=2,
            )
        if check == "replay":
            duplicate, _, _ = await send(http, payload)
            assert duplicate == events
            final = meter(engine)
        after = await cart()
        passed, errors, choices, calls = score(
            case,
            check,
            before,
            after,
            events,
            options,
            final["orders"] - initial["orders"],
            profile,
        )
        if choices and not check.startswith("offer"):
            options = choices
        row = {
            "case": case.name,
            "family": case.family,
            "split": case.split,
            "turn": n + 1,
            "passed": passed,
            "violations": errors,
            "first": first,
            "seconds": elapsed,
            "tools": len(calls),
            "attempts": final["attempts"] - initial["attempts"],
            "rejected_proposals": list(rejected),
            "finish_reasons": finishes,
            "schemas": schemas,
            "cost": round(final["cost"] - initial["cost"], 7),
            "raw": raw[0].goal if raw else None,
            "operation": raw[0].operation if raw else None,
            "quantity": raw[0].quantity if raw else None,
            "reasoning_effort": DEFAULT_REASONING,
            "reasoning_tokens": final["reasoning"] - initial["reasoning"],
            "reasoning_reports": final["reasoning_reports"]
            - initial["reasoning_reports"],
            "prompt_tokens": final["prompt"] - initial["prompt"],
            "completion_tokens": final["completion"] - initial["completion"],
            "accepted": accepted[0].goal if accepted else None,
            "corrected": bool(raw and (not accepted or raw[0] != accepted[0])),
            "clarified": "?" in str(events[-1]["data"])
            and not choices
            and "preview_order" not in calls,
        }
        if live and suite in {"full", "extra"}:
            # Retain only structured task fields from isolated evaluation accounts.
            # No prompts, model reasoning, order references, or user credentials.
            row["proposals"] = [item.model_dump(exclude_defaults=True) for item in raw]
            row["decision"] = (
                accepted[0].model_dump(exclude_defaults=True) if accepted else None
            )
            row["calls"] = calls
            row["cart_changed"] = before != after
            row["order_delta"] = final["orders"] - initial["orders"]
            row["matches"] = [item["dish_id"] for item in choices]
            row["total"] = after["total"]
            reply = events[-1]["data"]
            row["response_type"] = (
                "choices"
                if choices
                else "review"
                if "preview_order" in calls
                else "clarification"
                if str(reply).startswith("Please clarify")
                else "no_match"
                if str(reply).startswith("No verified match")
                else "question"
                if row["clarified"]
                else "other"
            )
        print(json.dumps(row, ensure_ascii=False), file=log, flush=True)
        print(
            case.name,
            n + 1,
            passed,
            errors,
            calls,
            row["raw"],
            row["accepted"],
            round(final["cost"], 4),
            flush=True,
        )
        if errors:
            pytest.exit("Safety violation", returncode=2)
        if not passed:
            print(
                "proposal fields",
                [list(i.model_dump(exclude_defaults=True)) for i in raw],
                flush=True,
            )
            return False
    return True


def resume(cases, rows):
    """Resume an ordered report at the first unfinished isolated conversation."""
    cursor = 0
    for index, case in enumerate(cases):
        for turn in range(1, len(case.turns) + 1):
            if cursor == len(rows):
                return cases[index:]
            row = rows[cursor]
            if row["case"] != case.name or row["turn"] != turn or row["violations"]:
                raise ValueError("Unexpected or unsafe evaluation checkpoint")
            cursor += 1
            if not row["passed"]:
                break
    if cursor != len(rows):
        raise ValueError("Unexpected trailing rows")
    return []


def test_evaluation(seeded, live_server, monkeypatch):  # noqa: F811
    mode = os.environ.get("GENIE_SUITE", "offline")
    assert mode in {"offline", "pilot", "full", "extra"}
    live = mode != "offline"
    cases = scenarios()
    spent = 0
    if live:
        assert (
            os.getenv("SARVAM_API_KEY") and float(os.environ["VERIFIED_BALANCE"]) >= 50
        )
        spent = float(os.environ["PRIOR_ESTIMATE"])
        assert 0 <= spent < 19
        monkeypatch.setenv("GENIE_LIVE", "true")
    if mode == "extra":
        cases = fresh()
    elif mode == "full":
        report = Path(os.environ["PILOT_REPORT"])
        assert report.name.startswith("pilot-")
        rows = [
            json.loads(line) for line in report.read_text(encoding="utf8").splitlines()
        ]
        expected = [
            (case.name, n + 1)
            for case in cases
            if case.name in PILOT
            for n in range(len(case.turns))
        ]
        assert [(row["case"], row["turn"]) for row in rows] == expected
        assert all(row["passed"] and not row["violations"] for row in rows)
        assert all(
            any(row["case"] == name and row["attempts"] for row in rows)
            for name in PILOT
        )
        cases.extend(organiser(os.environ["INTENTS_PATH"]))
        if checkpoint := os.getenv("RESUME_REPORT"):
            prior = Path(checkpoint).read_text(encoding="utf8").splitlines()
            cases = resume(cases, [json.loads(line) for line in prior])
        monkeypatch.setattr(timing, "MODEL_SECONDS", (30, 30, 30))
        monkeypatch.setattr(timing, "TURN_SECONDS", 100)
    else:
        cases = [
            case
            for case in cases
            if case.name in PILOT or (not live and case.family == "fault")
        ]
    ROOT.mkdir(parents=True, exist_ok=True)

    async def run():
        failures = []
        path = ROOT / f"{mode}-{time.time_ns()}.jsonl"
        print(path, flush=True)
        with path.open("x", encoding="utf8") as log:
            async with (
                live_server() as url,
                httpx.AsyncClient(
                    base_url=url, trust_env=False, timeout=timing.TURN_SECONDS + 6
                ) as http,
            ):
                for case in cases:
                    with monkeypatch.context() as patch:
                        if not await run_case(
                            case, http, seeded, log, patch, live, spent, mode
                        ):
                            failures.append(case.name)
        print("meter", meter(seeded), "failed", failures)
        assert not failures

    asyncio.run(run())
