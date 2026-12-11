VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    sequence INTEGER NOT NULL CHECK(sequence > 0),
    body TEXT NOT NULL,
    withdrawn INTEGER NOT NULL CHECK(withdrawn IN (0,1))
);
CREATE TABLE IF NOT EXISTS changes (
    change_no INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    body TEXT NOT NULL,
    withdrawn INTEGER NOT NULL,
    UNIQUE (document_id, sequence)
);
CREATE TABLE IF NOT EXISTS policies (
    revision INTEGER PRIMARY KEY AUTOINCREMENT,
    body TEXT NOT NULL,
    author TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS releases (
    generation INTEGER PRIMARY KEY AUTOINCREMENT,
    revision INTEGER NOT NULL REFERENCES policies(revision),
    parent INTEGER REFERENCES releases(generation),
    high_water INTEGER NOT NULL,
    checksum TEXT NOT NULL,
    reason TEXT NOT NULL,
    actor TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS release_documents (
    generation INTEGER NOT NULL REFERENCES releases(generation),
    document_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY (generation, document_id)
);
CREATE TABLE IF NOT EXISTS postings (
    generation INTEGER NOT NULL REFERENCES releases(generation),
    term TEXT NOT NULL,
    document_id TEXT NOT NULL,
    frequency INTEGER NOT NULL,
    PRIMARY KEY (generation, term, document_id)
);
CREATE TABLE IF NOT EXISTS live (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    generation INTEGER NOT NULL REFERENCES releases(generation)
);
CREATE TABLE IF NOT EXISTS journal (
    event INTEGER PRIMARY KEY AUTOINCREMENT,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    generation INTEGER,
    details TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS requests (
    actor TEXT NOT NULL,
    key TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    response TEXT NOT NULL,
    PRIMARY KEY (actor, key)
);
CREATE TABLE IF NOT EXISTS impressions (
    id TEXT PRIMARY KEY,
    actor TEXT NOT NULL,
    generation INTEGER NOT NULL,
    ids TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS responses (
    impression TEXT NOT NULL REFERENCES impressions(id) ON DELETE CASCADE,
    item TEXT NOT NULL,
    event TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (impression, item, event)
);
CREATE INDEX IF NOT EXISTS changes_by_document ON changes(document_id, change_no DESC);
CREATE INDEX IF NOT EXISTS impression_actor ON impressions(actor, generation);
CREATE INDEX IF NOT EXISTS journal_generation ON journal(generation, event DESC);
CREATE TABLE IF NOT EXISTS work_orders (
    order_id TEXT PRIMARY KEY,
    opened_change INTEGER NOT NULL CHECK(opened_change >= 0),
    roster_generation INTEGER NOT NULL CHECK(roster_generation >= 0),
    opened_by TEXT NOT NULL,
    opened_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS work_items (
    order_id TEXT NOT NULL REFERENCES work_orders(order_id),
    document_id TEXT NOT NULL,
    item_type TEXT NOT NULL CHECK(item_type IN ('reminder','verification','withdrawal')),
    change_no INTEGER NOT NULL,
    sequence INTEGER NOT NULL,
    PRIMARY KEY (order_id, document_id)
);
CREATE TABLE IF NOT EXISTS work_claims (
    order_id TEXT NOT NULL REFERENCES work_orders(order_id),
    document_id TEXT NOT NULL,
    worker TEXT NOT NULL,
    page_token TEXT NOT NULL,
    claimed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (order_id, document_id),
    FOREIGN KEY (order_id, document_id) REFERENCES work_items(order_id, document_id)
);
CREATE INDEX IF NOT EXISTS work_claim_pages ON work_claims(order_id, page_token);
CREATE TABLE IF NOT EXISTS work_results (
    order_id TEXT NOT NULL REFERENCES work_orders(order_id),
    document_id TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK(outcome IN ('confirmed','registered','withdrawn','cleared')),
    actor TEXT NOT NULL,
    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (order_id, document_id),
    FOREIGN KEY (order_id, document_id) REFERENCES work_items(order_id, document_id)
);
"""
