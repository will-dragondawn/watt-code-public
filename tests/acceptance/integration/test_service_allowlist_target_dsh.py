"""Service allowlist visibility, retained calls and per-session persistence in target DSH."""

import sys
import unittest
from pathlib import Path

PARALLEL = True
REQUIRES = "target-dsh"

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_host_services_target_dsh import run, shown, skip_reason  # noqa: E402


@unittest.skipUnless(skip_reason() is None, skip_reason() or "")
class ServiceAllowlist(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = run("allowlist")

    def test_discovery_and_retained_calls(self):
        r = self.result
        for key, expected in (("hidden", "hidden"), ("call", "called"), ("hiddenAgain", "hidden"), ("saved", "blocked"), ("reopened", "same")):
            self.assertEqual(shown(r[key]), expected, r[key])
        self.assertEqual(r["beforeCount"], [2, 1])
        self.assertEqual(r["beforeCount"], r["afterCount"])
        self.assertIn("completed", shown(r["inFlight"]))
        self.assertEqual(shown(r["nextCell"]), "gone")
        self.assertEqual(shown(r["background"]), "")
        self.assertEqual(shown(r["closedDuringBackground"]), "")
        self.assertEqual(shown(r["backgroundResult"]), "finished")

    def test_session_persistence_and_registration_identity(self):
        r = self.result
        states = lambda key: {row["name"]: row["on"] for row in r[key]}
        self.assertEqual(states("before"), dict(alpha=True, beta=False, gamma=False))
        self.assertEqual(shown(r["other"]), "# namespaces\nalpha")
        self.assertEqual(r["events"][0], r["events"][1])
        self.assertEqual(states("readded"), dict(alpha=True, beta=False, gamma=False))
        self.assertEqual(r["staleBefore"], [])
        self.assertEqual(r["staleAfterToggle"], [])
        self.assertIn("alpha", r["staleAfterRegistration"])
        self.assertEqual(shown(r["oldRegistration"]), "stale")
        self.assertEqual(shown(r["rebound"]), "rebound")
        self.assertEqual(r["beforeFirstSelection"], [False, False])
        self.assertEqual(r["firstNotice"], [dict(reason="selected", variables="empty")])
        self.assertEqual(shown(r["firstCell"]), "first")
        self.assertEqual(shown(r["empty"]), "No services are registered.")
        self.assertEqual(states("afterRestart"), dict(alpha=True, beta=True, gamma=False))
