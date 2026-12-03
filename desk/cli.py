"""Command line for the relay intake desk."""
import argparse
import json
import sys

from . import audit, relay
from .core import (
    event,
    open_db,
    ensure_passes,
    now,
    ticket_view,
)
from .receive import issue_signature, submit_advice
from .relay import RelayError


def _emit(obj):
    print(json.dumps(obj, ensure_ascii=False, default=str))


def _describe_rights(db, ticket):
    from .core import active_holdings, pass_id
    out = {}
    for kind in ("read", "update", "countersign"):
        out[kind] = [
            {"holder": h["holder"], "desk": h["desk_id"], "mode": h["mode"],
             "exclusive": bool(h["exclusive"]), "state": h["state"]}
            for h in active_holdings(db, pass_id(ticket, kind))
        ]
    return out


def build_parser():
    parser = argparse.ArgumentParser(description="relay intake desk (synthetic data)")
    parser.add_argument("--db", default="intake.db")
    actions = parser.add_subparsers(dest="action", required=True)

    # legacy intake surface
    sub = actions.add_parser("submit", help="file a new access request")
    sub.add_argument("ticket")
    sub.add_argument("applicant")
    sub.add_argument("product")
    sub.add_argument("--desk", help="origin desk (enables right passes)")
    sub.add_argument("--holder", help="seat the three rights with this reviewer")
    sub.add_argument("--mode", default="solo_offline",
                     choices=["solo_offline", "joint_online"])

    resp = actions.add_parser("respond", help="record an answer on a request")
    resp.add_argument("ticket")
    resp.add_argument("clerk")
    resp.add_argument("decision", choices=["accepted", "denied", "more-info"])

    show = actions.add_parser("show", help="legacy request view")
    show.add_argument("ticket")

    # roster and connectivity setup (synthetic data)
    d = actions.add_parser("desk-add", help="register a desk / institution")
    d.add_argument("desk_id")
    d.add_argument("institution")
    d.add_argument("--duty")
    d.add_argument("--pause", action="store_true")
    d.add_argument("--offline", action="store_true")

    c = actions.add_parser("clerk-add", help="register a reviewer / clerk")
    c.add_argument("clerk_id")
    c.add_argument("desk_id")
    c.add_argument("--product", action="append", default=[],
                   help="product this clerk is qualified to review (repeatable)")
    c.add_argument("--acting", action="store_true", help="acting on-duty cover")
    c.add_argument("--inactive", action="store_true")

    q = actions.add_parser("qualify", help="grant a review qualification")
    q.add_argument("clerk_id")
    q.add_argument("product")

    pause = actions.add_parser("desk-pause", help="pause or resume intake")
    pause.add_argument("desk_id")
    pause.add_argument("state", choices=["on", "off"])

    conn = actions.add_parser("desk-online", help="set desk connectivity")
    conn.add_argument("desk_id")
    conn.add_argument("state", choices=["on", "off"])

    slot = actions.add_parser("slot-add", help="give a desk registration slots")
    slot.add_argument("desk_id")
    slot.add_argument("product")
    slot.add_argument("--count", type=int, default=1000000)

    staff = actions.add_parser("clerk-leave", help="mark a holder as departed")
    staff.add_argument("clerk_id")

    # relay surface
    tr = actions.add_parser("transfer", help="hand specific rights to a reviewer")
    tr.add_argument("ticket")
    tr.add_argument("kinds", help="comma list of read,update,countersign")
    tr.add_argument("from_holder")
    tr.add_argument("to_holder")
    tr.add_argument("--mode", default="solo_offline",
                    choices=["solo_offline", "joint_online"])
    tr.add_argument("--note")

    lr = actions.add_parser("lend-read", help="extend a read-only page without giving a seat")
    lr.add_argument("ticket")
    lr.add_argument("from_holder")
    lr.add_argument("to_holder")
    lr.add_argument("--mode", default="solo_offline",
                    choices=["solo_offline", "joint_online"])
    lr.add_argument("--note")

    rc = actions.add_parser("recall", help="recall an unrealized countersign seat")
    rc.add_argument("ticket")
    rc.add_argument("kind", choices=["countersign"])
    rc.add_argument("desk_id")
    rc.add_argument("--note")

    cl = actions.add_parser("claim", help="request a live right (busy holder)")
    cl.add_argument("ticket")
    cl.add_argument("kind", choices=["read", "update", "countersign"])
    cl.add_argument("requester")
    cl.add_argument("original_holder")
    cl.add_argument("--mode", default="solo_offline",
                    choices=["solo_offline", "joint_online"])
    cl.add_argument("--note")

    cc = actions.add_parser("claim-confirm", help="original holder confirms release")
    cc.add_argument("claim_id", type=int)
    cc.add_argument("by_holder")

    cr = actions.add_parser("claim-reject", help="original holder withdraws release")
    cr.add_argument("claim_id", type=int)
    cr.add_argument("by_holder")

    up = actions.add_parser("request-update", help="file an outstanding update ask")
    up.add_argument("ticket")
    up.add_argument("clerk")
    up.add_argument("--note")

    ua = actions.add_parser("answer-update", help="answer an update ask")
    ua.add_argument("update_id", type=int)
    ua.add_argument("clerk")
    ua.add_argument("--note")

    co = actions.add_parser("correction", help="raise a correction from a holder's desk")
    co.add_argument("ticket")
    co.add_argument("clerk")
    co.add_argument("--note")

    rs = actions.add_parser("correction-resolve", help="resolve a correction")
    rs.add_argument("correction_id", type=int)
    rs.add_argument("ticket")
    rs.add_argument("--desk", action="append", default=[],
                    help="desk whose reachability matters (repeatable)")
    rs.add_argument("--mode", action="append", default=[],
                    choices=["solo_offline", "joint_online"])
    rs.add_argument("--note")

    rec = actions.add_parser("correction-reconcile",
                             help="settle parked corrections once a link returns")
    rec.add_argument("ticket")

    sg = actions.add_parser("countersign", help="exercise a held countersign seat")
    sg.add_argument("ticket")
    sg.add_argument("clerk")
    sg.add_argument("--offline", action="store_true", help="sign while disconnected")

    adv = actions.add_parser("advise", help="issue a read-based advice sheet")
    adv.add_argument("ticket")
    adv.add_argument("clerk")
    adv.add_argument("--offline", action="store_true")

    sba = actions.add_parser("submit-advice", help="turn an advice sheet into a submission")
    sba.add_argument("advice_id", type=int)

    # audit surface
    w = actions.add_parser("who", help="explain who holds what now")
    w.add_argument("ticket")

    ou = actions.add_parser("outstanding", help="list update asks still awaiting an answer")
    ou.add_argument("ticket", nargs="?")

    oc = actions.add_parser("corrections", help="list open corrections")
    oc.add_argument("ticket", nargs="?")

    td = actions.add_parser("todos", help="list pending receiver to-dos")
    td.add_argument("desk", nargs="?")

    trc = actions.add_parser("trace", help="full audit event trail")
    trc.add_argument("ticket", nargs="?")

    return parser


def dispatch(db, args):
    a = args.action

    # legacy intake surface ------------------------------------------------
    if a == "submit":
        db.execute("INSERT INTO request(ticket,applicant,product,origin_desk,created_at)"
                   " VALUES (?,?,?,?,?)",
                   (args.ticket, args.applicant, args.product, args.desk, now()))
        if args.holder:
            ensure_passes(db, args.ticket, args.holder, args.desk, args.mode)
        event(db, args.ticket, "intake", "submit", applicant=args.applicant,
              product=args.product, desk=args.desk)
        return ticket_view(db, args.ticket)
    if a == "respond":
        db.execute("INSERT INTO response(ticket,clerk,decision,created_at) VALUES (?,?,?,?)",
                   (args.ticket, args.clerk, args.decision, now()))
        event(db, args.ticket, args.clerk, "respond", decision=args.decision)
        return ticket_view(db, args.ticket)
    if a == "show":
        return ticket_view(db, args.ticket)

    # roster and connectivity setup ---------------------------------------
    if a == "desk-add":
        db.execute("INSERT OR REPLACE INTO desk(desk_id,institution,duty_clerk,"
                   "accepting,online) VALUES (?,?,?,?,?)",
                   (args.desk_id, args.institution, args.duty,
                    0 if args.pause else 1, 0 if args.offline else 1))
        event(db, None, args.desk_id, "desk-add", institution=args.institution)
        return {"desk": args.desk_id, "institution": args.institution}
    if a == "clerk-add":
        db.execute("INSERT OR REPLACE INTO clerk(clerk_id,desk_id,institution,active,acting)"
                   " VALUES (?,?,?,?,?)",
                   (args.clerk_id, args.desk_id,
                    db.execute("SELECT institution FROM desk WHERE desk_id=?",
                               (args.desk_id,)).fetchone()["institution"],
                    0 if args.inactive else 1, 1 if args.acting else 0))
        for p in args.product:
            db.execute("INSERT OR IGNORE INTO qualification(clerk_id,product) VALUES (?,?)",
                       (args.clerk_id, p))
        event(db, None, args.clerk_id, "clerk-add", desk=args.desk_id,
              products=args.product, acting=bool(args.acting))
        return {"clerk": args.clerk_id, "desk": args.desk_id,
                "products": args.product, "acting": bool(args.acting)}
    if a == "qualify":
        db.execute("INSERT OR IGNORE INTO qualification(clerk_id,product) VALUES (?,?)",
                   (args.clerk_id, args.product))
        return {"clerk": args.clerk_id, "qualified_for": args.product}
    if a == "desk-pause":
        accepting = 0 if args.state == "off" else 1
        db.execute("UPDATE desk SET accepting=? WHERE desk_id=?", (accepting, args.desk_id))
        event(db, None, args.desk_id, "desk-pause", accepting=bool(accepting))
        return {"desk": args.desk_id, "accepting": bool(accepting)}
    if a == "desk-online":
        online = 1 if args.state == "on" else 0
        db.execute("UPDATE desk SET online=? WHERE desk_id=?", (online, args.desk_id))
        event(db, None, args.desk_id, "connectivity", online=bool(online))
        return {"desk": args.desk_id, "online": bool(online)}
    if a == "slot-add":
        db.execute("INSERT OR REPLACE INTO registration_slot(desk_id,product,next_no,remaining)"
                   " VALUES (?,?,1,?)", (args.desk_id, args.product, args.count))
        event(db, None, args.desk_id, "slot-add", product=args.product, count=args.count)
        return {"desk": args.desk_id, "product": args.product, "slots": args.count}
    if a == "clerk-leave":
        db.execute("UPDATE clerk SET active=0 WHERE clerk_id=?", (args.clerk_id,))
        event(db, None, args.clerk_id, "clerk-leave")
        return {"clerk": args.clerk_id, "active": False}

    # relay surface -----------------------------------------------------
    if a == "transfer":
        kinds = [k.strip() for k in args.kinds.split(",") if k.strip()]
        handed = relay.transfer_rights(db, args.ticket, kinds, args.from_holder,
                                       args.to_holder, args.mode, args.note)
        return {"ticket": args.ticket, "handed": handed,
                "to": args.to_holder, "holds": _describe_rights(db, args.ticket)}
    if a == "lend-read":
        handed = relay.lend_read(db, args.ticket, args.from_holder, args.to_holder,
                                 args.mode, args.note)
        return {"ticket": args.ticket, "handed": handed, "to": args.to_holder,
                "holds": _describe_rights(db, args.ticket)}
    if a == "recall":
        former = relay.recall_right(db, args.ticket, args.kind, args.desk_id, args.note)
        return {"ticket": args.ticket, "recalled_from": former,
                "holds": _describe_rights(db, args.ticket)}
    if a == "claim":
        claim_id, state = relay.claim_right(db, args.ticket, args.kind, args.requester,
                                            args.original_holder, args.mode, args.note)
        return {"claim": claim_id, "state": state,
                "holds": _describe_rights(db, args.ticket)}
    if a == "claim-confirm":
        claim = relay.confirm_claim(db, args.claim_id, args.by_holder)
        return {"claim": args.claim_id, "state": claim["state"],
                "holds": _describe_rights(db, claim["ticket"])}
    if a == "claim-reject":
        claim = relay.reject_claim(db, args.claim_id, args.by_holder)
        return {"claim": args.claim_id, "state": claim["state"]}
    if a == "request-update":
        uid = relay.request_update(db, args.ticket, args.clerk, args.note)
        return {"update": uid, "ticket": args.ticket, "status": "pending"}
    if a == "answer-update":
        t = relay.answer_update(db, args.update_id, args.clerk, args.note)
        return {"update": args.update_id, "ticket": t, "status": "answered"}
    if a == "correction":
        cid = relay.raise_correction(db, args.ticket, args.clerk, args.note)
        return {"correction": cid, "ticket": args.ticket, "state": "open"}
    if a == "correction-resolve":
        state = relay.resolve_correction(
            db, args.correction_id, args.ticket,
            {"desks": args.desk, "modes": args.mode}, args.note)
        return {"correction": args.correction_id, "state": state}
    if a == "correction-reconcile":
        return {"ticket": args.ticket,
                "settled": relay.reconcile_corrections(db, args.ticket)}

    # signing surface ---------------------------------------------------
    if a == "countersign":
        return issue_signature(db, args.clerk, args.ticket, "countersign",
                               offline=args.offline)
    if a == "advise":
        return issue_signature(db, args.clerk, args.ticket, "advice",
                               offline=args.offline)
    if a == "submit-advice":
        return submit_advice(db, args.advice_id)

    # audit surface -----------------------------------------------------
    if a == "who":
        return audit.who_holds(db, args.ticket)
    if a == "outstanding":
        return audit.outstanding_updates(db, args.ticket)
    if a == "corrections":
        return audit.open_corrections(db, args.ticket)
    if a == "todos":
        return audit.open_todos(db, args.desk)
    if a == "trace":
        return audit.trace(db, args.ticket)

    raise SystemExit(f"unknown action: {a}")


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        db = open_db(args.db)
        with db:
            result = dispatch(db, args)
        _emit(result)
    except (RelayError, KeyError) as exc:
        _emit({"error": str(exc)})
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
