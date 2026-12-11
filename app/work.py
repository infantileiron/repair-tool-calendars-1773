from app.errors import BusinessError, Conflict, Missing
from app.inventory import ID, change_number
from app.jsoncodec import load, text
from app.releases import active, materialized

PAGE_SIZE = 6
ACTIONABLE = ("reminder", "verification")
PHONE_FIELDS = ("phone", "telephone", "contact_phone", "call_number")


def require_order(db, order_id):
    row = db.execute("SELECT * FROM work_orders WHERE order_id=?", (order_id,)).fetchone()
    if row is None:
        raise Missing("Work order does not exist")
    return dict(row)


def live_index(db, generation):
    """The currently issued roster: id -> (sequence, body) at the live generation."""
    return {doc_id: (sequence, body) for doc_id, sequence, body in materialized(db, generation)}


def latest_changes(db, ceiling):
    """Current head state of every document whose latest event belongs to this shift's frozen batch."""
    rows = db.execute(
        "SELECT c.document_id AS document_id, c.change_no AS change_no, c.sequence AS sequence, "
        "c.withdrawn AS withdrawn, c.body AS body FROM changes AS c "
        "JOIN (SELECT document_id, MAX(change_no) AS last_change FROM changes GROUP BY document_id) AS latest "
        "ON latest.document_id=c.document_id AND latest.last_change=c.change_no "
        "WHERE c.change_no<=? ORDER BY c.change_no, c.document_id", (ceiling,)).fetchall()
    return [dict(row) for row in rows]


def open_order(db, order_id, actor):
    order_id = text(order_id, "order_id", 80)
    if not ID.fullmatch(order_id):
        raise BusinessError("Invalid order id")
    if db.execute("SELECT 1 FROM work_orders WHERE order_id=?", (order_id,)).fetchone() is not None:
        raise Conflict("Work order already opened", details={"order_id": order_id})
    ceiling = change_number(db)
    published = active(db)
    generation = published["generation"] if published else 0
    roster = live_index(db, generation) if generation else {}
    items = []
    for row in latest_changes(db, ceiling):
        doc_id = row["document_id"]
        if bool(row["withdrawn"]):
            # A withdrawn application leaves a tombstone entry only; it never occupies a call slot.
            item_type = "withdrawal"
        elif doc_id not in roster:
            # Unregistered stations stay on the reminder list until an issued roster carries them.
            item_type = "reminder"
        elif row["sequence"] > roster[doc_id][0]:
            # An issued station with a newer draft (e.g. a phone-change letter) needs one callback.
            item_type = "verification"
        else:
            continue
        items.append((order_id, doc_id, item_type, row["change_no"], row["sequence"]))
    db.execute("INSERT INTO work_orders(order_id,opened_change,roster_generation,opened_by) VALUES (?,?,?,?)",
               (order_id, ceiling, generation, actor))
    db.executemany("INSERT INTO work_items(order_id,document_id,item_type,change_no,sequence) VALUES (?,?,?,?,?)",
                   items)
    return order_summary(db, order_id)


def _outcomes(db, order_id):
    return {row["document_id"]: dict(row) for row in db.execute(
        "SELECT * FROM work_results WHERE order_id=?", (order_id,))}


def _head_states(db, document_ids):
    """Latest withdrawn flag per document in one query, so status reads do not issue N lookups."""
    if not document_ids:
        return {}
    placeholders = ",".join("?" for _ in document_ids)
    return {row["document_id"]: bool(row["withdrawn"]) for row in db.execute(
        f"SELECT document_id, withdrawn FROM changes WHERE change_no IN "
        f"(SELECT MAX(change_no) FROM changes WHERE document_id IN ({placeholders}) GROUP BY document_id)",
        tuple(document_ids))}


def _bodies(db, pairs):
    """(document_id, change_no) -> raw body, loaded in a single query."""
    if not pairs:
        return {}
    clauses = " OR ".join("(document_id=? AND change_no=?)" for _ in pairs)
    flat = tuple(value for pair in pairs for value in pair)
    return {(row["document_id"], row["change_no"]): row["body"]
            for row in db.execute(f"SELECT document_id, change_no, body FROM changes WHERE {clauses}", flat)}


def _status(item, roster, outcomes, heads):
    doc_id = item["document_id"]
    item_type = item["item_type"]
    if item_type == "withdrawal" or heads.get(doc_id, False):
        # A later tombstone (including one arriving after the order opened) always ends follow-up.
        return "withdrawn"
    outcome = outcomes.get(doc_id)
    if outcome is not None:
        return outcome["outcome"]
    if item_type == "reminder":
        # Reissuing a roster that still excludes the station must not close the reminder.
        return "registered" if doc_id in roster else "open"
    if item_type == "verification":
        # A roster that has absorbed the newer draft makes the change letter effective.
        return "effective" if doc_id in roster and roster[doc_id][0] >= item["sequence"] else "pending"
    return "open"


def _view(item, status, raw_body):
    body = load(raw_body) if raw_body is not None else {}
    phone = next((body[field] for field in PHONE_FIELDS if isinstance(body.get(field), str)), None)
    return {"id": item["document_id"], "type": item["item_type"], "status": status,
            "sequence": item["sequence"], "change_no": item["change_no"], "phone": phone, "record": body}


def _load_items(db, order_id):
    return [dict(row) for row in db.execute(
        "SELECT * FROM work_items WHERE order_id=? ORDER BY change_no, document_id", (order_id,))]


def _views(db, order_id, items, roster):
    outcomes = _outcomes(db, order_id)
    heads = _head_states(db, [item["document_id"] for item in items])
    bodies = _bodies(db, [(item["document_id"], item["change_no"]) for item in items])
    views = []
    for item in items:
        status = _status(item, roster, outcomes, heads)
        views.append(_view(item, status, bodies.get((item["document_id"], item["change_no"]))))
    return views


def order_summary(db, order_id):
    order = require_order(db, order_id)
    published = active(db)
    generation = published["generation"] if published else 0
    roster = live_index(db, generation) if generation else {}
    items = _load_items(db, order_id)
    outcomes = _outcomes(db, order_id)
    heads = _head_states(db, [item["document_id"] for item in items])
    counts = {}
    for item in items:
        bucket = counts.setdefault(item["item_type"], {"total": 0, "open": 0, "closed": 0})
        bucket["total"] += 1
        bucket["open" if _status(item, roster, outcomes, heads) in {"open", "pending"} else "closed"] += 1
    return {"order_id": order_id, "opened_change": order["opened_change"],
            "opened_roster_generation": order["roster_generation"],
            "roster_generation": generation, "items": counts}


def handoff(db, order_id):
    order = require_order(db, order_id)
    published = active(db)
    generation = published["generation"] if published else 0
    roster = live_index(db, generation) if generation else {}
    items = _views(db, order_id, _load_items(db, order_id), roster)
    pending = [item["id"] for item in items if item["status"] in {"open", "pending"}]
    return {"order_id": order_id, "roster_generation": generation,
            "opened_roster_generation": order["roster_generation"],
            "handoff_roster_generation": generation, "pending": pending,
            "pending_callbacks": len(pending), "items": items}


def claim_page(db, order_id, worker, token):
    order = require_order(db, order_id)
    worker = text(worker, "worker", 80)
    token = text(token, "page_token", 96)
    owner = db.execute("SELECT 1 FROM work_claims WHERE order_id=? AND page_token=? AND worker<>?",
                       (order_id, token, worker)).fetchone()
    if owner is not None:
        raise Conflict("Page token already belongs to another worker")
    saved = [dict(row) for row in db.execute(
        "SELECT wi.*, c.body AS body FROM work_claims AS wc "
        "JOIN work_items AS wi ON wi.order_id=wc.order_id AND wi.document_id=wc.document_id "
        "JOIN changes AS c ON c.document_id=wi.document_id AND c.change_no=wi.change_no "
        "WHERE wc.order_id=? AND wc.page_token=? ORDER BY wi.change_no, wi.document_id",
        (order_id, token))]
    if saved:
        # Replaying a page after an interruption returns the same phones, never a second assignment.
        return _claim_response(db, order, token, worker, saved, replayed=True)
    published = active(db)
    generation = published["generation"] if published else 0
    roster = live_index(db, generation) if generation else {}
    outcomes = _outcomes(db, order_id)
    items = _load_items(db, order_id)
    heads = _head_states(db, [item["document_id"] for item in items])
    claimed = {row["document_id"] for row in db.execute(
        "SELECT document_id FROM work_claims WHERE order_id=?", (order_id,))}
    chosen = [item for item in items
              if item["item_type"] in ACTIONABLE
              and item["document_id"] not in claimed
              and _status(item, roster, outcomes, heads) in {"open", "pending"}][:PAGE_SIZE]
    db.executemany(
        "INSERT INTO work_claims(order_id,document_id,worker,page_token) VALUES (?,?,?,?)",
        [(order_id, item["document_id"], worker, token) for item in chosen])
    bodies = _bodies(db, [(item["document_id"], item["change_no"]) for item in chosen])
    chosen = [{**item, "body": bodies.get((item["document_id"], item["change_no"]))} for item in chosen]
    return _claim_response(db, order, token, worker, chosen, replayed=False)


def _claim_response(db, order, token, worker, chosen, replayed):
    published = active(db)
    generation = published["generation"] if published else 0
    roster = live_index(db, generation) if generation else {}
    items = _views(db, order["order_id"], chosen, roster)
    remaining = db.execute(
        "SELECT COUNT(*) FROM work_items AS wi WHERE wi.order_id=? AND wi.item_type IN ('reminder','verification') "
        "AND wi.document_id NOT IN (SELECT document_id FROM work_claims WHERE order_id=?)",
        (order["order_id"], order["order_id"])).fetchone()[0]
    return {"order_id": order["order_id"], "worker": worker, "page_token": token, "replayed": replayed,
            "roster_generation": generation, "page_size": len(items), "items": items,
            "has_more": remaining > 0, "unclaimed": remaining}


def confirm(db, order_id, document_id, actor):
    require_order(db, order_id)
    document_id = text(document_id, "document_id", 80)
    item = db.execute("SELECT * FROM work_items WHERE order_id=? AND document_id=?",
                      (order_id, document_id)).fetchone()
    if item is None:
        raise Missing("Item does not belong to this work order")
    if item["item_type"] != "verification":
        raise BusinessError("Only change letters accept callback confirmation")
    recorded = db.execute(
        "INSERT INTO work_results(order_id,document_id,outcome,actor) VALUES (?,?,?,?) "
        "ON CONFLICT(order_id,document_id) DO NOTHING", (order_id, document_id, "confirmed", actor)).rowcount == 1
    return {"order_id": order_id, "document_id": document_id, "status": "confirmed", "recorded": recorded}
