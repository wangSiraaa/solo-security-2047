"""The receiving desk: who may sign, and whether a registration number can be drawn."""
from .core import (
    active_holding,
    event,
    must_clerk,
    must_desk,
    must_request,
    now,
    pass_id,
    qualified,
)
from .relay import RelayError


def _live_holder(db, ticket, kind, holder):
    pid = pass_id(ticket, kind)
    row = active_holding(db, pid)
    if row is None or row["holder"] != holder:
        return None
    return row


def _used_right(db, ticket, kind, holder):
    return db.execute(
        "SELECT 1 FROM signature WHERE ticket=? AND pass_id=? AND holder=?",
        (ticket, pass_id(ticket, kind), holder),
    ).fetchone() is not None


def _desk_accepting(db, desk_id):
    return bool(must_desk(db, desk_id)["accepting"])


def issue_signature(db, clerk_id, ticket, kind, offline=False):
    """Exercise a right the caller actually holds.

    - Exercise requires a live holding of that kind (read page alone is not
      enough to countersign).
    - Countersign is exclusive: once a holder signs, that seat is spent.
    - A paused desk leaves a to-do instead of issuing; it cannot draw a
      registration slot number either.
    """
    if kind not in ("advice", "countersign"):
        raise RelayError(f"cannot issue a {kind} signature")
    request = must_request(db, ticket)
    product = request["product"]
    clerk = must_clerk(db, clerk_id)
    desk_id = clerk["desk_id"]

    if not qualified(db, clerk_id, product):
        raise RelayError(f"{clerk_id} is not qualified to review {product}")

    right_kind = "countersign" if kind == "countersign" else "read"
    holding = _live_holder(db, ticket, right_kind, clerk_id)
    if holding is None:
        raise RelayError(
            f"{clerk_id} does not currently hold the {right_kind} right on {ticket}"
        )
    if kind == "countersign" and _used_right(db, ticket, "countersign", clerk_id):
        raise RelayError("exclusive countersign seat has already been exercised")

    if not _desk_accepting(db, desk_id):
        db.execute(
            "INSERT INTO todo(desk_id,ticket,kind,detail,status,created_at)"
            " VALUES (?,?,?,?, 'open', ?)",
            (desk_id, ticket, "issue-blocked",
             f"{kind} for {clerk_id}; intake paused", now()),
        )
        event(db, ticket, clerk_id, "issue-blocked",
              kind=kind, desk="paused")
        return {"status": "blocked", "todo": True, "desk": desk_id}

    if kind == "countersign":
        reg = draw_registration(db, desk_id, product)
        if reg is None:
            return {"status": "blocked", "todo": True, "desk": desk_id,
                    "reason": "no registration slot"}
        cur = db.execute(
            "INSERT INTO signature(ticket,pass_id,holder,desk_id,kind,offline,"
            "registration_no,status,created_at) VALUES (?,?,?,?,?,?,?, 'issued', ?)",
            (ticket, pass_id(ticket, right_kind), clerk_id, desk_id,
             kind, 1 if offline else 0, reg, now()),
        )
        db.execute(
            "INSERT INTO advice(ticket,signed_by,desk_id,registration_no,status,"
            "created_at) VALUES (?,?,?,?, 'advice', ?)",
            (ticket, clerk_id, desk_id, reg, now()),
        )
        event(db, ticket, clerk_id, "countersign",
              registration=reg, offline=bool(offline))
        return {"status": "countersigned", "registration_no": reg,
                "signature_id": cur.lastrowid, "advice_sheet": True}

    cur = db.execute(
        "INSERT INTO signature(ticket,pass_id,holder,desk_id,kind,offline,"
        "registration_no,status,created_at) VALUES (?,?,?,?,?,?, NULL, 'issued', ?)",
        (ticket, pass_id(ticket, right_kind), clerk_id, desk_id,
         kind, 1 if offline else 0, now()),
    )
    advice_id = db.execute(
        "INSERT INTO advice(ticket,signed_by,desk_id,registration_no,status,"
        "created_at) VALUES (?,?,?,NULL, 'advice', ?)",
        (ticket, clerk_id, desk_id, now()),
    ).lastrowid
    event(db, ticket, clerk_id, "advice", offline=bool(offline))
    return {"status": "advised", "signature_id": cur.lastrowid,
            "advice_id": advice_id}


def draw_registration(db, desk_id, product):
    """Consume one registration slot from an accepting desk."""
    row = db.execute(
        "SELECT * FROM registration_slot WHERE desk_id=? AND product=?",
        (desk_id, product),
    ).fetchone()
    if row is None or row["remaining"] <= 0:
        return None
    no = row["next_no"]
    db.execute(
        "UPDATE registration_slot SET next_no=next_no+1, remaining=remaining-1"
        " WHERE desk_id=? AND product=?",
        (desk_id, product),
    )
    return f"{desk_id}/{product}/{no:04d}"


def submit_advice(db, advice_id):
    """Convert an advice sheet into a submittable record (next registration slot).

    A paused desk cannot turn even a valid advice sheet into a submitted number,
    so it parks a to-do and refuses the submission.
    """
    advice = db.execute("SELECT * FROM advice WHERE advice_id=?", (advice_id,)).fetchone()
    if advice is None:
        raise RelayError(f"unknown advice: {advice_id}")
    if advice["status"] == "submitted":
        raise RelayError("advice has already been submitted")
    request = must_request(db, advice["ticket"])
    desk_id = advice["desk_id"]

    if not _desk_accepting(db, desk_id):
        db.execute(
            "INSERT INTO todo(desk_id,ticket,kind,detail,status,created_at)"
            " VALUES (?,?,?,?, 'open', ?)",
            (desk_id, advice["ticket"], "submit-blocked",
             f"advice {advice_id} ready; intake paused", now()),
        )
        event(db, advice["ticket"], advice["signed_by"], "submit-blocked",
              advice=advice_id)
        return {"status": "blocked", "todo": True, "desk": desk_id}

    reg = draw_registration(db, desk_id, request["product"])
    if reg is None:
        return {"status": "blocked", "todo": True, "desk": desk_id,
                "reason": "no registration slot"}
    db.execute(
        "UPDATE advice SET status='submitted', registration_no=? WHERE advice_id=?",
        (reg, advice_id),
    )
    db.execute(
        "UPDATE signature SET status='submitted' WHERE ticket=? AND holder=?"
        " AND kind='countersign' AND status='issued'",
        (advice["ticket"], advice["signed_by"]),
    )
    event(db, advice["ticket"], advice["signed_by"], "submit-advice",
          advice=advice_id, registration=reg)
    return {"status": "submitted", "registration_no": reg, "advice_id": advice_id}
