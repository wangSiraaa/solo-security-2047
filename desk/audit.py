"""Read-only explanations for the independent audit terminal."""
from .core import active_holdings, must_request, pass_id


def _holder_rows(db, ticket):
    out = []
    for kind in ("read", "update", "countersign"):
        pid = pass_id(ticket, kind)
        for h in active_holdings(db, pid):
            out.append({
                "right": kind,
                "holder": h["holder"],
                "desk": h["desk_id"],
                "exclusive": bool(h["exclusive"]),
                "mode": h["mode"],
                "state": h["state"],
            })
    return out


def _history(db, ticket):
    """Every transfer, claim and signature touching the ticket, in order."""
    rows = [dict(r, _kind="transfer") for r in db.execute(
        "SELECT transfer_id,kind,from_holder,to_holder,clause,mode,recall,"
        "created_at FROM transfer WHERE ticket=? ORDER BY transfer_id", (ticket,)
    )]
    rows += [dict(r, _kind="claim") for r in db.execute(
        "SELECT claim_id,pass_id,requester,original_holder,mode,state,created_at"
        " FROM claim WHERE ticket=? ORDER BY claim_id", (ticket,)
    )]
    rows += [dict(r, _kind="signature") for r in db.execute(
        "SELECT signature_id,pass_id,holder,kind,offline,registration_no,status,"
        "created_at FROM signature WHERE ticket=? ORDER BY signature_id", (ticket,)
    )]
    return rows


def who_holds(db, ticket):
    """Explain who currently holds what on a ticket, and who held it before."""
    must_request(db, ticket)
    holders = _holder_rows(db, ticket)
    read_ever = [dict(r) for r in db.execute(
        "SELECT holder, desk_id, acquired_at, released_at, state FROM holding"
        " WHERE pass_id=? ORDER BY holding_id", (pass_id(ticket, "read"),)
    )]
    countersign_used = [dict(r) for r in db.execute(
        "SELECT holder, registration_no, created_at FROM signature"
        " WHERE ticket=? AND kind='countersign' ORDER BY signature_id", (ticket,)
    )]
    history = _history(db, ticket)
    return {
        "ticket": ticket,
        "now_holds": holders,
        "read_page_history": read_ever,
        "countersign_usage": countersign_used,
        "history": history,
    }


def outstanding_updates(db, ticket=None):
    """List update requests still awaiting an answer (old refresh asks)."""
    sql = ("SELECT update_id,ticket,requested_by,desk_id,note,status,created_at"
           " FROM update_request WHERE status='pending'")
    args = ()
    if ticket is not None:
        sql += " AND ticket=?"
        args = (ticket,)
    sql += " ORDER BY update_id"
    return [dict(r) for r in db.execute(sql, args)]


def open_corrections(db, ticket=None):
    sql = ("SELECT correction_id,ticket,raised_by,desk_id,state,note,created_at"
           " FROM correction WHERE state IN('open','pending_verification')")
    args = ()
    if ticket is not None:
        sql += " AND ticket=?"
        args = (ticket,)
    sql += " ORDER BY correction_id"
    return [dict(r) for r in db.execute(sql, args)]


def open_todos(db, desk_id=None):
    """Pending items a receiving desk left behind (e.g. while intake was paused)."""
    sql = ("SELECT todo_id,desk_id,ticket,kind,detail,status,created_at"
           " FROM todo WHERE status='open'")
    args = ()
    if desk_id is not None:
        sql += " AND desk_id=?"
        args = (desk_id,)
    sql += " ORDER BY todo_id"
    return [dict(r) for r in db.execute(sql, args)]


def trace(db, ticket=None):
    sql = "SELECT * FROM event"
    args = ()
    if ticket is not None:
        sql += " WHERE ticket=?"
        args = (ticket,)
    sql += " ORDER BY event_id"
    return [dict(r) for r in db.execute(sql, args)]
