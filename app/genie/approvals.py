"""Keep only a digest in the server-owned thread, never an approval in the transcript."""

from datetime import UTC, datetime

from sqlalchemy import text

from app.core.security import digest


def resolve(db, owner, kind, proof):
    if not proof or datetime.fromisoformat(proof["expires"]) <= datetime.now(UTC):
        return None
    if kind == "switch":
        value = db.scalar(
            text("SELECT switch_quote->>'id' FROM carts WHERE user_id=:owner"),
            {"owner": owner},
        )
    elif kind in {"approve", "high"}:
        # Use the same active nonce and request fingerprint as keyed commerce retries.
        row = db.execute(
            text("""
            SELECT r.nonce, k.fingerprint FROM reviews r
            JOIN requests k ON k.user_id=r.user_id AND k.outcome->>'review_digest'=r.digest
            WHERE r.user_id=:owner AND r.digest=:ref AND r.stage=:stage
              AND r.state='active' AND r.expires_at>clock_timestamp() AND r.nonce IS NOT NULL
            LIMIT 1"""),
            {
                "owner": owner,
                "ref": proof["digest"],
                "stage": 2 if kind == "high" else 1,
            },
        ).first()
        value = digest(row.nonce + row.fingerprint) if row else None
    else:
        return None
    return value if value and digest(value) == proof["digest"] else None


def available(db, owner, thread, revision):
    state = db.scalar(
        text("""SELECT state FROM threads WHERE owner=:owner AND thread=:thread
        AND revision=:revision AND active IS NULL"""),
        {"owner": owner, "thread": thread, "revision": revision},
    )
    return bool(
        state and resolve(db, owner, state.get("pending"), state.get("approval"))
    )


class TurnVault:
    """claim() atomically clears persisted state. Only the winning turn can take its proof."""

    def __init__(self, engine, state):
        self.engine = engine
        self.state = state

    def save(self, key, reference, expiry):
        self.state.approval = {"digest": digest(reference), "expires": expiry}

    def take(self, key):
        proof, self.state.approval = self.state.approval, None
        if not proof:
            return None
        with self.engine.connect() as db:
            return resolve(db, key[0], key[3], proof)
