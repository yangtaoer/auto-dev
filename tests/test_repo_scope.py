"""Offline regression cases using synthetic identities and units."""

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from scope_preflight import catalog, classify, Case

FIXTURES = ROOT / "tests/fixtures/knowledge.json"


class ScopeTest(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(FIXTURES.read_bytes())
        self.case = self.data["cases"][0]["input"]

    def test_catalog(self):
        self.assertGreaterEqual(len(catalog(FIXTURES)), 10)
        with tempfile.TemporaryDirectory() as temp:
            p = Path(temp) / "fixture.json"
            for extra in [
                {"id": "bad id"},
                {"recorded": "yesterday"},
                {"password": "value"},
                {"credential_ref": "a/b"},
                {"revision": "local"},
                {"origin": "guess"},
            ]:
                with self.subTest(fields=extra.keys()):
                    new = {
                        **self.data,
                        "sources": [
                            {**self.data["sources"][0], **extra},
                            *self.data["sources"][1:],
                        ],
                    }
                    p.write_text(json.dumps(new), encoding="utf8")
                    with self.assertRaises((TypeError, ValueError)):
                        catalog(p)
            self.data["sources"].append(self.data["sources"][0])
            p.write_text(json.dumps(self.data), encoding="utf8")
            with self.assertRaises(ValueError):
                catalog(p)

    def test_identity_post_and_source_must_be_confirmed_first(self):
        for field in Case.__annotations__:
            self.assertEqual(
                classify({k: v for k, v in self.case.items() if k != field}),
                "review",
                field,
            )
        for change in (
            {"observed_login": "demo"},
            {"observed_post": "值长", "allowed_areas": []},
            {"areano": 8},
            {"rows": [{}]},
            {"rows": [None]},
            {"allowed_areas": None},
            {"allowed_areas": "08"},
            {"region": ""},
        ):
            self.assertEqual(classify({**self.case, **change}), "review", change)

    def test_direction_multi_level_and_exact_domain(self):
        def decide(**extra):
            return classify({**self.case, **extra})

        self.assertEqual(decide(issuer="站乙", receiver="调度甲"), "outside")
        self.assertEqual(decide(issuer="站乙", receiver="站丙"), "direct")
        self.assertEqual(decide(receiver="站丙"), "outside")
        self.assertEqual(decide(allowed_areas=["8"]), "outside")
        self.assertEqual(decide(allowed_areas=[]), "outside")
        self.assertEqual(decide(rows=[]), "outside")
        self.assertEqual(decide(areano="A-08", allowed_areas=["A-08"]), "direct")
        self.assertEqual(
            decide(
                allowed_areas=["08"] + [str(i) for i in range(2048)],
                rows=[
                    {"FLORGANNAME": str(i), "SLORGANNAME": str(i + 1)}
                    for i in range(4096)
                ]
                + self.case["rows"],
            ),
            "direct",
        )
