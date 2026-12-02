"""An intake ledger for local data product access requests."""
import argparse
import json
import sqlite3


def open_desk(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS request (
            ticket TEXT PRIMARY KEY, applicant TEXT NOT NULL, product TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS response (
            seq INTEGER PRIMARY KEY, ticket TEXT REFERENCES request(ticket),
            clerk TEXT NOT NULL, decision TEXT CHECK(decision IN('accepted','denied','more-info'))
        );
    """)
    return db


def ticket_view(db, ticket):
    request = db.execute("SELECT * FROM request WHERE ticket=?", (ticket,)).fetchone()
    if not request:
        raise SystemExit("unknown request")
    changes = [dict(row) for row in db.execute(
        "SELECT clerk, decision FROM response WHERE ticket=? ORDER BY seq", (ticket,)
    )]
    return {**dict(request), "responses": changes,
            "status": changes[-1]["decision"] if changes else "open"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="intake.db")
    actions = parser.add_subparsers(dest="action", required=True)
    submit = actions.add_parser("submit")
    submit.add_argument("ticket")
    submit.add_argument("applicant")
    submit.add_argument("product")
    respond = actions.add_parser("respond")
    respond.add_argument("ticket")
    respond.add_argument("clerk")
    respond.add_argument("decision", choices=["accepted", "denied", "more-info"])
    actions.add_parser("show").add_argument("ticket")
    args = parser.parse_args()
    with open_desk(args.db) as db:
        if args.action == "submit":
            db.execute("INSERT INTO request VALUES (?,?,?)", (args.ticket, args.applicant, args.product))
        if args.action == "respond":
            db.execute("INSERT INTO response(ticket,clerk,decision) VALUES (?,?,?)",
                       (args.ticket, args.clerk, args.decision))
        print(json.dumps(ticket_view(db, args.ticket)))


if __name__ == "__main__":
    main()
