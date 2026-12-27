import json
from dataclasses import dataclass, field
from uuid import UUID

from pydantic import Field
from sqlalchemy import text

from app.catalog.models import DishID
from app.commerce.contracts import Input
from app.core.security import digest
from app.genie import timing
from app.genie.intent import redact


class Turn(Input):
    outlet: str | None = Field(None, min_length=1, max_length=150, pattern=r"[^\W\d_]")
    browse: str | None = Field(None, min_length=1, max_length=100, pattern=r"[^\W_]")
    selection: int | None = Field(None, ge=1, le=5)
    cart_version: int | None = Field(None, ge=0)
    line: DishID | None = None
    portions: int | None = Field(None, ge=0, le=99)
    thread: UUID = Field(strict=False)
    turn_id: UUID = Field(strict=False)
    expected_revision: int = Field(ge=0, lt=2**63 - 1)
    reply_revision: int | None = Field(None, ge=0)
    text: str = Field(min_length=1, max_length=600, pattern=r"\S")


@dataclass
class State:
    revision: int
    pending: str = ""
    context: dict = field(default_factory=dict)
    replay: list | None = None
    approval: dict | None = None


class Conflict(Exception):
    pass


def params(actor, t):
    return {
        "owner": actor.user_id,
        "thread": t.thread,
        "turn": t.turn_id,
        "rev": t.expected_revision + 1,
    }


def claim(engine, actor, t):
    """Serialize only the claim. Never hold a connection during inference."""
    p = params(actor, t) | {
        "fp": digest(t.model_dump_json()),
        "message": redact(t.text.replace("\x00", "")),
    }
    with engine.begin() as db:
        db.execute(
            text(
                "INSERT INTO threads(owner,thread) VALUES (:owner,:thread) ON CONFLICT DO NOTHING"
            ),
            p,
        )
        row = db.execute(
            text("""SELECT *,deadline>clock_timestamp() busy,
          updated>now()-interval '30 minutes' fresh FROM threads
          WHERE owner=:owner AND thread=:thread FOR UPDATE"""),
            p,
        ).one()
        db.execute(
            text(
                "DELETE FROM exchanges WHERE owner=:owner AND thread=:thread AND created<now()-interval '30 days'"
            ),
            p,
        )
        prior = db.execute(
            text("""SELECT fingerprint,events,revision FROM exchanges
           WHERE owner=:owner AND thread=:thread AND turn_id=:turn"""),
            p,
        ).first()
        if prior:
            if prior.fingerprint != p["fp"] or prior.events is None:
                raise Conflict
            return State(prior.revision, replay=prior.events)
        if row.busy or row.revision != t.expected_revision:
            raise Conflict
        db.execute(
            text("""UPDATE threads SET active=:turn,revision=:rev,
          deadline=clock_timestamp()+make_interval(secs => :lease),state='{}',updated=now()
          WHERE owner=:owner AND thread=:thread"""),
            p | {"lease": timing.lease_seconds()},
        )
        db.execute(
            text("""INSERT INTO exchanges(owner,thread,turn_id,revision,fingerprint,message)
           VALUES (:owner,:thread,:turn,:rev,:fp,:message)"""),
            p,
        )
        db.execute(
            text("""DELETE FROM exchanges WHERE owner=:owner AND thread=:thread
          AND (revision<=:rev-100 OR created<now()-interval '30 days')"""),
            p,
        )
        if row.active:
            return State(p["rev"], pending="interrupted")
        return State(p["rev"], **(row.state if row.fresh else {}))


FENCE = """owner=:owner AND thread=:thread AND active=:turn AND revision=:rev
    AND deadline>clock_timestamp()"""


def check(engine, actor, t):
    with engine.connect() as db:
        if not db.scalar(
            text("SELECT true FROM threads WHERE " + FENCE), params(actor, t)
        ):
            raise Conflict


def finish(engine, actor, t, state, events):
    p = params(actor, t) | {
        "events": json.dumps(events),
        "state": json.dumps(
            {
                "pending": state.pending,
                "context": state.context,
                "approval": state.approval,
            }
        ),
    }
    with engine.begin() as db:
        if not db.execute(
            text(
                """UPDATE threads SET active=NULL,deadline=NULL,
            state=CAST(:state AS jsonb),updated=now() WHERE """
                + FENCE
            ),
            p,
        ).rowcount:
            raise Conflict
        db.execute(
            text("""UPDATE exchanges SET events=CAST(:events AS jsonb)
          WHERE owner=:owner AND thread=:thread AND turn_id=:turn"""),
            p,
        )


def read(engine, actor, thread):
    with engine.connect() as db:
        return [
            dict(row)
            for row in db.execute(
                text("""SELECT revision,turn_id,message,events FROM exchanges
           WHERE owner=:owner AND thread=:thread AND created>=now()-interval '30 days'
           ORDER BY revision"""),
                {"owner": actor.user_id, "thread": thread},
            ).mappings()
        ]


def forget(engine, actor, thread):
    with engine.begin() as db:
        db.execute(
            text("""DELETE FROM threads WHERE owner=:owner AND thread=:thread
            AND (deadline IS NULL OR deadline<=clock_timestamp())"""),
            {"owner": actor.user_id, "thread": thread},
        )
