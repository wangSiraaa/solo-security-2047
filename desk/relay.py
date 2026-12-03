"""Relay mechanics: hand-offs, recalls, claims, update requests and corrections."""
from .core import (
    MAX_INSTITUTIONAL_HANDOFFS,
    active_holding,
    active_holdings,
    add_holding,
    event,
    institutions_handed_off,
    must_clerk,
    must_desk,
    must_request,
    now,
    pass_id,
    release_holding,
    qualified,
)


class RelayError(Exception):
    pass


def _hold_for(db, ticket, kind):
    pid = pass_id(ticket, kind)
    return pid, active_holding(db, pid)


def transfer_rights(db, ticket, kinds, from_holder, to_holder, mode, note=None):
    """Hand one or more rights from a current holder to a qualified reviewer.

    ``kinds`` names exactly which of read / update / countersign move.  The
    caller (CLI) proves the source actually holds that kind, so the hand-off
    states what is moving rather than implying the whole bundle.
    """
    request = must_request(db, ticket)
    product = request["product"]
    if mode not in ("solo_offline", "joint_online"):
        raise RelayError(f"unknown hand-off mode: {mode}")
    if not qualified(db, to_holder, product):
        raise RelayError(f"{to_holder} is not qualified to review {product}")

    target_desk = must_clerk(db, to_holder)["desk_id"]
    source_inst = must_clerk(db, from_holder)["institution"] if from_holder else None
    target_inst = must_clerk(db, to_holder)["institution"]

    crossing = from_holder is not None and source_inst != target_inst
    if crossing and institutions_handed_off(db, ticket) >= MAX_INSTITUTIONAL_HANDOFFS:
        raise RelayError("ticket has already crossed two institutional hand-offs")

    handed = []
    for kind in kinds:
        if kind not in ("read", "update", "countersign"):
            raise RelayError(f"unknown right kind: {kind}")
        pid, current = _hold_for(db, ticket, kind)
        if current is None:
            raise RelayError(f"{kind} right on {ticket} has no current holder")
        if from_holder is not None and current["holder"] != from_holder:
            raise RelayError(
                f"{kind} right is held by {current['holder']}, not {from_holder}"
            )

        exclusive = 1 if kind == "countersign" else 0
        if exclusive:
            live = [h for h in active_holdings(db, pid) if h["exclusive"]]
            if len(live) != 1 or live[0]["holder"] != current["holder"]:
                raise RelayError("exclusive countersign seat is already shared")

        db.execute(
            "INSERT INTO transfer(ticket,pass_id,kind,from_holder,to_holder,"
            "from_desk,to_desk,from_inst,to_inst,clause,mode,note,created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ticket, pid, kind, current["holder"], to_holder,
             current["desk_id"], target_desk, source_inst, target_inst,
             "institutional" if crossing else "local", mode, note, now()),
        )
        release_holding(db, current["holding_id"])
        add_holding(db, pid, to_holder, target_desk, mode, exclusive)
        handed.append(kind)

    event(db, ticket, from_holder, "transfer",
          to=to_holder, kinds=handed, mode=mode, note=note)
    return handed


def lend_read(db, ticket, from_holder, to_holder, mode="solo_offline", note=None):
    """Extend a read-only page to another reviewer without giving up a seat.

    A countersign (or update) holder may relay *only reading* onward: the
    target gains a read page but the source keeps its own seat, and no
    countersign authority travels with the page.  This is the "只转读" clause.
    """
    request = must_request(db, ticket)
    product = request["product"]
    if not qualified(db, to_holder, product):
        raise RelayError(f"{to_holder} is not qualified to review {product}")

    pid, _current = _hold_for(db, ticket, "read")
    # The lender must hold *some* right on the ticket, though not necessarily read.
    lender_holds = any(
        active_holding(db, pass_id(ticket, k)) is not None
        and active_holding(db, pass_id(ticket, k))["holder"] == from_holder
        for k in ("read", "update", "countersign")
    )
    if not lender_holds:
        raise RelayError(f"{from_holder} holds no right on {ticket}")

    source_inst = must_clerk(db, from_holder)["institution"]
    target_inst = must_clerk(db, to_holder)["institution"]
    crossing = source_inst != target_inst
    if crossing and institutions_handed_off(db, ticket) >= MAX_INSTITUTIONAL_HANDOFFS:
        raise RelayError("ticket has already crossed two institutional hand-offs")

    db.execute(
        "INSERT INTO transfer(ticket,pass_id,kind,from_holder,to_holder,"
        "from_desk,to_desk,from_inst,to_inst,clause,mode,note,created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (ticket, pid, "read", from_holder, to_holder,
         must_clerk(db, from_holder)["desk_id"], must_clerk(db, to_holder)["desk_id"],
         source_inst, target_inst,
         "read_grant" if crossing else "read_grant_local", mode, note, now()),
    )
    add_holding(db, pid, to_holder, must_clerk(db, to_holder)["desk_id"], mode, 0)
    event(db, ticket, from_holder, "lend-read", to=to_holder, mode=mode, note=note)
    return ["read"]


def recall_right(db, ticket, kind, by_desk, note=None):
    """A superior desk recalls a countersign seat that has not yet been used.

    Only countersign seats are taken back this way, and only while unexercised:
    once a signature has been issued the seat is no longer "unrealized".
    """
    if kind != "countersign":
        raise RelayError("only an unrealized countersign seat can be recalled")
    pid, current = _hold_for(db, ticket, kind)
    if current is None:
        raise RelayError("countersign seat has no current holder")
    used = db.execute(
        "SELECT 1 FROM signature WHERE ticket=? AND pass_id=?",
        (ticket, pid),
    ).fetchone()
    if used:
        raise RelayError("countersign seat has already been exercised")

    desk = must_desk(db, by_desk)
    db.execute(
        "INSERT INTO transfer(ticket,pass_id,kind,from_holder,to_holder,"
        "from_desk,to_desk,from_inst,to_inst,clause,mode,recall,note,created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (ticket, pid, kind, current["holder"], by_desk, current["desk_id"],
         by_desk, None, desk["institution"], "superior_recall",
         current["mode"], 1, note, now()),
    )
    release_holding(db, current["holding_id"], state="recalled")
    event(db, ticket, by_desk, "recall", kind=kind,
          former=current["holder"], note=note)
    return current["holder"]


def _both_online(db, requester, counterpart):
    requester_desk = must_clerk(db, requester)["desk_id"]
    counterpart_desk = must_clerk(db, counterpart)["desk_id"]
    a = must_desk(db, requester_desk)["online"]
    b = must_desk(db, counterpart_desk)["online"]
    return bool(a and b)


def claim_right(db, ticket, kind, requester, original_holder, mode, note=None):
    """Request a live right, e.g. the on-duty clerk taking over a busy holder.

    solo_offline: the seat stays with the current holder until that holder
    confirms the release, so the claim parks as pending.
    joint_online: if both desks are online the reassignment resolves at once;
    if not, it stays pending until the link returns.
    """
    pid, current = _hold_for(db, ticket, kind)
    if current is None:
        raise RelayError(f"{kind} right has no current holder")
    if current["holder"] != original_holder:
        raise RelayError(f"{kind} right is held by {current['holder']}")

    if mode == "joint_online":
        transact = _both_online(db, requester, original_holder)
        state = "confirmed" if transact else "pending"
    elif mode == "solo_offline":
        state = "pending"
    else:
        raise RelayError(f"unknown claim mode: {mode}")

    cur = db.execute(
        "INSERT INTO claim(ticket,pass_id,requester,original_holder,mode,state,"
        "created_at,resolved_at) VALUES (?,?,?,?,?,?,?,?)",
        (ticket, pid, requester, original_holder, mode, state, now(),
         now() if state != "pending" else None),
    )
    claim_id = cur.lastrowid

    if state == "confirmed":
        _settle_claim(db, ticket, pid, kind, claim_id, requester,
                      original_holder, mode)
    event(db, ticket, requester, "claim", kind=kind, original=original_holder,
          mode=mode, state=state, note=note)
    return claim_id, state


def _settle_claim(db, ticket, pid, kind, claim_id, requester, original_holder, mode):
    current = active_holding(db, pid)
    if current is None or current["holder"] != original_holder:
        raise RelayError("original holder no longer holds the seat")
    release_holding(db, current["holding_id"])
    add_holding(db, pid, requester, must_clerk(db, requester)["desk_id"],
                mode, 1 if kind == "countersign" else 0)
    db.execute(
        "UPDATE claim SET state='confirmed', resolved_at=? WHERE claim_id=?",
        (now(), claim_id),
    )
    event(db, ticket, requester, "claim-confirmed", kind=kind, claim=claim_id)


def confirm_claim(db, claim_id, by_holder):
    """The original holder confirms release, letting the parked claim settle."""
    claim = db.execute("SELECT * FROM claim WHERE claim_id=?", (claim_id,)).fetchone()
    if claim is None:
        raise RelayError(f"unknown claim: {claim_id}")
    if claim["state"] != "pending":
        raise RelayError(f"claim is already {claim['state']}")
    if claim["original_holder"] != by_holder:
        raise RelayError("only the original holder can confirm this release")
    kind = db.execute(
        "SELECT kind FROM right_pass WHERE pass_id=?", (claim["pass_id"],)
    ).fetchone()["kind"]
    _settle_claim(db, claim["ticket"], claim["pass_id"], kind, claim_id,
                  claim["requester"], by_holder, claim["mode"])
    return db.execute(
        "SELECT * FROM claim WHERE claim_id=?", (claim_id,)
    ).fetchone()


def reject_claim(db, claim_id, by_holder):
    claim = db.execute("SELECT * FROM claim WHERE claim_id=?", (claim_id,)).fetchone()
    if claim is None:
        raise RelayError(f"unknown claim: {claim_id}")
    if claim["state"] != "pending":
        raise RelayError(f"claim is already {claim['state']}")
    if claim["original_holder"] != by_holder:
        raise RelayError("only the original holder can withdraw this release")
    db.execute(
        "UPDATE claim SET state='rejected', resolved_at=? WHERE claim_id=?",
        (now(), claim_id),
    )
    event(db, claim["ticket"], by_holder, "claim-rejected", claim=claim_id)
    return db.execute(
        "SELECT * FROM claim WHERE claim_id=?", (claim_id,)
    ).fetchone()


def request_update(db, ticket, requested_by, note=None):
    """File an outstanding refresh/update request on an already-answered ticket."""
    clerk = must_clerk(db, requested_by)
    cur = db.execute(
        "INSERT INTO update_request(ticket,requested_by,desk_id,note,status,created_at)"
        " VALUES (?,?,?,?, 'pending', ?)",
        (ticket, requested_by, clerk["desk_id"], note, now()),
    )
    event(db, ticket, requested_by, "request-update", note=note)
    return cur.lastrowid


def answer_update(db, update_id, by_clerk, note=None):
    row = db.execute(
        "SELECT * FROM update_request WHERE update_id=?", (update_id,)
    ).fetchone()
    if row is None:
        raise RelayError(f"unknown update request: {update_id}")
    if row["status"] != "pending":
        raise RelayError(f"update request is already {row['status']}")
    db.execute(
        "UPDATE update_request SET status='answered', resolved_at=? WHERE update_id=?",
        (now(), update_id),
    )
    event(db, row["ticket"], by_clerk, "answer-update",
          update=update_id, note=note)
    return row["ticket"]


def raise_correction(db, ticket, raised_by, note=None):
    clerk = must_clerk(db, raised_by)
    cur = db.execute(
        "INSERT INTO correction(ticket,raised_by,desk_id,note,state,created_at)"
        " VALUES (?,?,?,?, 'open', ?)",
        (ticket, raised_by, clerk["desk_id"], note, now()),
    )
    event(db, ticket, raised_by, "raise-correction", note=note)
    return cur.lastrowid


def resolve_correction(db, correction_id, ticket, modes, note=None):
    """Resolve a correction, but honour the disconnection rule.

    In joint_online mode, if either desk involved cannot currently be reached,
    the correction is parked as pending_verification because the two sides
    cannot confirm whether the countersign was actually issued.  In
    solo_offline mode an offline holder's issuance is authoritative, so the
    resolution can proceed.
    """
    cor = db.execute(
        "SELECT * FROM correction WHERE correction_id=?", (correction_id,)
    ).fetchone()
    if cor is None:
        raise RelayError(f"unknown correction: {correction_id}")
    if cor["state"] not in ("open", "pending_verification"):
        raise RelayError(f"correction is already {cor['state']}")

    offline = any(not must_desk(db, d)["online"] for d in modes.get("desks", []))
    joint = any(m == "joint_online" for m in modes.get("modes", []))
    if joint and offline:
        db.execute(
            "UPDATE correction SET state='pending_verification' WHERE correction_id=?",
            (correction_id,),
        )
        event(db, ticket, cor["raised_by"], "correction-pending",
              correction=correction_id, note=note)
        return "pending_verification"

    _verify_or_reject(db, cor, note)
    return "verified" if db.execute(
        "SELECT state FROM correction WHERE correction_id=?",
        (correction_id,),
    ).fetchone()["state"] == "verified" else "rejected"


def _verify_or_reject(db, cor, note):
    """A signed countersign settles the ambiguity; absence refutes the claim."""
    issued = db.execute(
        "SELECT 1 FROM signature WHERE ticket=? AND kind='countersign'"
        " AND created_at>=?",
        (cor["ticket"], cor["created_at"]),
    ).fetchone()
    state = "verified" if issued else "rejected"
    db.execute(
        "UPDATE correction SET state=?, resolved_at=? WHERE correction_id=?",
        (state, now(), cor["correction_id"]),
    )
    event(db, cor["ticket"], cor["raised_by"], "correction-resolved",
          correction=cor["correction_id"], state=state, note=note)
    return state


def reconcile_corrections(db, ticket):
    """After a link is restored, settle any parked corrections."""
    rows = db.execute(
        "SELECT * FROM correction WHERE ticket=? AND state='pending_verification'",
        (ticket,),
    ).fetchall()
    results = []
    for cor in rows:
        state = _verify_or_reject(db, cor, "link restored")
        results.append({"correction": cor["correction_id"], "state": state})
    return results


def set_connectivity(db, desk_id, online):
    db.execute("UPDATE desk SET online=? WHERE desk_id=?", (1 if online else 0, desk_id))
    event(db, None, desk_id, "connectivity", online=bool(online))
