"""Local, asynchronous expression evidence from Human's Oarriaga model."""
import os
import threading
import time

import cv2
import numpy as np

LABELS = ("angry", "disgust", "fear", "happy", "sad", "surprise", "neutral")


def face_blob(frame, face):
    """Align the eye line and normalize grayscale exactly as Human does."""
    x0, y0, x1, y1 = face.box
    side = max(x1 - x0, y1 - y0) * 1.16
    if side < 24:
        return None
    center = ((x0 + x1) / 2, (y0 + y1) / 2)
    matrix = cv2.getRotationMatrix2D(center, face.roll, 64 / side)
    matrix[0, 2] += 31.5 - center[0]
    matrix[1, 2] += 31.5 - center[1]
    crop = cv2.warpAffine(frame, matrix, (64, 64), flags=cv2.INTER_LINEAR,
                          borderMode=cv2.BORDER_REFLECT_101)
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY).astype(np.float32)
    return ((gray / 255.0 - 0.5) * 2.0)[None, None, :, :]


def fuse_expression(raw, cues, scores):
    """Use a confident second opinion only with matching landmark evidence.

    Specific gestures and expressions keep priority. An uncertain or missing
    model result leaves the existing rules unchanged.
    """
    if not scores:
        return raw
    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    if len(ranked) < 2:
        return raw
    label, confidence = ranked[0]
    if confidence < 0.43 or confidence - ranked[1][1] < 0.12:
        return raw
    get = lambda key: cues.get(key, 0.0)
    evidence = {
        "happy": (get("smile") > 0.43 and abs(get("smile_left") - get("smile_right")) < 0.35, "laughing"),
        "sad": (get("frown") > 0.22 and get("brow_up") > 0.30, "crying"),
        "surprise": (get("eyes_wide") > 0.23 and get("jaw") > 0.16, "shocked"),
        "angry": (get("z_brow") > 2.5 and get("jaw") < 0.30, "angry"),
        "disgust": (get("sneer") > 0.06 or get("z_disgust") > 6.0, "disgusted"),
        "fear": (get("brow_up") > 0.38 and get("eyes_wide") > 0.22, "confused"),
    }
    # Never replace a more specific gesture, wink, yawn or asymmetric smile.
    broad = {None, "open_mouth", "laughing", "crying", "shocked",
             "angry", "disgusted", "confused"}
    if raw not in broad:
        return raw
    # A neutral model prediction can reject weak, ambiguous rule matches.
    # Strong landmark evidence still works when the model is wrong.
    weak = {
        "shocked": get("eyes_wide") < 0.48 or get("jaw") < 0.28,
        "angry": get("z_brow") < 4.5,
        "disgusted": get("sneer") < 0.12 and get("z_disgust") < 12,
        "crying": get("brow_up") < 0.65,
        "confused": get("eyes_wide") < 0.32,
        "laughing": get("smile") < 0.75,
    }
    if label == "neutral" and confidence >= 0.72 and weak.get(raw, False):
        return None
    if label in evidence and evidence[label][0]:
        return evidence[label][1]
    return raw


def reaction_confidence(raw, scores):
    """Return model support only for reactions with a corresponding label."""
    labels = {"laughing": "happy", "grin": "happy", "delighted": "happy",
              "shocked": "surprise", "angry": "angry", "annoyed": "angry",
              "disgusted": "disgust", "crying": "sad", "worried": "sad",
              "confused": "fear"}
    return (scores or {}).get(labels.get(raw), 0.0)


class ExpressionTracker:
    """Keep inference off the render thread and discard stale results."""
    def __init__(self, model_path, net=None):
        self.net = net if net is not None else cv2.dnn.readNetFromONNX(os.fspath(model_path))
        self.condition = threading.Condition()
        self.pending = None
        self.scores = {}
        self.closed = False
        self.next_submit = 0.0
        self.thread = threading.Thread(target=self._run, name="expression-tracker", daemon=True)
        self.thread.start()

    def submit(self, frame, ids, faces):
        now = time.monotonic()
        if not faces or now < self.next_submit:
            return
        self.next_submit = now + 0.08
        batch = []
        for person_id, face in zip(ids, faces):
            blob = face_blob(frame, face)
            if blob is not None:
                batch.append((person_id, blob))
        with self.condition:
            self.pending = (now, batch)
            self.condition.notify()

    def results(self):
        now = time.monotonic()
        with self.condition:
            return {key: dict(scores) for key, (when, scores) in self.scores.items()
                    if now - when < 0.30}

    def _run(self):
        try:
            while True:
                with self.condition:
                    self.condition.wait_for(lambda: self.closed or self.pending is not None)
                    if self.closed:
                        return
                    when, batch = self.pending
                    self.pending = None
                updated = {}
                for person_id, blob in batch:
                    self.net.setInput(blob)
                    values = self.net.forward().reshape(-1)
                    if len(values) != len(LABELS) or not np.isfinite(values).all():
                        continue
                    current = dict(zip(LABELS, map(float, values)))
                    previous = self.scores.get(person_id)
                    if previous and 0 < when - previous[0] < 0.30:
                        change = sum(abs(v - previous[1][k]) for k, v in current.items())
                        # Respond immediately to a clear change in expression.
                        alpha = 1.0 if change > 0.85 else 1 - np.exp(-(when - previous[0]) / 0.09)
                        current = {k: alpha * v + (1 - alpha) * previous[1][k] for k, v in current.items()}
                    updated[person_id] = (when, current)
                with self.condition:
                    self.scores = updated
        except Exception as error:
            print(f"Expression model stopped; landmark detection remains active: {error}")

    def stop(self):
        with self.condition:
            self.closed = True
            self.condition.notify_all()
        self.thread.join()
