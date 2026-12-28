import threading
import time
import unittest
from types import SimpleNamespace

import numpy as np
from its_giving_v2 import GestureTracker, Motion, VirtualCameraPublisher, inference_image


class PipelineTests(unittest.TestCase):
    def test_head_motion_uses_elapsed_time_at_high_frame_rates(self):
        motion = Motion()
        motion.update([], SimpleNamespace(w=100, center=(100, 100)), now=1.0)
        motion.update([], SimpleNamespace(w=100, center=(100, 104)), now=1.03)
        motion.update([], SimpleNamespace(w=100, center=(100, 108)), now=1.09)
        self.assertTrue(motion.nod)

    def test_inference_image_preserves_aspect_ratio(self):
        image = inference_image(np.zeros((720, 1280, 3), np.uint8))
        self.assertEqual((image.width, image.height), (640, 360))
        small = inference_image(np.zeros((480, 640, 3), np.uint8))
        self.assertEqual((small.width, small.height), (640, 480))

    def test_gesture_worker_runs_and_closes_detectors(self):
        class Detector:
            def __init__(self):
                self.called = threading.Event()
                self.closed = False

            def detect_for_video(self, image, timestamp):
                self.called.set()
                return SimpleNamespace(hand_landmarks=[], pose_landmarks=[])

            def close(self):
                self.closed = True

        hand, pose = Detector(), Detector()
        tracker = GestureTracker(hand, pose, 640, 480)
        try:
            tracker.submit(object(), 1)
            self.assertTrue(hand.called.wait(2))
            self.assertTrue(pose.called.wait(2))
            self.assertEqual(tracker.results(), ([], []))
        finally:
            tracker.stop()
        self.assertTrue(hand.closed and pose.closed)

    def test_publisher_repeats_latest_frame_and_stops(self):
        class Camera:
            def __init__(self):
                self.frames = []
                self.ready = threading.Event()

            def send(self, frame):
                self.frames.append(frame)
                if len(self.frames) >= 3:
                    self.ready.set()

            def sleep_until_next_frame(self):
                time.sleep(0.005)

        camera = Camera()
        publisher = VirtualCameraPublisher(camera)
        frame = np.zeros((8, 8, 3), np.uint8)
        try:
            publisher.publish(frame)
            self.assertTrue(camera.ready.wait(2))
        finally:
            publisher.stop()
        self.assertIsNone(publisher.error)
        self.assertTrue(all(sent is frame for sent in camera.frames))
        self.assertFalse(publisher.thread.is_alive())


if __name__ == "__main__":
    unittest.main()
