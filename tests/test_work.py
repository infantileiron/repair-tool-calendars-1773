from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import perf_counter

from app.domain.contracts import POLICY
from app.errors import Conflict, Forbidden, Missing
from tests.support import CatalogCase, PUBLISHER, VIEWER


class WorkOrderTests(CatalogCase):
    def setUp(self):
        super().setUp()
        self.seed()
        self.actor = PUBLISHER

    def ingest_station(self, key, sequence=1, withdrawn=False, **fields):
        event = {"id": key, "sequence": sequence, "withdrawn": withdrawn,
                 "record": {"id": key, "title": "站点 " + key, **fields}}
        self.edit("ingest", {"events": [event]}, f"ingest-{key}-{sequence}-{withdrawn}")

    def publish_roster(self, generation, key):
        revision = self.edit("stage", {"policy": {**POLICY, "round": key}}, f"policy-{key}")["revision"]
        return self.edit("publish", {"expected_generation": generation, "revision": revision}, f"publish-{key}")

    def open(self, order_id="shift-1"):
        return self.catalog.open_work(self.actor, {"order_id": order_id})

    def claim(self, order_id, worker, token):
        from app.access import Actor
        return self.catalog.claim_work(Actor(worker, "editor"),
                                       {"order_id": order_id, "page_token": token})

    def _worker(self, name):
        from app.access import Actor
        return Actor(name, "editor")

    def test_twenty_four_reminders_and_four_withdrawals_without_sharing_call_slots(self):
        for index in range(24):
            self.ingest_station(f"NEW-{index:02d}")
        for index in range(4):
            key = f"OUT-{index}"
            self.ingest_station(key)
            self.ingest_station(key, sequence=2, withdrawn=True)
        summary = self.open()
        self.assertEqual(summary["items"]["reminder"], {"total": 24, "open": 24, "closed": 0})
        self.assertEqual(summary["items"]["withdrawal"], {"total": 4, "open": 0, "closed": 4})
        self.assertNotIn("verification", summary["items"])
        handoff = self.catalog.handoff_work(self.actor, "shift-1")
        self.assertEqual(len(handoff["pending"]), 24)
        self.assertTrue(all(item["type"] != "withdrawal" for item in handoff["items"] if item["status"] in ("open", "pending")))
        withdrawals = [item for item in handoff["items"] if item["type"] == "withdrawal"]
        self.assertEqual({item["status"] for item in withdrawals}, {"withdrawn"})

    def test_roster_reissue_with_same_scope_keeps_every_reminder_open(self):
        for index in range(3):
            self.ingest_station(f"NEW-{index}")
        self.open()
        before = self.catalog.handoff_work(self.actor, "shift-1")
        old_generation = before["roster_generation"]
        # A same-scope reissue (e.g. a rollback reissue) rebuilds the roster without the draft stations.
        republished = self.edit(
            "rollback",
            {"expected_generation": old_generation, "target_generation": old_generation}, "reissue-same-scope")
        self.assertEqual(republished["generation"], old_generation + 1)
        after = self.catalog.handoff_work(self.actor, "shift-1")
        self.assertEqual(after["roster_generation"], republished["generation"])
        self.assertEqual(after["pending"], before["pending"])
        self.assertTrue(all(item["status"] == "open" for item in after["items"]))

    def test_reminders_close_once_stations_are_formally_registered(self):
        for index in range(3):
            self.ingest_station(f"NEW-{index}")
        self.open()
        current = self.catalog.status()["generation"]
        new_release = self.publish_roster(current, "register-all")
        handoff = self.catalog.handoff_work(self.actor, "shift-1")
        self.assertEqual(handoff["roster_generation"], new_release["generation"])
        self.assertEqual(handoff["pending"], [])
        self.assertEqual({item["status"] for item in handoff["items"]}, {"registered"})

    def test_six_phone_change_letters_follow_the_roster_version_on_the_checklist(self):
        from app.domain.contracts import RECORDS
        partners = [row["id"] for row in RECORDS if row.get("kind") == "partner"]
        for index in range(6 - len(partners)):
            self.ingest_station(f"EXTRA-P{index}", phone=f"090-4440-{index}")
            self.publish_roster(self.catalog.status()["generation"], f"register-extra-{index}")
        partners = sorted(partners + [f"EXTRA-P{index}" for index in range(6 - len(partners))])
        for index, key in enumerate(partners):
            self.ingest_station(key, sequence=2, phone=f"090-5550-{index:02d}")
        summary = self.open()
        self.assertEqual(summary["items"]["verification"], {"total": 6, "open": 6, "closed": 0})
        old_handoff = self.catalog.handoff_work(self.actor, "shift-1")
        self.assertEqual(old_handoff["roster_generation"], summary["opened_roster_generation"])
        self.assertEqual([item["status"] for item in old_handoff["items"]], ["pending"] * 6)
        self.assertEqual(old_handoff["pending_callbacks"], 6)
        # The roster re-issue absorbs all six new numbers at once.
        new_release = self.publish_roster(old_handoff["roster_generation"], "phone-cutover")
        new_handoff = self.catalog.handoff_work(self.actor, "shift-1")
        self.assertEqual(new_handoff["roster_generation"], new_release["generation"])
        self.assertEqual({item["status"] for item in new_handoff["items"]}, {"effective"})
        self.assertEqual(new_handoff["pending_callbacks"], 0)
        self.assertEqual(sorted(item["phone"] for item in new_handoff["items"]),
                         sorted(f"090-5550-{index:02d}" for index in range(6)))

    def test_manual_callback_confirms_a_change_letter_before_cutover(self):
        from app.domain.contracts import RECORDS
        key = next(row["id"] for row in RECORDS if row.get("kind") == "partner")
        self.ingest_station(key, sequence=2, phone="090-1")
        self.open()
        result = self.catalog.confirm_work(self.actor, {"order_id": "shift-1", "document_id": key})
        self.assertTrue(result["recorded"])
        # Confirming again is idempotent and does not duplicate the outcome.
        again = self.catalog.confirm_work(self.actor, {"order_id": "shift-1", "document_id": key})
        self.assertFalse(again["recorded"])
        self.assertEqual(again["status"], "confirmed")
        handoff = self.catalog.handoff_work(self.actor, "shift-1")
        self.assertEqual(handoff["items"][0]["status"], "confirmed")
        self.assertEqual(handoff["pending_callbacks"], 0)

    def test_confirm_rejects_reminder_and_unknown_items(self):
        self.ingest_station("NEW-9")
        self.ingest_station("GONE")
        self.ingest_station("GONE", sequence=2, withdrawn=True)
        self.open()
        with self.assertRaisesRegex(Exception, "change letter"):
            self.catalog.confirm_work(self.actor, {"order_id": "shift-1", "document_id": "NEW-9"})
        with self.assertRaises(Missing):
            self.catalog.confirm_work(self.actor, {"order_id": "shift-1", "document_id": "NOBODY"})

    def test_eight_workers_claim_six_per_page_without_duplicate_phones(self):
        for index in range(24):
            self.ingest_station(f"NEW-{index:02d}")
        self.open()
        gate = Barrier(8)

        def worker(number):
            gate.wait(timeout=5)
            local, token = [], 0
            while True:
                page = self.catalog.claim_work(
                    self._worker(f"liaison-{number}"),
                    {"order_id": "shift-1", "page_token": f"w{number}-p{token}"})
                self.assertLessEqual(len(page["items"]), 6)
                local.extend(item["id"] for item in page["items"])
                if not page["has_more"]:
                    return local
                token += 1

        with ThreadPoolExecutor(max_workers=8) as pool:
            batches = list(pool.map(worker, range(8)))
        claimed = [item for batch in batches for item in batch]
        # Every phone is dispatched exactly once across all eight concurrent liaisons.
        self.assertEqual(sorted(claimed), sorted(f"NEW-{index:02d}" for index in range(24)))

    def test_uncontested_page_wait_stays_under_120_milliseconds(self):
        for index in range(24):
            self.ingest_station(f"NEW-{index:02d}")
        self.open()
        worker = self._worker("timed-liaison")
        for token in range(4):
            started = perf_counter()
            page = self.catalog.claim_work(
                worker, {"order_id": "shift-1", "page_token": f"timed-{token}"})
            self.assertLess(perf_counter() - started, 0.120)
            self.assertEqual(len(page["items"]), 6)

    def test_page_replay_after_interruption_returns_the_same_assignment(self):
        for index in range(8):
            self.ingest_station(f"NEW-{index}")
        self.open()
        first = self.claim("shift-1", "liaison-1", "token-a")
        self.assertEqual(len(first["items"]), 6)
        replay = self.claim("shift-1", "liaison-1", "token-a")
        self.assertTrue(replay["replayed"])
        self.assertEqual([item["id"] for item in replay["items"]],
                         [item["id"] for item in first["items"]])
        second = self.claim("shift-1", "liaison-1", "token-b")
        self.assertEqual([item["id"] for item in second["items"]],
                         [f"NEW-{index}" for index in range(6, 8)])
        self.assertFalse(second["has_more"])

    def test_page_token_cannot_be_stolen_by_another_worker(self):
        for index in range(8):
            self.ingest_station(f"NEW-{index}")
        self.open()
        self.claim("shift-1", "liaison-1", "shared-token")
        with self.assertRaises(Conflict):
            self.claim("shift-1", "liaison-2", "shared-token")

    def test_applications_arriving_after_open_are_left_for_the_next_shift(self):
        self.ingest_station("EARLY-1")
        self.open()
        # The frozen batch cannot see an application that arrives after the order was opened.
        self.ingest_station("LATE-1")
        handoff = self.catalog.handoff_work(self.actor, "shift-1")
        self.assertEqual([item["id"] for item in handoff["items"]], ["EARLY-1"])
        # The next order opens at a new high-water mark and adds the late application.
        next_shift = self.open("shift-2")
        self.assertEqual(next_shift["items"]["reminder"]["total"], 2)
        self.assertEqual(self.catalog.handoff_work(self.actor, "shift-2")["pending"],
                         ["EARLY-1", "LATE-1"])

    def test_late_withdrawal_records_tombstone_and_releases_its_reminder(self):
        self.ingest_station("LATER-GONE")
        self.open()
        self.ingest_station("LATER-GONE", sequence=2, withdrawn=True)
        handoff = self.catalog.handoff_work(self.actor, "shift-1")
        self.assertEqual(handoff["items"][0]["status"], "withdrawn")
        self.assertEqual(handoff["pending"], [])
        with self.assertRaises(Conflict):
            self.open("shift-1")

    def test_unknown_order_and_viewer_access(self):
        with self.assertRaises(Missing):
            self.catalog.handoff_work(self.actor, "missing")
        viewer = VIEWER
        self.ingest_station("NEW-V")
        opened = self.catalog.open_work(viewer, {"order_id": "viewer-order"})
        self.assertEqual(opened["items"]["reminder"]["total"], 1)
        page = self.catalog.claim_work(viewer, {"order_id": "viewer-order", "page_token": "v1"})
        self.assertEqual(page["items"][0]["id"], "NEW-V")
        # Viewer liaisons run the work list but remain blocked from the publisher audit trail.
        with self.assertRaises(Forbidden):
            self.catalog.events(viewer)
