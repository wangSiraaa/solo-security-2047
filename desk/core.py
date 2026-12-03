"""Schema, connection helpers and small lookups for the relay intake desk.

The ledger is append-heavy on purpose: every hand-off, signature, correction
and answer is recorded, so an independent audit terminal can later explain
"who holds which right now, and who ever held it before".
"""
import json
import sqlite3
from datetime import datetime, timezone

# The clause allows a ticket to cross institution boundaries at most twice.
MAX_INSTITUTIONAL_HANDOFFS = 2

KINDS = ("read", "update", "countersign")
MODES = ("solo_offline", "joint_online")

SCHEMA = """
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS desk (
    desk_id     TEXT PRIMARY KEY,
    institution TEXT NOT NULL,
    duty_clerk  TEXT,
    accepting   INTEGER NOT NULL DEFAULT 1,
    online      INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS clerk (
    clerk_id    TEXT PRIMARY KEY,
    desk_id     TEXT NOT NULL,
    institution TEXT NOT NULL,
    active      INTEGER NOT NULL DEFAULT 1,
    acting      INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS qualification (
    clerk_id TEXT NOT NULL,
    product  TEXT NOT NULL,
    PRIMARY KEY (clerk_id, product)
);

CREATE TABLE IF NOT EXISTS request (
    ticket      TEXT PRIMARY KEY,
    applicant   TEXT NOT NULL,
    product     TEXT NOT NULL,
    origin_desk TEXT,
    status      TEXT NOT NULL DEFAULT 'open',
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS response (
    seq        INTEGER PRIMARY KEY,
    ticket     TEXT REFERENCES request(ticket),
    clerk      TEXT NOT NULL,
    decision   TEXT CHECK(decision IN('accepted','denied','more-info')),
    created_at TEXT NOT NULL
);

-- One row per transferable right on a ticket.
CREATE TABLE IF NOT EXISTS right_pass (
    pass_id    TEXT PRIMARY KEY,
    ticket     TEXT NOT NULL,
    kind       TEXT NOT NULL CHECK(kind IN('read','update','countersign')),
    exclusive  INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

-- Holders over time.  read/update rights may have several live holders;
-- countersign is exclusive and keeps at most one unreleased holder.
CREATE TABLE IF NOT EXISTS holding (
    holding_id  INTEGER PRIMARY KEY,
    pass_id     TEXT NOT NULL,
    holder      TEXT NOT NULL,
    desk_id     TEXT,
    exclusive   INTEGER NOT NULL DEFAULT 0,
    mode        TEXT NOT NULL DEFAULT 'solo_offline',
    state       TEXT NOT NULL DEFAULT 'active'
                CHECK(state IN('active','pending_release','released','recalled')),
    acquired_at TEXT NOT NULL,
    released_at TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_holding_exclusive
    ON holding(pass_id) WHERE released_at IS NULL AND exclusive=1;

CREATE TABLE IF NOT EXISTS transfer (
    transfer_id INTEGER PRIMARY KEY,
    ticket      TEXT NOT NULL,
    pass_id     TEXT NOT NULL,
    kind        TEXT NOT NULL,
    from_holder TEXT,
    to_holder   TEXT NOT NULL,
    from_desk   TEXT,
    to_desk     TEXT,
    from_inst   TEXT,
    to_inst     TEXT,
    clause      TEXT,
    mode        TEXT NOT NULL DEFAULT 'solo_offline',
    attested    INTEGER NOT NULL DEFAULT 0,
    recall      INTEGER NOT NULL DEFAULT 0,
    note        TEXT,
    created_at  TEXT NOT NULL
);

-- A request to take over a right.  In solo_offline mode it waits for the
-- current holder to confirm the release; in joint_online it resolves at once.
CREATE TABLE IF NOT EXISTS claim (
    claim_id        INTEGER PRIMARY KEY,
    ticket          TEXT NOT NULL,
    pass_id         TEXT NOT NULL,
    requester       TEXT NOT NULL,
    original_holder TEXT,
    mode            TEXT NOT NULL,
    state           TEXT NOT NULL DEFAULT 'pending'
                    CHECK(state IN('pending','confirmed','rejected')),
    created_at      TEXT NOT NULL,
    resolved_at     TEXT
);

CREATE TABLE IF NOT EXISTS signature (
    signature_id    INTEGER PRIMARY KEY,
    ticket          TEXT NOT NULL,
    pass_id         TEXT,
    holder          TEXT NOT NULL,
    desk_id         TEXT,
    kind            TEXT NOT NULL CHECK(kind IN('advice','countersign')),
    offline         INTEGER NOT NULL DEFAULT 0,
    registration_no TEXT,
    status          TEXT NOT NULL DEFAULT 'issued',
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS advice (
    advice_id       INTEGER PRIMARY KEY,
    ticket          TEXT NOT NULL,
    signed_by       TEXT NOT NULL,
    desk_id         TEXT NOT NULL,
    registration_no TEXT,
    status          TEXT NOT NULL CHECK(status IN('advice','submitted')),
    created_at      TEXT NOT NULL
);

-- Registration slots per desk and product; a desk that paused intake cannot
-- draw a number even when it already holds an advice sheet.
CREATE TABLE IF NOT EXISTS registration_slot (
    desk_id    TEXT NOT NULL,
    product    TEXT NOT NULL,
    next_no    INTEGER NOT NULL DEFAULT 1,
    remaining  INTEGER NOT NULL DEFAULT 1000000,
    PRIMARY KEY (desk_id, product)
);

CREATE TABLE IF NOT EXISTS update_request (
    update_id    INTEGER PRIMARY KEY,
    ticket       TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    desk_id      TEXT,
    note         TEXT,
    status       TEXT NOT NULL DEFAULT 'pending'
                 CHECK(status IN('pending','answered','withdrawn')),
    created_at   TEXT NOT NULL,
    resolved_at  TEXT
);

CREATE TABLE IF NOT EXISTS correction (
    correction_id INTEGER PRIMARY KEY,
    ticket        TEXT NOT NULL,
    raised_by     TEXT NOT NULL,
    desk_id       TEXT,
    note          TEXT,
    state         TEXT NOT NULL DEFAULT 'open'
                  CHECK(state IN('open','pending_verification','verified','rejected')),
    created_at    TEXT NOT NULL,
    resolved_at   TEXT
);

CREATE TABLE IF NOT EXISTS todo (
    todo_id    INTEGER PRIMARY KEY,
    desk_id    TEXT NOT NULL,
    ticket     TEXT NOT NULL,
    kind       TEXT NOT NULL,
    detail     TEXT,
    status     TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS event (
    event_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket     TEXT,
    actor      TEXT,
    action     TEXT,
    detail     TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_event_ticket ON event(ticket, event_id);
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def open_db(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def event(db, ticket, actor, action, **detail):
    db.execute(
        "INSERT INTO event(ticket,actor,action,detail,created_at) VALUES (?,?,?,?,?)",
        (ticket, actor, action,
         json.dumps(detail, ensure_ascii=False, default=str), now()),
    )


def must_request(db, ticket):
    row = db.execute("SELECT * FROM request WHERE ticket=?", (ticket,)).fetchone()
    if row is None:
        raise KeyError(f"unknown request: {ticket}")
    return row


def must_desk(db, desk_id):
    row = db.execute("SELECT * FROM desk WHERE desk_id=?", (desk_id,)).fetchone()
    if row is None:
        raise KeyError(f"unknown desk: {desk_id}")
    return row


def must_clerk(db, clerk_id):
    row = db.execute("SELECT * FROM clerk WHERE clerk_id=?", (clerk_id,)).fetchone()
    if row is None:
        raise KeyError(f"unknown clerk: {clerk_id}")
    return row


def pass_id(ticket, kind):
    return f"{ticket}:{kind}"


def qualified(db, clerk_id, product):
    return db.execute(
        "SELECT 1 FROM qualification WHERE clerk_id=? AND product=?",
        (clerk_id, product),
    ).fetchone() is not None


def ensure_passes(db, ticket, initial_holder, initial_desk, mode="solo_offline"):
    """Create the three rights for a ticket and seat them with the first receiver."""
    made = []
    for kind, exclusive in (("read", 0), ("update", 0), ("countersign", 1)):
        pid = pass_id(ticket, kind)
        row = db.execute("SELECT * FROM right_pass WHERE pass_id=?", (pid,)).fetchone()
        if row is None:
            db.execute(
                "INSERT INTO right_pass(pass_id,ticket,kind,exclusive,created_at)"
                " VALUES (?,?,?,?,?)",
                (pid, ticket, kind, exclusive, now()),
            )
            if initial_holder:
                add_holding(db, pid, initial_holder, initial_desk, mode, exclusive)
            made.append(kind)
    return made


def add_holding(db, pid, holder, desk_id, mode, exclusive, state="active"):
    cur = db.execute(
        "INSERT INTO holding(pass_id,holder,desk_id,exclusive,mode,state,acquired_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (pid, holder, desk_id, exclusive, mode, state, now()),
    )
    return cur.lastrowid


def active_holding(db, pid):
    return db.execute(
        "SELECT * FROM holding WHERE pass_id=? AND released_at IS NULL"
        " ORDER BY holding_id DESC LIMIT 1",
        (pid,),
    ).fetchone()


def active_holdings(db, pid):
    return db.execute(
        "SELECT * FROM holding WHERE pass_id=? AND released_at IS NULL"
        " ORDER BY holding_id",
        (pid,),
    ).fetchall()


def release_holding(db, holding_id, state="released"):
    db.execute(
        "UPDATE holding SET state=?, released_at=? WHERE holding_id=?",
        (state, now(), holding_id),
    )


def institutions_handed_off(db, ticket):
    """Count normal (non-recall) transfers that crossed institution lines."""
    return db.execute(
        "SELECT COUNT(*) FROM transfer"
        " WHERE ticket=? AND recall=0 AND from_inst IS NOT NULL"
        " AND to_inst IS NOT NULL AND from_inst<>to_inst",
        (ticket,),
    ).fetchone()[0]


def ticket_view(db, ticket):
    """Legacy-shaped view: request fields plus the response trail."""
    request = must_request(db, ticket)
    changes = [dict(row) for row in db.execute(
        "SELECT clerk, decision FROM response WHERE ticket=? ORDER BY seq", (ticket,)
    )]
    return {**dict(request), "responses": changes,
            "status": changes[-1]["decision"] if changes else "open"}
