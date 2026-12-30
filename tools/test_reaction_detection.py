import unittest
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from its_giving_v2 import (Baseline, CueSmoother, PersonalBaseline, POSES, ReactionGate,
                           OverlayLatch, VariantSelector, assign_track_ids, decide, find_asset_file,
                           load_asset, upward_gaze, head_pose_angles,
                           MEME_CAPTIONS, load_meme_assets, render_meme_card)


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
            ("yawn", dict(jaw=0.7, eyes_wide=0.1, mouth_ratio=0.8)),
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

    def test_gate_requires_sustained_evidence_and_resets_after_gap(self):
        gate = ReactionGate()
        self.assertIsNone(gate.update("yawn", 1.0))
        self.assertIsNone(gate.update("yawn", 2.0))
        for i in range(1, 13):
            self.assertIsNone(gate.update("yawn", 2 + i / 30))
        self.assertEqual(gate.update("yawn", 2.5), "yawn")
        self.assertEqual(gate.update("head_nod", 2.53), "head_nod")

    def test_confident_reaction_is_fast_but_single_frame_noise_is_rejected(self):
        gate = ReactionGate()
        self.assertIsNone(gate.update("shocked", 1.0, 0.9))
        for i in range(1, 4):
            self.assertIsNone(gate.update("shocked", 1 + i / 30, 0.9))
        self.assertEqual(gate.update("shocked", 1 + 4 / 30, 0.9), "shocked")
        self.assertIsNone(gate.update("angry", 1.14, 0.9))
        self.assertIsNone(gate.update(None, 1.16))

    def test_vote_tolerates_brief_dropouts_without_accepting_alternation(self):
        gate = ReactionGate()
        results = [gate.update(None if i % 7 == 4 else "yawn", 1 + i / 30)
                   for i in range(35)]
        self.assertIn("yawn", results)
        gate = ReactionGate()
        self.assertNotIn("yawn", [gate.update("yawn" if i % 2 else None, 1 + i / 30)
                                  for i in range(60)])

    def test_head_pose_matrix_and_invalid_fallback(self):
        angle = np.radians(25)
        matrix = np.eye(4)
        matrix[:3, :3] = [[np.cos(angle), 0, np.sin(angle)], [0, 1, 0],
                           [-np.sin(angle), 0, np.cos(angle)]]
        matrix[:3, :3] *= 2
        yaw, pitch = head_pose_angles(matrix)
        self.assertAlmostEqual(yaw, 25)
        self.assertAlmostEqual(pitch, 0)
        for invalid in (None, np.zeros((4, 4)), np.eye(3), np.full((4, 4), np.nan)):
            self.assertIsNone(head_pose_angles(invalid))

    def test_side_glance_requires_supporting_pose(self):
        cues = dict(self.neutral, yaw_deg=12, side_gaze=0.7)
        self.assertEqual(decide(self.face, [], None, 0, 0, cues)[0], "suspicious")
        cues["yaw_deg"] = 0
        self.assertIsNone(decide(self.face, [], None, 0, 0, cues)[0])

    def test_yawn_wins_over_finger_near_mouth_and_surprise(self):
        hand = SimpleNamespace(thumb=(150, 150), index=(100, 125), palm=(145, 140),
                               pointing=True, open=False)
        cues = dict(self.neutral, jaw=0.75, mouth_ratio=0.85, eyes_wide=0.4)
        self.assertEqual(decide(self.face, [hand], None, 0, 0, cues)[0], "yawn")

    def test_yawn_sequence_needs_sustained_evidence(self):
        gate, latch = ReactionGate(), OverlayLatch()
        shown = []
        for i in range(25):
            now = 1 + i / 30
            raw = None if i == 5 else "yawn"
            shown.append(latch.update(raw, gate.update(raw, now), now))
        self.assertEqual(shown[:13], [None] * 13)
        self.assertIn("yawn", shown[13:])

    def test_alternating_labels_do_not_flash(self):
        gate, latch = ReactionGate(), OverlayLatch()
        for i in range(30):
            raw = "flirty" if i % 2 else "yawn"
            now = 1 + i / 30
            self.assertIsNone(latch.update(raw, gate.update(raw, now), now))

    def test_every_reaction_generates_captioned_meme_art(self):
        memes, variants = load_meme_assets()
        self.assertEqual(set(memes), set(POSES))
        self.assertEqual(set(variants), set(POSES))
        for pose, asset in memes.items():
            with self.subTest(pose=pose):
                self.assertTrue(asset.frames)
                self.assertEqual(asset.frames[0].ndim, 3)
                self.assertEqual(asset.frames[0].shape[2], 4)
                self.assertTrue(all(len(caption) >= 8 for caption in MEME_CAPTIONS[pose]))
                self.assertGreaterEqual(len(variants[pose]), len(MEME_CAPTIONS[pose]) - 1)

    def test_generated_card_is_face_overlay_compatible(self):
        original = load_asset("yawn")
        card = render_meme_card(original, MEME_CAPTIONS["yawn"][0])
        self.assertEqual(len(card.frames), 1)
        self.assertEqual(card.frames[0].shape[2], 4)
        self.assertGreater(card.frames[0].shape[0], original.frames[0].shape[0])

    def test_previous_reactions_keep_their_original_art(self):
        original = ("time_out", "heart", "cover_nose", "crashing_out", "dance",
                    "nose_closed", "flirty", "hand_up", "tongue_out", "open_mouth",
                    "disgusted", "talking_to_wall", "suspicious", "spin")
        for pose in original:
            with self.subTest(pose=pose):
                self.assertIn(pose, POSES)
                self.assertTrue(Path(find_asset_file(pose)).is_file())

    def test_flirty_requires_a_finger_and_a_small_mouth_expression(self):
        hand = SimpleNamespace(thumb=(150, 150), index=(100, 125), palm=(145, 140),
                               pointing=True, open=False)
        self.assertIsNone(decide(self.face, [], None, 0, 0, dict(self.neutral, pucker=0.6))[0])
        self.assertEqual(decide(self.face, [hand], None, 0, 0, dict(self.neutral, smile=0.6, jaw=0.2))[0], "flirty")
        self.assertNotEqual(decide(self.face, [hand], None, 0, 0, dict(self.neutral, jaw=0.6))[0], "flirty")

    def test_latch_bridges_dropouts_and_rejects_rapid_switches(self):
        latch = OverlayLatch()
        self.assertEqual(latch.update("yawn", "yawn", 1.0), "yawn")
        self.assertEqual(latch.update(None, None, 1.08), "yawn")
        self.assertEqual(latch.update("flirty", "flirty", 1.2), "yawn")
        self.assertEqual(latch.update("yawn", None, 1.3), "yawn")
        self.assertEqual(latch.update("flirty", "flirty", 1.4), "flirty")
        self.assertIsNone(latch.update(None, None, 1.86))

    def test_unconfirmed_noise_cannot_keep_an_old_overlay_alive(self):
        latch = OverlayLatch()
        latch.update("yawn", "yawn", 1.0)
        latch.update("yawn", None, 1.3)
        self.assertIsNone(latch.update("yawn", None, 1.5))

    def test_variants_stay_fixed_until_a_distinct_episode(self):
        selector = VariantSelector()
        self.assertEqual(selector.select("yawn", ["original", "alternate"], 1), "original")
        selector.touch("yawn", 4)
        self.assertEqual(selector.select("yawn", ["original", "alternate"], 4.5), "original")
        self.assertEqual(selector.select("yawn", ["original", "alternate"], 8), "alternate")

    def test_track_survives_short_dropout_and_expires_after_long_gap(self):
        state = {7: {"center": (100, 100), "last_seen": 1.0}}
        self.assertEqual(assign_track_ids([], state, 8, 1.1)[0], [])
        face = SimpleNamespace(center=(105, 100), w=80)
        self.assertEqual(assign_track_ids([face], state, 8, 1.2)[0], [7])
        self.assertEqual(assign_track_ids([face], state, 8, 1.7)[0], [8])
        self.assertNotIn(7, state)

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
