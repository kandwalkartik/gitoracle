"""Persistence, TTL and bounds for the service cache and job metadata."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ingestion.github import AnalysisError
from services.storage import Store


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)/"cache.sqlite"

    def test_cache_lru_count_bound_and_namespace(self):
        store = Store(self.path, cache_entries=2)
        with patch("services.storage.time.time",return_value=100):
            store.put("snapshot","same",{"value":1})
        with patch("services.storage.time.time",return_value=101):
            store.put("report","same",{"value":2})
        with patch("services.storage.time.time",return_value=102):
            self.assertEqual(store.get("snapshot","same"),{"value":1})
        with patch("services.storage.time.time",return_value=103):
            store.put("report","new",{"value":3})
            self.assertIsNone(store.get("report","same"))
            self.assertEqual(store.get("snapshot","same"),{"value":1})

    def test_ttl_and_entry_size(self):
        store=Store(self.path,cache_ttl=5,max_entry_bytes=40)
        with patch("services.storage.time.time",return_value=100):
            store.put("report","a",{"value":1})
        with patch("services.storage.time.time",return_value=104):
            self.assertIsNotNone(store.get("report","a"))
        with patch("services.storage.time.time",return_value=105):
            self.assertIsNone(store.get("report","a"))
        with self.assertRaises(AnalysisError) as error:
            store.put("report","large",{"value":"x"*50})
        self.assertEqual(error.exception.code,"CACHE_ENTRY_LIMIT")

    def test_cache_total_byte_bound(self):
        store=Store(self.path,cache_bytes=45)
        with patch("services.storage.time.time",return_value=100):
            store.put("report","one",{"value":"x"*20})
        with patch("services.storage.time.time",return_value=101):
            store.put("report","two",{"value":"x"*20})
            self.assertIsNone(store.get("report","one"))
            self.assertIsNotNone(store.get("report","two"))

    def test_interrupted_jobs_and_completed_history_persist(self):
        store=Store(self.path)
        store.add_job("a",{"repository":"demo/payments"})
        store.update_job("a","running")
        store.add_job("b",{"repository":"demo/payments"})
        store.update_job("b","succeeded",report_key="report",metrics={"llm_calls":0})
        store.put("report","report",{"result":"persisted"})
        reopened=Store(self.path)
        self.assertEqual(reopened.job("a")["error"]["code"],"INTERRUPTED")
        self.assertEqual(reopened.job("b")["status"],"succeeded")
        self.assertEqual(reopened.get("report","report"),{"result":"persisted"})

    def test_job_limit_preserves_active_jobs(self):
        store=Store(self.path,job_limit=2)
        store.add_job("a",{})
        store.add_job("b",{})
        with self.assertRaises(AnalysisError):
            store.add_job("c",{})
        store.update_job("b","failed")
        store.add_job("c",{})
        self.assertIsNone(store.job("b"))
        self.assertEqual(store.job("a")["status"],"queued")
