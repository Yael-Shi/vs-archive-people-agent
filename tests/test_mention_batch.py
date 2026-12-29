"""No network or API key required."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from experiments.mention_batch import Body, predict_batch
from experiments.mention_review import screen_groups, title_choice, workload
from vs_archive_people.artifacts.io import sha256_bytes
from vs_archive_people.find_mentions.proposals import SemanticProposal


class BatchTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.bodies = [Body(i, "manual_text.body", "Dr. Ann met May.") for i in (1, 2)]
        self.local = [
            dict(
                archive_item_id=i,
                text_sha256=sha256_bytes(b.text.encode()),
                original=[[4, 7]],
                known=[],
                joint=[[4, 7]],
            )
            for i, b in enumerate(self.bodies, 1)
        ]
        self.factory = Mock()
        self.detect = self.factory.return_value.detect
        self.detect.return_value = [
            SemanticProposal("S0001", "Dr. Ann", "TITLE_AND_NAME", None, "Ann", "Dr."),
            SemanticProposal("S0001", "May", "FULL_NAME", None, referent="NON_PERSON"),
        ]

    def run_batch(self, factory=None):
        return predict_batch(
            self.bodies, self.local, self.folder, "version", detector_factory=factory
        )

    def test_resume_with_title_and_explicit_rejection(self):
        self.detect.side_effect = [
            self.detect.return_value,
            RuntimeError("interrupted"),
        ]
        with self.assertRaises(RuntimeError):
            self.run_batch(self.factory)
        row = self.run_batch()[1]
        self.assertEqual(row["mentions"][0]["title_surface"], "Dr.")
        self.assertEqual(row["mentions"][0]["name_start_offset"], 4)
        self.assertEqual(row["non_person_ranges"], [[12, 15]])
        self.assertTrue(row["diagnostics"])
        self.detect.side_effect = None
        self.assertEqual(len(self.run_batch(self.factory)), 2)
        self.assertEqual(self.detect.call_count, 3)
        self.assertEqual(self.run_batch(self.factory), self.run_batch())
        self.assertEqual(self.factory.call_count, 2)

    def test_late_corruption_blocks_first_request(self):
        self.run_batch(self.factory)
        (self.folder / "1.json").unlink()
        file = self.folder / "2.json"
        row = json.loads(file.read_bytes())
        self.factory.reset_mock()
        for key, value in [
            ("model", "old"),
            ("run_sha256", "old"),
            ("text_sha256", "bad"),
            ("diagnostics", []),
            ("non_person_ranges", []),
            ("mentions", []),
        ]:
            with self.subTest(key=key):
                file.write_text(json.dumps(dict(row, **{key: value})))
                with self.assertRaises(ValueError):
                    self.run_batch(self.factory)
                self.factory.assert_not_called()

    def test_invalid_local_data_blocks_first_request(self):
        for spans in [[[0, 99]], [[True, 3]], [[4, 7], [4, 7]]]:
            self.local[1]["known"] = spans
            with self.assertRaises(ValueError):
                self.run_batch(self.factory)
        self.factory.assert_not_called()

    def test_title_and_negative_evidence(self):
        row = self.run_batch(self.factory)[1]
        text = self.bodies[0].text
        self.assertEqual(
            title_choice(text, row, [(12, 15)], set())[0], "non_person_conflict"
        )
        self.assertEqual(
            title_choice(text, row, [(0, 7), (4, 7)], {"dr."}),
            ("explicit_title", (4, 7)),
        )
        self.assertEqual(
            title_choice(text, row, [(4, 7)], set())[0], "unverified_title"
        )
        self.assertEqual(
            title_choice(
                "מלכה לוי",
                {"mentions": [], "non_person_ranges": []},
                [(0, 8), (5, 8)],
                {"מלכה"},
            )[0],
            "unsplit_prefix",
        )
        ignored = {"start": 12, "end": 15}
        group = dict(candidates=[ignored], status="agreement", selected=[[12, 15]])
        self.assertFalse(screen_groups(text, row, [group], set(), use_titles=True))
        self.assertEqual(group["status"], "review")
        self.assertEqual(group["selected"], [])

    def test_groups_are_not_mentions(self):
        group = dict(start=0, end=7, status="review", candidates=[dict(start=0, end=7)])
        ref = {
            1: dict(
                mentions=[
                    dict(start=0, end=3),
                    dict(start=4, end=7),
                    dict(start=9, end=10),
                ]
            )
        }
        counts = workload([dict(archive_item_id=1, groups=[group])], ref)
        self.assertEqual(counts["review_groups"], 1)
        self.assertEqual(counts["review_mentions"], 2)
        self.assertEqual(counts["missed_without_overlap"], 1)
        self.assertEqual(counts["missed_without_proposal"], 3)
