"""The Windows console uses only the runner's existing loopback API."""

from http.client import HTTPConnection
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch


class RunnerDesktopTests(unittest.TestCase):
    def setUp(self):
        from app import local_monitor

        self.worker = SimpleNamespace(current_request_ids=[], workshop_active_count=0,
                                      project_qa_active=False, system_release_active=False)
        settings = SimpleNamespace(runner_monitor_host="127.0.0.1", runner_monitor_port=0,
                                   runner_id="desktop-test", runner_version="test")
        scope = patch.object(local_monitor, "settings", settings)
        scope.start()
        self.addCleanup(scope.stop)
        self.server = local_monitor.LocalMonitorServer(self.worker, None, lambda: {"available": False})
        self.server.start()
        self.addCleanup(self.server.stop)

    def health(self):
        client = HTTPConnection(*self.server._server.server_address, timeout=3)
        try:
            client.request("GET", "/healthz")
            response = client.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            return json.loads(response.read())
        finally:
            client.close()

    def test_controls_are_busy_during_system_release_without_a_request(self):
        self.assertEqual(self.health()["state"], "idle")
        self.worker.system_release_active = True
        health = self.health()
        self.assertEqual(health["state"], "working")
        self.assertEqual(health["system_release_active_count"], 1)
        self.assertEqual(health["active_count"], 1)
        self.worker.current_request_ids = ["one", "two"]
        self.worker.project_qa_active = True
        self.worker.workshop_active_count = 2
        health = self.health()
        self.assertEqual(health["active_count"], 6)
        self.assertEqual(health["current_request_ids"], ["one", "two"])
        del self.worker.system_release_active
        self.assertEqual(self.health()["active_count"], 5)
