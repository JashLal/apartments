"""Tests for the embedded Craigslist scraper service (craigslist.py)."""

import unittest

import craigslist
from craigslist import CraigslistService
from tests.test_app import InMemoryStore, listing

DETAIL_HTML = """
<html><body>
<h2 class="postingtitletext">
  <span id="titletextonly">Sunny studio near Duboce Park</span>
  <span class="price">$3200</span>
  <small>(duboce triangle)</small>
</h2>
<div class="mapaddress">50 Duboce Ave</div>
<p class="attrgroup"><span>1BR / 1Ba</span><span>apartment</span>
  <span>w/d in unit</span><span>available now</span>
  <span>dogs are ok - cats are ok</span></p>
<div id="postingbody">Bright and quiet. Cats welcome.</div>
<p class="postinginfo">post id: {pid}</p>
<p class="postinginfo reveal">posted: <time datetime="2026-12-01T10:00:00-0800"></time></p>
</body></html>
"""


def search_item(pid="7770001111", title="Sunny studio near Duboce Park"):
    return {
        "pid": pid,
        "title": title,
        "price": 3200,
        "bedrooms": 1,
        "area": 600,
        "url": "https://sfbay.craigslist.org/sfc/apa/d/{}.html".format(pid),
        "latitude": 37764200,
        "longitude": -122453200,
        "neighborhood": "duboce triangle",
        "postedDate": 1790000000,
    }


def detail_html(pid):
    return DETAIL_HTML.replace("{pid}", pid)


class CraigslistServiceTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryStore([])
        self.search_items = [search_item()]
        self.detail_fetches = []
        self.service = CraigslistService(
            self.store,
            fetch_search=lambda: list(self.search_items),
            fetch_detail=self.recorded_fetch_detail,
        )

    def recorded_fetch_detail(self, url):
        self.detail_fetches.append(url)
        pid = url.rsplit("/", 1)[-1].split(".")[0]
        return detail_html(pid)

    def test_first_sync_inserts_listing_with_detail_fields(self):
        result = self.service.sync()
        self.assertTrue(result["ok"])
        self.assertEqual(result["inserted"], 1)
        self.assertEqual(result["newThisRun"], 1)

        row = self.store.rows["7770001111"]
        self.assertEqual(row["Title"], "Sunny studio near Duboce Park")
        self.assertEqual(row["Address"], "50 Duboce Ave")
        self.assertEqual(row["Neighborhood"], "Duboce Triangle")
        self.assertEqual(row["Tier"], "Tier 1")
        self.assertEqual(row["Laundry (in-unit / on-site / none)"], "in-unit")
        self.assertEqual(row["Bedrooms"], "1")
        self.assertEqual(row["Sq ft"], "600")
        self.assertEqual(row["Base rent"], "$3200")
        self.assertEqual(row["Date posted"], "2026-12-01T18:00:00+00:00")
        self.assertEqual(row["New this run (Y/N)"], "Y")
        self.assertEqual(row["Possible repost"], "N")
        self.assertEqual(row["Status"], "pending")
        self.assertEqual(row["Source"], "craigslist")
        # The detail marker (the cl_cache replacement) is set once.
        self.assertTrue(row["_detail_parsed"])

    def test_second_sync_never_refetches_parsed_details(self):
        self.service.sync()
        result = self.service.sync()
        self.assertEqual(result["inserted"], 0)
        self.assertEqual(result["newThisRun"], 0)
        self.assertEqual(len(self.detail_fetches), 1)

        row = self.store.rows["7770001111"]
        self.assertEqual(row["New this run (Y/N)"], "N")
        self.assertEqual(row["Missing info"], "Unit number, Deposit, Lease terms, Extra fees")

    def test_merge_fills_blanks_but_never_overwrites(self):
        self.store.rows["7770001111"] = listing(
            "7770001111",
            Title="Existing title",
            Address="",
            Notes="Met the landlord",
            **{"Base rent": "$3100"},
        )
        self.service.sync()
        row = self.store.rows["7770001111"]
        # Blank cells were filled from the fresh scrape...
        self.assertEqual(row["Address"], "50 Duboce Ave")
        # ...existing values and Notes are never overwritten.
        self.assertEqual(row["Title"], "Existing title")
        self.assertEqual(row["Notes"], "Met the landlord")
        self.assertEqual(row["Base rent"], "$3100")

    def test_same_address_unit_rent_flags_possible_repost(self):
        self.search_items = [search_item("7770001111"), search_item("7770002222")]
        self.service.sync()
        for pid in ("7770001111", "7770002222"):
            self.assertIn("same address/unit/rent", self.store.rows[pid]["Possible repost"])

    def test_removed_listing_marked_unavailable(self):
        self.store.rows["7770009999"] = listing(
            "7770009999", Title="Gone from Craigslist", Status="pending"
        )
        result = self.service.sync()
        # Absent from this run's search results -> unavailable...
        self.assertEqual(self.store.rows["7770009999"]["Status"], "unavailable")
        self.assertEqual(result["markedUnavailable"], 1)
        # ...while the listing still in the results keeps its status.
        self.assertEqual(self.store.rows["7770001111"]["Status"], "pending")
        self.assertEqual(self.service.status_payload()["lastMarkedUnavailable"], 1)

    def test_removed_listing_keeps_uninterested_decision(self):
        self.store.rows["7770009999"] = listing(
            "7770009999", Status="uninterested"
        )
        result = self.service.sync()
        self.assertEqual(self.store.rows["7770009999"]["Status"], "uninterested")
        self.assertEqual(result["markedUnavailable"], 0)

    def test_removed_listing_already_unavailable_is_noop(self):
        self.store.rows["7770009999"] = listing(
            "7770009999", Status="unavailable"
        )
        result = self.service.sync()
        self.assertEqual(self.store.rows["7770009999"]["Status"], "unavailable")
        self.assertEqual(result["markedUnavailable"], 0)

    def test_zillow_listing_not_marked_unavailable(self):
        self.store.rows["Z-1"] = listing(
            "Z-1", Source="zillow", Status="pending"
        )
        result = self.service.sync()
        self.assertEqual(self.store.rows["Z-1"]["Status"], "pending")
        self.assertEqual(result["markedUnavailable"], 0)

    def test_criteria_skipped_listing_not_marked_unavailable(self):
        # The listing is still live on Craigslist (it appears in the search
        # results) but now fails the price re-check — skipping it must not
        # mark it unavailable.
        self.store.rows["7770001111"] = listing(
            "7770001111", Status="pending", _detail_parsed="2026-01-01T00:00:00+00:00"
        )
        pricey = search_item()
        pricey["price"] = 5000
        self.search_items = [pricey]
        result = self.service.sync()
        self.assertEqual(result["markedUnavailable"], 0)
        self.assertEqual(self.store.rows["7770001111"]["Status"], "pending")

    def test_status_payload_reports_last_run(self):
        payload = self.service.status_payload()
        self.assertIsNone(payload["lastRunAt"])
        self.service.sync()
        payload = self.service.status_payload()
        self.assertTrue(payload["ok"])
        self.assertIsNotNone(payload["lastRunAt"])
        self.assertEqual(payload["lastInserted"], 1)
        self.assertIsNone(payload["lastError"])

    def test_overlapping_syncs_are_rejected(self):
        self.service._lock.acquire()
        try:
            with self.assertRaises(craigslist.SyncInProgressError):
                self.service.sync()
        finally:
            self.service._lock.release()
        # And the failed attempt did not record an error state.
        self.assertIsNone(self.service.status_payload()["lastError"])


if __name__ == "__main__":
    unittest.main()
