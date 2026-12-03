"""End-to-end walk through the relay spec against a throwaway database."""
import io
import json
import os
import sys
import tempfile
from contextlib import redirect_stdout

from desk.cli import main


def run(db, *argv):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = main(["--db", db, *[str(x) for x in argv]])
    out = buf.getvalue().strip()
    try:
        return rc, json.loads(out) if out else None
    except json.JSONDecodeError:
        return rc, out


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def scenario(db):
    # --- setup: two institutions, reviewers, slots ---------------------------
    run(db, "desk-add", "A", "inst-A", "--duty", "jia")
    run(db, "desk-add", "B", "inst-B", "--duty", "yi")
    run(db, "desk-add", "C", "inst-C2")          # third institution, for text
    run(db, "clerk-add", "jia", "A", "--product", "summaries")
    run(db, "clerk-add", "yi", "B", "--product", "summaries")
    run(db, "clerk-add", "bing", "C", "--product", "summaries")
    run(db, "slot-add", "B", "summaries", "--count", "2")
    run(db, "slot-add", "C", "summaries", "--count", "2")

    # --- ticket 1: jia seats rights, hands countersign to yi ----------------
    run(db, "submit", "t1", "applicant-1", "summaries", "--desk", "A",
        "--holder", "jia")
    _, r = run(db, "transfer", "t1", "countersign", "jia", "yi")
    check(r["handed"] == ["countersign"], "jia hands only countersign")
    holds = {h["holder"] for h in r["holds"]["read"]}
    check(holds == {"jia"}, "jia keeps read after countersign hand-off")
    check({h["holder"] for h in r["holds"]["countersign"]} == {"yi"},
          "yi now holds countersign")

    # yi (holding only countersign) extends a read-only page to bing;
    # the page carries no countersign authority and yi keeps its seat.
    _, r = run(db, "lend-read", "t1", "yi", "bing")
    check(r["handed"] == ["read"], "yi relays only reading to bing")
    check({h["holder"] for h in r["holds"]["countersign"]} == {"yi"},
          "yi keeps its countersign seat after lending read")
    _, who = run(db, "who", "t1")
    read_holders = {h["holder"] for h in who["now_holds"] if h["right"] == "read"}
    check("bing" in read_holders, "bing received read page")

    # bing is qualified but holds only read -> cannot countersign
    rc, r = run(db, "countersign", "t1", "bing")
    check(rc == 2, "bing cannot countersign with read page")

    # --- ticket 2 repeat: switch second hand-off from read to countersign ---
    run(db, "submit", "t2", "applicant-2", "summaries", "--desk", "A",
        "--holder", "jia")
    run(db, "transfer", "t2", "countersign", "jia", "yi")
    # second institutional hop: yi -> bing countersign (yi must hold it)
    _, r = run(db, "transfer", "t2", "countersign", "yi", "bing")
    check(r["handed"] == ["countersign"], "second hop moves countersign to bing")
    _, sig = run(db, "countersign", "t2", "bing")
    check(sig["status"] == "countersigned", "new holder signs the next advice")
    reg = sig["registration_no"]

    # --- paused desk: todo + cannot draw a number from advice sheet ---------
    _, adv = run(db, "advise", "t2", "jia")   # jia still holds read
    check(adv["status"] == "advised", "read holder can issue advice sheet")
    run(db, "desk-pause", "A", "off")
    rc, sub = run(db, "submit-advice", adv["advice_id"])
    check(sub["status"] == "blocked" and sub["todo"], "paused desk parks a todo")
    check("registration_no" not in sub, "paused desk cannot draw submitted number")

    # --- exclusive countersign cannot be used from two desks at once --------
    # ticket 2's countersign already exercised; a second sign by same holder fails
    rc, r = run(db, "countersign", "t2", "bing")
    check(rc == 2, "exclusive countersign seat is spent after one signature")

    # --- claim: solo_offline needs original-holder confirmation -------------
    run(db, "submit", "t3", "applicant-3", "summaries", "--desk", "A",
        "--holder", "jia")
    run(db, "transfer", "t3", "countersign", "jia", "yi")
    run(db, "clerk-add", "cover", "A", "--product", "summaries", "--acting")
    _, r = run(db, "claim", "t3", "countersign", "cover", "yi", "--mode", "solo_offline")
    check(r["state"] == "pending", "solo claim waits for original holder")
    # yi disconnected but can still confirm when back? confirm requires holder
    run(db, "desk-online", "B", "off")
    _, who = run(db, "who", "t3")
    check({h["holder"] for h in who["now_holds"] if h["right"] == "countersign"} == {"yi"},
          "seat stays with yi until release confirmed")

    # --- joint_online: both reachable -> instant reassignment ----------------
    run(db, "desk-online", "B", "on")
    run(db, "submit", "t4", "applicant-4", "summaries", "--desk", "A",
        "--holder", "jia")
    run(db, "transfer", "t4", "countersign", "jia", "yi")
    _, r = run(db, "claim", "t4", "countersign", "cover", "yi", "--mode", "joint_online")
    check(r["state"] == "confirmed", "joint_online reassigns at once")
    check({h["holder"] for h in r["holds"]["countersign"]} == {"cover"},
          "cover now holds countersign in joint mode")

    # --- disconnection during joint correction -> pending_verification ------
    _, cor = run(db, "correction", "t4", "cover", "--note", "before disconnect")
    run(db, "desk-online", "A", "off")
    _, r = run(db, "correction-resolve", str(cor["correction"]), "t4",
               "--desk", "A", "--mode", "joint_online")
    check(r["state"] == "pending_verification",
          "joint correction parks while a side is unreachable")
    run(db, "desk-online", "A", "on")
    # no countersign issued after the correction -> rejected on reconcile
    _, r = run(db, "correction-reconcile", "t4")
    check(r["settled"][0]["state"] == "rejected",
          "absence of signature refutes the correction")

    # --- superior recall of an unrealized seat ------------------------------
    run(db, "submit", "t5", "applicant-5", "summaries", "--desk", "A",
        "--holder", "jia")
    run(db, "transfer", "t5", "countersign", "jia", "yi")
    _, r = run(db, "recall", "t5", "countersign", "A")
    check(r["recalled_from"] == "yi", "superior recalls unrealized seat from yi")
    check(r["holds"]["countersign"] == [], "seat returned to desK")
    rc, _ = run(db, "countersign", "t5", "yi")
    check(rc == 2, "recalled holder can no longer sign")

    # --- outstanding update request still listed ----------------------------
    run(db, "request-update", "t1", "jia", "--note", "refresh summary")
    _, out = run(db, "outstanding", "t1")
    check(len(out) == 1 and out[0]["status"] == "pending",
          "old update ask still answering")

    # --- audit: who ever had read page, who used countersign ---------------
    _, who = run(db, "who", "t2")
    read_hist = {h["holder"] for h in who["read_page_history"]}
    check("jia" in read_hist, "audit shows jia once held read page")
    used = {u["holder"] for u in who["countersign_usage"]}
    check("bing" in used, "audit shows bing actually used countersign")

    print("ALL SCENARIOS PASSED")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as d:
        db = os.path.join(d, "scenario.db")
        scenario(db)
