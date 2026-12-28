import unittest
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from its_giving_v2 import Baseline, CueSmoother, PersonalBaseline, POSES, ReactionGate, decide, load_asset, upward_gaze


class ReactionDetectionTests(unittest.TestCase):
    def setUp(self):
        self.face = SimpleNamespace(w=100, center=(100, 100), nose=(100, 90),
                                    mouth=(100, 125), eye_y=75, top=(100, 50), h=120)
        self.neutral = dict(jaw=0.05, z_jaw=0, smile=0, pucker=0, frown=0,
                            z_sneer=0, sneer=0, z_disgust=0, z_brow=0,
                            z_frown=0, z_lip=0, squint=0, z_squint=0, turn=0)

    def test_distinct_expression_cues(self):
        cases = [
            ("smirk", dict(smile_left=0.8, smile_right=0.2)),
            ("yawn", dict(jaw=0.7, eyes_wide=0.1)),
            ("pout", dict(pucker=0.5, frown=0.5)),
            ("eye_roll", dict(look_up=0.8)),
            ("cheek_puff", dict(cheek_puff=0.7)),
            ("grin", dict(smile=0.9)),
            ("silly", dict(mouth_side=0.7, jaw=0.3)),
            ("delighted", dict(smile=0.7, eyes_wide=0.4, jaw=0.3)),
            ("worried", dict(brow_up=0.7, frown=0.4, eyes_wide=0.2)),
            ("annoyed", dict(brow_imbalance=0.6, squint=0.4)),
            ("wink", dict(wink=0.8, blink_left=0.9, blink_right=0.1)),
            ("wink", dict(wink=0.8, blink_left=0.9, blink_right=0.1, smile=0.9)),
        ]
        for expected, cues in cases:
            with self.subTest(expected=expected):
                self.assertEqual(decide(self.face, [], None, 0, 0, dict(self.neutral, **cues))[0], expected)

    def test_neutral_blink_and_speech_do_not_trigger_wink_or_yawn(self):
        blink = dict(self.neutral, wink=0.1, blink_left=0.9, blink_right=0.9)
        self.assertIsNone(decide(self.face, [], None, 0, 0, blink)[0])
        speech = dict(self.neutral, jaw=0.4, z_jaw=5)
        self.assertNotEqual(decide(self.face, [], None, 0, 0, speech)[0], "yawn")

    def test_gate_requires_continuous_cues(self):
        gate = ReactionGate()
        self.assertIsNone(gate.update("yawn", 1.0))
        self.assertIsNone(gate.update(None, 1.4))
        self.assertIsNone(gate.update("yawn", 1.5))
        self.assertEqual(gate.update("yawn", 2.2), "yawn")
        self.assertEqual(gate.update("head_nod", 2.3), "head_nod")

    def test_confident_reaction_is_fast_but_single_frame_noise_is_rejected(self):
        gate = ReactionGate()
        self.assertIsNone(gate.update("shocked", 1.0, 0.9))
        self.assertIsNone(gate.update("shocked", 1.03, 0.9))
        self.assertEqual(gate.update("shocked", 1.05, 0.9), "shocked")
        self.assertIsNone(gate.update("angry", 1.06, 0.9))
        self.assertIsNone(gate.update(None, 1.08))

    def test_smoothing_follows_changes_and_resets_after_gap(self):
        smoother = CueSmoother()
        smoother.update(dict(jaw=0, smile=0), 1.0)
        result = smoother.update(dict(jaw=0, smile=0.8), 1.03)
        self.assertGreater(result["smile"], 0.6)
        self.assertEqual(smoother.update(dict(jaw=0, smile=0), 2.0)["smile"], 0)

    def test_all_decision_labels_have_assets(self):
        source = Path(__file__).resolve().parents[1] / "its_giving_v2.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "decide")
        labels = {n.value for node in ast.walk(function) if isinstance(node, ast.Return)
                  for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
        self.assertLessEqual(labels, set(POSES))

    def test_personal_baseline_requires_sustained_neutral_and_freezes_on_reaction(self):
        face = SimpleNamespace(bs={"jawOpen": 0.12}, turn_signed=0,
                               b=lambda key: {"jawOpen": 0.12}.get(key, 0))
        baseline = PersonalBaseline(Baseline())
        for i in range(15):
            baseline.observe(face, {"neutral": 0.9}, None, 1 + i * 0.1)
        self.assertAlmostEqual(baseline.z("jawOpen", 0.12), 0)
        before = dict(baseline.mean)
        baseline.observe(face, {"neutral": 0.9}, "laughing", 3)
        self.assertEqual(baseline.mean, before)
        other = PersonalBaseline(Baseline())
        other.observe(face, {"neutral": 0.2}, None, 1)
        self.assertFalse(other.mean)

    def test_gaze_requires_both_eyes(self):
        points = np.zeros((478, 2), dtype=np.float32)
        points[145] = points[374] = (0, 10)
        points[468] = points[473] = (0, 1)
        self.assertGreater(upward_gaze(points, 100), 0.6)
        points[473] = (0, 5)
        self.assertEqual(upward_gaze(points, 100), 0)

    def test_missing_art_never_becomes_an_emoji(self):
        with patch("its_giving_v2.find_asset_file", return_value=None):
            with self.assertRaises(FileNotFoundError):
                load_asset("missing")


if __name__ == "__main__":
    unittest.main()
