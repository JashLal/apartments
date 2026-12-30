"""Tests for address normalization and the cached geocoder (geocode.py)."""

import unittest
from datetime import datetime, timedelta, timezone

import geocode
from geocode import Geocoder, normalize_address


class NormalizeAddressTests(unittest.TestCase):
    def test_strips_unit_designators(self):
        self.assertEqual(normalize_address("950 Franklin St APT 59"), "950 Franklin St")
        self.assertEqual(normalize_address("1222 Harrison St #2528"), "1222 Harrison St")
        self.assertEqual(normalize_address("639 Geary St Unit 305"), "639 Geary St")
        self.assertEqual(normalize_address("100 Valencia St, Ste B"), "100 Valencia St")
        self.assertEqual(
            normalize_address("240 Lombard St Floor 2-ID913"), "240 Lombard St"
        )
        self.assertEqual(
            normalize_address("1028 Market St Penthouse 9"), "1028 Market St"
        )
        self.assertEqual(normalize_address("555 Ellis St Bldg C"), "555 Ellis St")

    def test_fixes_zillow_street_spellings(self):
        self.assertEqual(
            normalize_address("2231 Ofarrell St APT 2"), "2231 O'Farrell St"
        )

    def test_keeps_plain_street_and_collapses_whitespace(self):
        self.assertEqual(normalize_address("  458   Day St "), "458 Day St")

    def test_empty_and_junk_input(self):
        self.assertEqual(normalize_address(""), "")
        self.assertEqual(normalize_address(None), "")


class FakeCacheStore:
    def __init__(self, entries=None):
        self.entries = dict(entries or {})
        self.puts = []

    def get_geocode(self, normalized_address):
        return self.entries.get(normalized_address)

    def put_geocode(self, normalized_address, lat, lon, status):
        self.puts.append((normalized_address, lat, lon, status))
        self.entries[normalized_address] = {
            "lat": lat, "lon": lon, "status": status,
            "fetched_at": datetime.now(timezone.utc),
        }


def ok_entry(lat, lon):
    return {"lat": lat, "lon": lon, "status": geocode.STATUS_OK,
            "fetched_at": datetime.now(timezone.utc)}


def failed_entry(age_days):
    return {"lat": None, "lon": None, "status": geocode.STATUS_FAILED,
            "fetched_at": datetime.now(timezone.utc) - timedelta(days=age_days)}


class GeocoderTests(unittest.TestCase):
    def _transport(self, results=None, error=False, params_log=None):
        def fetch_json(params):
            if params_log is not None:
                params_log.append(params)
            if error:
                raise RuntimeError("network down")
            return results
        return fetch_json

    def test_lookup_result_is_returned_and_cached(self):
        store = FakeCacheStore()
        calls = []
        coder = Geocoder(store, self._transport(
            [{"lat": "37.7785", "lon": "-122.4250"}], params_log=calls,
        ))
        self.assertEqual(coder.geocode("950 Franklin St APT 59"), (37.7785, -122.4250))
        self.assertEqual(coder.geocode("950 Franklin St APT 59"), (37.7785, -122.4250))
        # Second call hit the cache: one network lookup, one cache write.
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(store.puts), 1)
        self.assertEqual(store.puts[0][0], "950 Franklin St")
        self.assertEqual(store.puts[0][3], geocode.STATUS_OK)

    def test_unresolvable_address_is_cached_as_fresh_failure(self):
        store = FakeCacheStore()
        coder = Geocoder(store, self._transport([]))
        self.assertIsNone(coder.geocode("1 Nowhere St"))
        self.assertIsNone(coder.geocode("1 Nowhere St"))
        self.assertEqual(len(store.puts), 1)
        self.assertEqual(store.puts[0][3], geocode.STATUS_FAILED)
        # Fresh failure: never re-fetched within the retry window.
        self.assertEqual(store.entries["1 Nowhere St"]["status"], geocode.STATUS_FAILED)

    def test_transport_error_is_a_cached_failure(self):
        store = FakeCacheStore()
        coder = Geocoder(store, self._transport(error=True))
        self.assertIsNone(coder.geocode("1 Broken St"))
        self.assertEqual(store.puts[0][3], geocode.STATUS_FAILED)

    def test_expired_failure_is_retried(self):
        store = FakeCacheStore({"1 Nowhere St": failed_entry(geocode.FAILED_RETRY_DAYS + 1)})
        coder = Geocoder(store, self._transport([{"lat": "37.7", "lon": "-122.4"}]))
        self.assertEqual(coder.geocode("1 Nowhere St"), (37.7, -122.4))

    def test_fresh_failure_is_not_retried(self):
        store = FakeCacheStore({"1 Nowhere St": failed_entry(1)})
        coder = Geocoder(store, self._transport([{"lat": "37.7", "lon": "-122.4"}]))
        self.assertIsNone(coder.geocode("1 Nowhere St"))  # cache wins, no lookup

    def test_cached_success_skips_the_network(self):
        store = FakeCacheStore({"458 Day St": ok_entry(37.74, -122.43)})
        coder = Geocoder(store, self._transport(error=True))  # would raise if called
        self.assertEqual(coder.geocode("458 Day St"), (37.74, -122.43))

    def test_unusable_address_never_reaches_the_network(self):
        coder = Geocoder(None, self._transport(error=True))
        self.assertIsNone(coder.geocode(""))
        self.assertIsNone(coder.geocode(None))

    def test_store_without_cache_methods_still_works(self):
        class Bare:
            pass
        coder = Geocoder(Bare(), self._transport([{"lat": "1.5", "lon": "-2.5"}]))
        self.assertEqual(coder.geocode("458 Day St"), (1.5, -2.5))

    def test_malformed_results_are_failures(self):
        for results in ([{"lat": "x"}], [{"no": "coords"}], ["nope"], {}):
            store = FakeCacheStore()
            coder = Geocoder(store, self._transport(results))
            self.assertIsNone(coder.geocode("458 Day St"), results)
            self.assertEqual(store.puts[0][3], geocode.STATUS_FAILED)

    def test_transient_error_is_retried_once(self):
        calls = []

        def fetch_json(params):
            calls.append(params["q"])
            if len(calls) == 1:
                raise RuntimeError("throttled")
            return [{"lat": "37.7", "lon": "-122.4"}]

        coder = Geocoder(FakeCacheStore(), fetch_json)
        self.assertEqual(coder.geocode("458 Day St"), (37.7, -122.4))
        self.assertEqual(len(calls), 2)

    def test_error_on_both_attempts_is_a_failure(self):
        calls = []

        def fetch_json(params):
            calls.append(params)
            raise RuntimeError("network down")

        store = FakeCacheStore()
        coder = Geocoder(store, fetch_json)
        self.assertIsNone(coder.geocode("458 Day St"))
        self.assertEqual(len(calls), 2)  # one retry, then give up
        self.assertEqual(store.puts[0][3], geocode.STATUS_FAILED)

    def test_trailing_leftover_token_falls_back_to_trimmed_query(self):
        queries = []

        def fetch_json(params):
            queries.append(params["q"])
            if params["q"].startswith("1 Henry Adams St N,"):
                return []  # full query (with leftover "N") matches nothing
            return [{"lat": "37.76", "lon": "-122.40"}]

        coder = Geocoder(FakeCacheStore(), fetch_json)
        self.assertEqual(coder.geocode("1 Henry Adams St N #515"), (37.76, -122.40))
        self.assertEqual(queries, [
            "1 Henry Adams St N, San Francisco, CA",
            "1 Henry Adams St, San Francisco, CA",
        ])

    def test_short_address_has_no_trimmed_fallback(self):
        queries = []

        def fetch_json(params):
            queries.append(params["q"])
            return []

        coder = Geocoder(FakeCacheStore(), fetch_json)
        self.assertIsNone(coder.geocode("1 Nowhere St"))
        self.assertEqual(len(queries), 1)  # "1 Nowhere" alone would be junk


if __name__ == "__main__":
    unittest.main()
