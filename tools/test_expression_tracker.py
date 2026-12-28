import os
import json
import threading
import time
import unittest
from types import SimpleNamespace

import cv2
import numpy as np

from expression_tracker import ExpressionTracker, face_blob, fuse_expression, reaction_confidence, LABELS
from its_giving_v2 import POSES, find_asset_file

MODEL = os.path.join(os.path.dirname(os.path.dirname(__file__)), "models", "human_emotion.onnx")


class ExpressionTests(unittest.TestCase):
    def test_converted_model_runs_and_normalizes(self):
        net = cv2.dnn.readNetFromONNX(MODEL)
        net.setInput(np.zeros((1, 1, 64, 64), np.float32))
        result = net.forward().reshape(-1)
        self.assertEqual(len(result), len(LABELS))
        self.assertTrue(np.isfinite(result).all())
        self.assertAlmostEqual(float(result.sum()), 1.0, places=5)
        # Reference values from the original TFJS graph, using a zero input.
        np.testing.assert_allclose(result, [0.08654232, 0.02555709, 0.14107862,
            0.08607826, 0.17611763, 0.11548774, 0.36913833], atol=2e-4)

    def test_crop_and_small_faces(self):
        frame = np.full((200, 200, 3), 255, np.uint8)
        face = SimpleNamespace(box=(50, 50, 150, 150), roll=15)
        blob = face_blob(frame, face)
        self.assertEqual(blob.shape, (1, 1, 64, 64))
        np.testing.assert_allclose(blob, 1.0, atol=1e-5)
        face.box = (0, 0, 8, 8)
        self.assertIsNone(face_blob(frame, face))

    def test_fusion_requires_confidence_and_matching_cues(self):
        happy = dict(happy=0.85, neutral=0.10, sad=0.05)
        self.assertEqual(fuse_expression(None, dict(smile=0.65, smile_left=0.65, smile_right=0.65), happy), "laughing")
        self.assertIsNone(fuse_expression(None, dict(smile=0.1), happy))
        self.assertIsNone(fuse_expression(None, dict(smile=0.8), dict(happy=0.51, neutral=0.49)))
        self.assertEqual(fuse_expression("wink", dict(smile=0.8), happy), "wink")
        self.assertEqual(fuse_expression("angry", {}, None), "angry")

    def test_neutral_rejects_weak_matches_but_preserves_strong_or_specific_cues(self):
        neutral = dict(neutral=0.9, surprise=0.1)
        self.assertIsNone(fuse_expression("shocked", dict(eyes_wide=0.32, jaw=0.20), neutral))
        self.assertEqual(fuse_expression("shocked", dict(eyes_wide=0.7, jaw=0.5), neutral), "shocked")
        self.assertEqual(fuse_expression("wink", {}, neutral), "wink")
        self.assertEqual(reaction_confidence("shocked", dict(surprise=0.8)), 0.8)
        self.assertEqual(reaction_confidence("wink", dict(surprise=0.8)), 0)

    def test_worker_returns_per_person_and_stops(self):
        class Net:
            def setInput(self, blob):
                pass
            def forward(self):
                return np.array([[0, 0, 0, 0.8, 0, 0, 0.2]], np.float32)
        tracker = ExpressionTracker(MODEL, net=Net())
        try:
            face = SimpleNamespace(box=(30, 30, 100, 100), roll=0)
            tracker.submit(np.zeros((150, 150, 3), np.uint8), [42], [face])
            deadline = time.monotonic() + 2
            while 42 not in tracker.results() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertAlmostEqual(tracker.results()[42]["happy"], 0.8, places=5)
        finally:
            tracker.stop()
        self.assertFalse(tracker.thread.is_alive())

    def test_every_reaction_has_art(self):
        self.assertTrue(all(find_asset_file(pose) for pose in POSES))
        self.assertIn("cover_nose", POSES)
        self.assertIn("nose_closed", POSES)

    def test_variant_manifest_references_real_unique_art(self):
        assets = os.path.join(os.path.dirname(os.path.dirname(__file__)), "assets")
        with open(os.path.join(assets, "variants.json"), encoding="utf8") as stream:
            variants = json.load(stream)
        files = []
        for pose, names in variants.items():
            self.assertIn(pose, POSES)
            for name in names:
                self.assertTrue(os.path.isfile(os.path.join(assets, name)))
                files.append(name)
        self.assertEqual(len(files), len(set(files)))

    def test_model_cannot_replace_a_yawn_with_flirty_or_surprise(self):
        self.assertEqual(fuse_expression("yawn", dict(jaw=0.8, eyes_wide=0.5),
                                         dict(surprise=0.95, neutral=0.05)), "yawn")


if __name__ == "__main__":
    unittest.main()
