#!/usr/bin/env python3
"""
its_giving_v2.py â€” meme reactions on top of your face, live in Zoom / Meet.

Same as its_giving.py, but expression thresholds are measured in standard
deviations above your own resting face rather than against fixed constants.
Seven seconds of calibration; see README.md.

  python its_giving_v2.py --calibrate
  python its_giving_v2.py [--camera 1] [--no-vcam] [--size 640x480] [--no-flip]

Keys:  q quit   d toggle HUD   c recalibrate   1-9 0 - = [ ] force-show a pose
"""
import argparse
from collections import OrderedDict, deque
import functools
import json
import os
import platform
import subprocess
import sys
import threading
import time
import urllib.request

import cv2
import numpy as np
import mediapipe as mp
from expression_tracker import ExpressionTracker, fuse_expression, reaction_confidence
from mediapipe.tasks import python as mp_tasks
from mediapipe.tasks.python import vision

POSES = ["time_out", "heart", "cover_nose", "crashing_out", "dance", "nose_closed", "flirty", "hand_up",
         "tongue_out", "open_mouth", "disgusted", "talking_to_wall", "suspicious", "spin",
         "shocked", "laughing", "crying", "confused", "facepalm", "clapping", "head_nod",
         "head_shake", "shrug", "arms_up", "angry", "wink",
         "smirk", "yawn", "pout", "eye_roll", "cheek_puff", "grin", "silly", "annoyed", "worried", "delighted"]
TEST_KEYS = "1234567890-=[]"

FACE_SCALE = 2.0
HOLD_SECONDS = 0.45
# Trigger on the first confident frame. Assets are preloaded at startup, so
# reaction changes never wait for disk access.
# Expression matches can react on the first frame. Spatial hand/body gestures
# need two consecutive frames (about 33â€“67 ms at normal webcam rates) to avoid
# accidental triggers from landmark jitter.
REACTION_DELAY = {
    "clapping": 0.0, "head_nod": 0.0, "head_shake": 0.0, "shrug": 0.0,
    "open_mouth": 0.24, "yawn": 0.42, "eye_roll": 0.22, "wink": 0.18,
    "cheek_puff": 0.20, "spin": 0.20, "flirty": 0.25,
    "cover_nose": 0.16, "nose_closed": 0.16, "hand_up": 0.14,
    "heart": 0.14, "time_out": 0.14,
}


class ReactionGate:
    """Confirm cues using recent time-weighted evidence, tolerating brief dropouts."""

    def __init__(self):
        self.samples = deque()
        self.previous = None
        self.when = None

    def update(self, raw, now, confidence=0.0):
        if self.when is not None:
            dt = now - self.when
            if dt <= 0 or dt > 0.15:
                self.samples.clear()
            else:
                self.samples.append((self.when, now, self.previous))
        self.previous, self.when = raw, now
        while self.samples and self.samples[0][1] <= now - 1.0:
            self.samples.popleft()
        if not raw:
            return None
        delay = REACTION_DELAY.get(raw, 0.12 if confidence >= 0.75 else 0.16)
        if delay == 0:
            return raw
        cutoff = now - max(0.24, delay * 1.7)
        support = total = 0.0
        for start, end, label in self.samples:
            duration = max(0.0, end - max(start, cutoff))
            total += duration
            if label == raw:
                support += duration
        if support + 1e-9 >= delay and total and support / total >= 0.68:
            return raw
        return None


class OverlayLatch:
    """Hold a confirmed reaction through short cue dropouts and switches."""
    def __init__(self):
        self.shown = None
        self.since = self.last_seen = 0.0

    def update(self, raw, confirmed, now):
        if self.shown and confirmed == self.shown:
            self.last_seen = now
        if confirmed and confirmed != self.shown:
            if not self.shown or now - self.since >= 0.35:
                self.shown = confirmed
                self.since = self.last_seen = now
        if self.shown and now - self.last_seen >= HOLD_SECONDS:
            self.shown = None
        return self.shown


class VariantSelector:
    """Keep artwork fixed during an episode, including short dropouts."""
    def __init__(self):
        self.index = {}
        self.last_seen = {}

    def select(self, pose, choices, now):
        index = self.index.get(pose, 0)
        if pose not in self.last_seen or now - self.last_seen[pose] > 3.0:
            self.index[pose] = index + 1
        self.last_seen[pose] = now
        return choices[(self.index.get(pose, 1) - 1) % len(choices)]

    def touch(self, pose, now):
        self.last_seen[pose] = now


class CueSmoother:
    """Time-based smoothing for blendshapes, scoped to one tracked face."""
    def __init__(self):
        self.previous = None
        self.when = None

    def update(self, cues, now):
        dt = now - self.when if self.when is not None else 1.0
        self.when = now
        if self.previous is None or dt <= 0 or dt > 0.3:
            self.previous = dict(cues)
            return dict(cues)
        delta = max(abs(cues.get(k, 0) - self.previous.get(k, 0))
                    for k in ("jaw", "smile", "eyes_wide", "brow_up", "frown"))
        alpha = max(0.15, 1.0 - np.exp(-dt / 0.045))
        if delta > 0.4:
            alpha = max(alpha, 0.8)
        result = {k: alpha * v + (1 - alpha) * self.previous.get(k, v)
                  for k, v in cues.items()}
        self.previous = result
        return dict(result)

Z = dict(
    jaw_open=3.8,
    scream_jaw=2.8,
    tongue_jaw=2.8,
    sneer=3.0,
    disgust=9.0,
    squint=2.8,
)
Z_CAP = 8.0
FLOOR = dict(
    jaw_open=0.30,
    scream_jaw=0.18,
    tongue_jaw=0.18,
    sneer=0.06,
    squint=0.18,
)
T = dict(
    tongue=0.32,
    head_turn=0.11,
    gesture=0.022,
)

CALIB_FILE = "calibration.json"
CALIB_SECONDS = 7.0
CALIB_WARMUP = 1.5
CALIB_MIN_SAMPLES = 30
SIGMA_FLOOR = 0.015
SIGMA_CEIL = 0.080
CALIB_VERSION = 1

GENERIC_SIGMA = 0.035
GENERIC_MEAN = {
    "jawOpen": 0.08, "eyeSquintLeft": 0.10, "eyeSquintRight": 0.10,
    "eyeBlinkLeft": 0.10, "eyeBlinkRight": 0.10, "noseSneerLeft": 0.03, "noseSneerRight": 0.03,
    "browDownLeft": 0.06, "browDownRight": 0.06, "mouthFrownLeft": 0.05, "mouthFrownRight": 0.05,
    "mouthUpperUpLeft": 0.05, "mouthUpperUpRight": 0.05,
}

INNER_LIPS = [78, 95, 88, 178, 87, 14, 317, 402, 318, 324, 308, 415, 310, 311, 312, 13, 82, 81, 80, 191]

MODELS = {
    "face_landmarker.task": "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task",
    "face_detector.tflite": "https://storage.googleapis.com/mediapipe-models/face_detector/blaze_face_short_range/float16/1/blaze_face_short_range.tflite",
    "hand_landmarker.task": "https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task",
    "pose_landmarker_lite.task": "https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task",
    "emotieff_mbf_va_mtl.onnx": "https://raw.githubusercontent.com/sb-ai-lab/EmotiEffLib/main/models/affectnet_emotions/onnx/mbf_va_mtl.onnx",
}
# PyInstaller extracts bundled read-only resources into _MEIPASS in one-file mode.
RESOURCE_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
HERE = RESOURCE_DIR
if getattr(sys, "frozen", False):
    USER_DATA_DIR = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "ItsGiving")
else:
    USER_DATA_DIR = os.path.dirname(os.path.abspath(__file__))
os.makedirs(USER_DATA_DIR, exist_ok=True)


def ensure_models():
    mdir = os.path.join(HERE, "models")
    os.makedirs(mdir, exist_ok=True)
    paths = {}
    for name, url in MODELS.items():
        path = os.path.join(mdir, name)
        if not os.path.exists(path):
            print(f"Downloading {name} ...")
            urllib.request.urlretrieve(url, path)
        paths[name] = path
    return paths


def preflight(model_path):
    """Preflight native MediaPipe startup when running from a real Python interpreter.

    In a PyInstaller-frozen Windows app, sys.executable points to ItsGiving.exe,
    not python.exe. Spawning it with ``-c`` would relaunch this app with invalid
    arguments and make startup fail before the webcam preview appears. The
    packaged app initializes its real detectors immediately afterward, so skip
    only this interpreter-specific subprocess probe when frozen.
    """
    if getattr(sys, "frozen", False):
        return
    code = (
        "import sys\n"
        "from mediapipe.tasks import python as t\n"
        "from mediapipe.tasks.python import vision\n"
        "vision.FaceLandmarker.create_from_options(vision.FaceLandmarkerOptions(\n"
        "    base_options=t.BaseOptions(model_asset_path=sys.argv[1]),\n"
        "    running_mode=vision.RunningMode.VIDEO, num_faces=8,\n"
        "    output_face_blendshapes=True)).close()\n"
    )
    proc = subprocess.run([sys.executable, "-c", code, model_path], capture_output=True, text=True)
    if proc.returncode == 0:
        return
    err = (proc.stderr or "") + (proc.stdout or "")
    print(f"\nMediaPipe cannot start a detector here (python {platform.python_version()}, "
          f"mediapipe {getattr(mp, '__version__', '?')}, exit {proc.returncode}).\n")
    if "Service is unavailable" in err or "MetalHelper" in err or proc.returncode == -6:
        print("Cause: mediapipe 0.10.30+ ships macOS wheels that abort on startup.\n"
              "Fix (Python 3.11 or 3.12) â€” install the pinned set:\n"
              "  pip install -r requirements.txt\n"
              "If you already installed something newer by hand, force it back:\n"
              '  pip install "mediapipe==0.10.21" "numpy<2" "opencv-python<5" "opencv-contrib-python<5"\n')
    else:
        print(err[-1500:])
    sys.exit(1)


def build_detectors(model_paths):
    face = vision.FaceLandmarker.create_from_options(vision.FaceLandmarkerOptions(
        base_options=mp_tasks.BaseOptions(model_asset_path=model_paths["face_landmarker.task"]),
        running_mode=vision.RunningMode.VIDEO, num_faces=8, output_face_blendshapes=True,
        output_facial_transformation_matrixes=True))
    # FaceLandmarker does not expose its internal detector score. Run the lightweight
    # FaceDetector alongside it so the HUD can show a real detector confidence.
    score_face = vision.FaceDetector.create_from_options(vision.FaceDetectorOptions(
        base_options=mp_tasks.BaseOptions(model_asset_path=model_paths["face_detector.tflite"]),
        running_mode=vision.RunningMode.VIDEO, min_detection_confidence=0.0))
    hand = vision.HandLandmarker.create_from_options(vision.HandLandmarkerOptions(
        base_options=mp_tasks.BaseOptions(model_asset_path=model_paths["hand_landmarker.task"]),
        running_mode=vision.RunningMode.VIDEO, num_hands=8))
    pose = vision.PoseLandmarker.create_from_options(vision.PoseLandmarkerOptions(
        base_options=mp_tasks.BaseOptions(model_asset_path=model_paths["pose_landmarker_lite.task"]),
        running_mode=vision.RunningMode.VIDEO, num_poses=8))
    return face, score_face, hand, pose


class Clock:
    """Strictly increasing timestamps for the life of a detector, recalibrations included."""

    def __init__(self):
        self.t0, self.last = time.monotonic(), -1

    def next(self):
        self.last = max(int((time.monotonic() - self.t0) * 1000), self.last + 1)
        return self.last


class Baseline:
    """Your resting face: a mean and a wobble for every channel."""

    def __init__(self, mean=None, sigma=None, samples=0, made=None):
        self.mean = mean or {}
        self.sigma = sigma or {}
        self.samples = samples
        self.made = made
        self.generic = not self.mean

    def z(self, name, value):
        """How far above your neutral this channel is, in standard deviations."""
        if self.generic:
            return (value - GENERIC_MEAN.get(name, 0.02)) / GENERIC_SIGMA
        m = self.mean.get(name)
        if m is None:
            return (value - GENERIC_MEAN.get(name, 0.02)) / GENERIC_SIGMA
        return (value - m) / self.sigma.get(name, SIGMA_CEIL)

    @property
    def neutral_turn(self):
        return self.mean.get("turn_signed", 0.0) if not self.generic else 0.0

    def save(self, path):
        with open(path, "w") as fh:
            json.dump({"version": CALIB_VERSION, "made": self.made, "samples": self.samples,
                       "mean": self.mean, "sigma": self.sigma}, fh, indent=1, sort_keys=True)

    @staticmethod
    def load(path):
        try:
            with open(path) as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return Baseline()
        if data.get("version") != CALIB_VERSION or not data.get("mean"):
            return Baseline()
        return Baseline(data["mean"], data.get("sigma", {}), data.get("samples", 0), data.get("made"))


class PersonalBaseline:
    """Learn a resting face only during sustained, model-confirmed neutrality."""
    def __init__(self, fallback):
        self.fallback = fallback
        self.samples = []
        self.mean, self.variance = {}, {}
        self.last = None

    @property
    def neutral_turn(self):
        return self.fallback.neutral_turn

    def z(self, name, value):
        if name not in self.mean:
            return self.fallback.z(name, value)
        sigma = min(SIGMA_CEIL, max(0.025, self.variance[name] ** 0.5))
        return (value - self.mean[name]) / sigma

    def observe(self, face, scores, raw, now):
        if not self.fallback.generic:
            return
        neutral = (scores or {}).get("neutral", 0.0)
        if (raw is not None or neutral < 0.72 or abs(face.turn_signed) > 0.18
                or face.b("jawOpen") > 0.30 or face.b("browInnerUp") > 0.40):
            self.samples.clear()
            self.last = None
            return
        dt = now - self.last if self.last is not None else 0
        if dt <= 0 or dt > 0.25:
            self.samples.clear()
            dt = 0
        self.last = now
        if not self.mean:
            self.samples.append((now, dict(face.bs)))
            if now - self.samples[0][0] < 1.0:
                return
            for name in face.bs:
                values = np.array([sample.get(name, 0.0) for _, sample in self.samples])
                self.mean[name] = float(np.median(values))
                self.variance[name] = max(0.025 ** 2, float(np.var(values)))
            self.samples.clear()
            return
        alpha = 1 - np.exp(-dt / 8.0)
        for name, value in face.bs.items():
            if name not in self.mean:
                continue
            delta = float(np.clip(value - self.mean[name], -0.08, 0.08))
            self.mean[name] += alpha * delta
            self.variance[name] = (1 - alpha) * self.variance[name] + alpha * delta * delta


class Collector:
    """Running mean and standard deviation per channel, over the calibration window."""

    def __init__(self):
        self.n, self.s, self.ss = 0, {}, {}

    def add(self, face):
        self.n += 1
        for name, v in list(face.bs.items()) + [("turn_signed", face.turn_signed)]:
            self.s[name] = self.s.get(name, 0.0) + v
            self.ss[name] = self.ss.get(name, 0.0) + v * v

    def finish(self):
        mean, sigma = {}, {}
        for name, total in self.s.items():
            m = total / self.n
            var = max(self.ss[name] / self.n - m * m, 0.0)
            mean[name] = round(m, 5)
            sigma[name] = round(min(max(var ** 0.5, SIGMA_FLOOR), SIGMA_CEIL), 5)
        sigma["turn_signed"] = min(max(sigma.get("turn_signed", 0.02), 0.01), 0.10)
        return Baseline(mean, sigma, self.n, time.strftime("%Y-%m-%d %H:%M"))


def calibration_warnings(base):
    """Catch the two ways a calibration goes wrong: mid-expression, or fidgeting."""
    out = []
    if base.mean.get("jawOpen", 0) > 0.30:
        out.append("your mouth looks like it was open â€” don't talk during calibration")
    if max(base.mean.get("noseSneerLeft", 0), base.mean.get("noseSneerRight", 0)) > 0.15:
        out.append("your nose was scrunched â€” hold a bored face, not a reaction")
    if max(base.mean.get("browInnerUp", 0), base.mean.get("browOuterUpLeft", 0)) > 0.35:
        out.append("your eyebrows were up â€” relax them")
    pinned = sum(1 for k, v in base.sigma.items() if v >= SIGMA_CEIL)
    if pinned > 12:
        out.append("you moved a lot â€” sit still and try again for a tighter baseline")
    return out


def run_calibration(cap, face_det, clock, args, W, H, window):
    """Watch a bored face for CALIB_SECONDS and learn what its channels rest at."""
    print(f"\nCalibrating for {CALIB_SECONDS:.0f}s. Sit how you normally sit, look at the "
          "camera, hold a bored face.\nBlinking is fine. Don't talk, smile or raise your eyebrows.")
    col, start, seen_face = Collector(), time.monotonic(), 0
    while True:
        elapsed = time.monotonic() - start
        if elapsed > CALIB_SECONDS:
            break
        ok, frame = cap.read()
        if not ok:
            break
        if frame.shape[0] != H or frame.shape[1] != W:
            frame = cv2.resize(frame, (W, H))
        if not args.no_flip:
            frame = cv2.flip(frame, 1)
        frame = enhance_camera_frame(frame)
        mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
        fr = face_det.detect_for_video(mp_img, clock.next())
        face = Face(fr.face_landmarks[0], fr.face_blendshapes[0] if fr.face_blendshapes else None, W, H) \
            if fr.face_landmarks else None
        if face is not None:
            seen_face += 1
            if elapsed > CALIB_WARMUP and face.bs:
                col.add(face)
        draw_calibration(frame, elapsed, col.n, face)
        cv2.imshow(window, frame)
        if (cv2.waitKey(1) & 0xFF) == ord("q"):
            print("Calibration cancelled.")
            return None

    if col.n < CALIB_MIN_SAMPLES:
        print(f"Calibration failed: only {col.n} usable frames"
              f"{' â€” your face was never detected' if not seen_face else ''}.\n"
              "  - light your face from the front, sit head-and-shoulders in frame, and try again")
        return None
    base = col.finish()
    print(f"Calibrated on {base.samples} frames. Your neutral face:")
    for name in ("jawOpen", "noseSneerLeft", "browDownLeft", "mouthFrownLeft", "eyeSquintLeft"):
        if name in base.mean:
            print(f"  {name:16s} {base.mean[name]:.3f} Â± {base.sigma[name]:.3f}")
    for w in calibration_warnings(base):
        print(f"  ! {w}")
    return base


def draw_calibration(img, elapsed, samples, face):
    H, W = img.shape[:2]
    left = max(0.0, CALIB_SECONDS - elapsed)
    cv2.rectangle(img, (0, 0), (W, 96), (0, 0, 0), -1)
    cv2.putText(img, "CALIBRATING - hold a bored face", (16, 34), cv2.FONT_HERSHEY_SIMPLEX,
                0.8, (255, 255, 255), 2)
    cv2.putText(img, f"{left:0.1f}s   {samples} frames" + ("" if face is not None else "   NO FACE"),
                (16, 64), cv2.FONT_HERSHEY_SIMPLEX, 0.6,
                (255, 255, 255) if face is not None else (0, 140, 255), 2)
    done = int(W * min(elapsed / CALIB_SECONDS, 1.0))
    cv2.rectangle(img, (0, 84), (done, 96), (0, 220, 0), -1)
    if face is not None:
        x0, y0, x1, y1 = face.box
        cv2.rectangle(img, (x0, y0), (x1, y1), (0, 220, 0), 1)


class Asset:
    """One reaction: a list of BGRA frames plus per-frame durations (ms) for GIFs."""

    def __init__(self, frames, durations):
        self.frames = frames
        self.durations = durations
        self.cum = np.cumsum(durations)
        self.total = int(self.cum[-1])
        h, w = frames[0].shape[:2]
        self.aspect = w / h
        self._cache = OrderedDict()
        self._cache_bytes = 0

    def frame_at(self, ms):
        if len(self.frames) == 1:
            return 0
        return int(np.searchsorted(self.cum, ms % self.total, side="right"))

    def scaled(self, idx, height):
        key = (idx, height)
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        w = max(1, int(round(height * self.aspect)))
        image = cv2.resize(self.frames[idx], (w, height), interpolation=cv2.INTER_AREA)
        budget = 96 * 1024 * 1024
        while self._cache and self._cache_bytes + image.nbytes > budget:
            _, old = self._cache.popitem(last=False)
            self._cache_bytes -= old.nbytes
        if image.nbytes <= budget:
            self._cache[key] = image
            self._cache_bytes += image.nbytes
        return image


def to_bgra(img):
    if img.ndim == 2:
        return cv2.cvtColor(img, cv2.COLOR_GRAY2BGRA)
    if img.shape[2] == 3:
        return cv2.cvtColor(img, cv2.COLOR_BGR2BGRA)
    return img


def find_asset_file(pose):
    adir = os.path.join(HERE, "assets")
    if not os.path.isdir(adir):
        return None
    exts = (".gif", ".png", ".jpg", ".jpeg")
    for fn in sorted(os.listdir(adir)):
        stem, ext = os.path.splitext(fn)
        if ext.lower() in exts and (stem == pose or stem.endswith("_" + pose)):
            return os.path.join(adir, fn)
    return None


MEME_CAPTIONS = {
    "time_out": ("ME TRYING TO KEEP IT TOGETHER", "IT IS TIME FOR A BREAK"),
    "heart": ("WHEN THE VIBE IS RIGHT", "OKAY THAT WAS ACTUALLY SWEET"),
    "cover_nose": ("WHEN THE DRAMA GETS TOO REAL", "I CANNOT WATCH THIS"),
    "crashing_out": ("ONE MORE MINOR INCONVENIENCE", "MY LAST TWO BRAIN CELLS"),
    "dance": ("WHEN THE SONG FINALLY HITS", "ME CELEBRATING THE SMALLEST WIN"),
    "nose_closed": ("WHEN SOMEONE SAYS IT SMELLS FINE", "NOPE. ABSOLUTELY NOT"),
    "flirty": ("WELL HELLO THERE", "DID IT JUST GET WARM IN HERE"),
    "hand_up": ("I HAVE A QUESTION", "PICK ME. I KNOW THIS ONE"),
    "tongue_out": ("CAUGHT BEING SILLY", "PROFESSIONAL NONSENSE"),
    "open_mouth": ("WAIT. WHAT JUST HAPPENED", "DID EVERYONE ELSE SEE THAT"),
    "disgusted": ("RESPECTFULLY, NO THANKS", "THAT IS A HARD PASS"),
    "talking_to_wall": ("ME EXPLAINING IT FOR THE FIFTH TIME", "THE WALL IS LISTENING"),
    "suspicious": ("THAT STORY IS NOT ADDING UP", "I AM WATCHING YOU"),
    "spin": ("BUFFERING MY NEXT THOUGHT", "SPINNING UP A RESPONSE"),
    "shocked": ("WELL THAT ESCALATED", "I WAS NOT READY FOR THAT"),
    "laughing": ("I AM TRYING TO BE QUIET", "THAT WAS WAY TOO FUNNY"),
    "crying": ("IT IS FINE. EVERYTHING IS FINE", "SOMEONE PASS THE SNACKS"),
    "confused": ("I NEED THE GROUP CHAT SUMMARY", "PLEASE EXPLAIN LIKE I AM FIVE"),
    "facepalm": ("I CANNOT BELIEVE I DID THAT", "THAT ONE IS ON ME"),
    "clapping": ("OKAY. THAT DESERVES APPLAUSE", "WELL PLAYED"),
    "head_nod": ("YES. EXACTLY THAT", "FINALLY SOMEONE GETS IT"),
    "head_shake": ("ABSOLUTELY NOT", "WE ARE NOT DOING THAT"),
    "shrug": ("IT IS WHAT IT IS", "YOUR GUESS IS AS GOOD AS MINE"),
    "arms_up": ("WE TAKE THOSE WINS", "LET US GOOO"),
    "angry": ("I WOULD LIKE TO SPEAK TO THE MANAGER", "THIS IS NOT THE PLAN"),
    "wink": ("I SAW THAT", "SAY LESS"),
    "smirk": ("I KNOW SOMETHING YOU DO NOT", "WELL WELL WELL"),
    "yawn": ("THIS MEETING COULD HAVE BEEN AN EMAIL", "MY BRAIN HAS LEFT THE CHAT"),
    "pout": ("FINE. I WILL WAIT", "SOMEONE GET ME A SNACK"),
    "eye_roll": ("AND HERE WE GO AGAIN", "THAT IS SO HELPFUL. THANKS"),
    "cheek_puff": ("HOLDING IN MY COMMENT", "I WILL KEEP THAT TO MYSELF"),
    "grin": ("THAT WENT BETTER THAN EXPECTED", "TRYING NOT TO LOOK TOO PLEASED"),
    "silly": ("NO THOUGHTS. JUST VIBES", "I AM BEING COMPLETELY NORMAL"),
    "annoyed": ("A SMALL REQUEST. THEY SAID", "MY PATIENCE HAS LEFT THE CHAT"),
    "worried": ("I HAVE A BAD FEELING ABOUT THIS", "LET US NOT PANIC YET"),
    "delighted": ("THIS IS THE BEST NEWS", "TODAY IS A GOOD DAY"),
}


def render_meme_card(asset, caption, width=384):
    """Create a transparent reaction sticker with a readable meme caption."""
    from PIL import Image, ImageDraw, ImageFont
    frame = asset.frames[0]
    h, w = frame.shape[:2]
    scale = min(width / max(w, 1), 1.0)
    image = Image.fromarray(cv2.cvtColor(
        cv2.resize(frame, (max(1, round(w * scale)), max(1, round(h * scale))),
                   interpolation=cv2.INTER_AREA) if scale < 1 else frame,
        cv2.COLOR_BGRA2RGBA))
    padding = max(8, round(image.width * 0.05))
    font_size = max(12, round(image.width * 0.105))
    font = None
    for font_path in (
        os.path.join(RESOURCE_DIR, "assets", "DejaVuSans-Bold.ttf"),
        os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "arialbd.ttf"),
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ):
        if os.path.isfile(font_path):
            font = ImageFont.truetype(font_path, font_size)
            break
    draw = ImageDraw.Draw(image)
    if font:
        words, lines, line = caption.split(), [], ""
        max_width = image.width - 2 * padding
        for word in words:
            trial = f"{line} {word}".strip()
            if draw.textbbox((0, 0), trial, font=font, stroke_width=2)[2] <= max_width:
                line = trial
            else:
                if line:
                    lines.append(line)
                line = word
        if line:
            lines.append(line)
        line_height = font_size + 4
        caption_h = line_height * len(lines) + 2 * padding
        card = Image.new("RGBA", (image.width, image.height + caption_h), (20, 20, 20, 235))
        card.alpha_composite(image, (0, 0))
        draw = ImageDraw.Draw(card)
        y = image.height + padding
        for line in lines:
            draw.text(((image.width - draw.textbbox((0, 0), line, font=font, stroke_width=2)[2]) / 2, y),
                      line, font=font, fill=(255, 255, 255, 255),
                      stroke_width=2, stroke_fill=(0, 0, 0, 255))
            y += line_height
        image = card
    rgba = np.asarray(image)
    bgra = cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGRA)
    return Asset([bgra], [100])


def load_asset(pose):
    path = find_asset_file(pose)
    if path is None:
        print(f"  {pose:16s} missing reaction asset")
        raise FileNotFoundError(f"Missing or unreadable reaction asset: {pose}")
    frames, durations = [], []
    if path.lower().endswith(".gif"):
        from PIL import Image, ImageSequence
        with Image.open(path) as im:
            for f in ImageSequence.Iterator(im):
                image = cv2.cvtColor(np.array(f.convert("RGBA")), cv2.COLOR_RGBA2BGRA)
                h, w = image.shape[:2]
                if max(h, w) > 384:
                    scale = 384 / max(h, w)
                    image = cv2.resize(image, (max(1, round(w * scale)), max(1, round(h * scale))),
                                       interpolation=cv2.INTER_AREA)
                frames.append(image)
                durations.append(max(20, int(f.info.get("duration", 100))))
    else:
        img = cv2.imread(path, cv2.IMREAD_UNCHANGED)
        if img is not None:
            frames, durations = [to_bgra(img)], [100]
    if not frames:
        print(f"  {pose:16s} could not read {os.path.basename(path)}")
        raise FileNotFoundError(f"Missing or unreadable reaction asset: {pose}")
    print(f"  {pose:16s} {os.path.basename(path)}  ({len(frames)} frame{'s' if len(frames) > 1 else ''})")
    return Asset(frames, durations)



def load_meme_assets():
    """Create a local captioned meme library for every reaction and variant."""
    memes = {}
    variants = {}
    manifest_path = os.path.join(HERE, "assets", "variants.json")
    manifest = {}
    if os.path.isfile(manifest_path):
        with open(manifest_path, encoding="utf-8") as stream:
            manifest = json.load(stream)
    for pose in POSES:
        captions = MEME_CAPTIONS.get(pose, ("THAT IS A REACTION",))
        base = load_asset(pose)
        sources = [base]
        for name in manifest.get(pose, []):
            image = cv2.imread(os.path.join(HERE, "assets", name), cv2.IMREAD_UNCHANGED)
            if image is not None:
                sources.append(Asset([to_bgra(image)], [100]))
        cards = []
        for source_index, source in enumerate(sources):
            for caption_index, caption in enumerate(captions):
                card = render_meme_card(source, caption)
                if source_index == 0 and caption_index == 0:
                    memes[pose] = card
                else:
                    cards.append(card)
        variants[pose] = cards
        print(f"  meme cards      {pose}  ({1 + len(cards)} generated)")
    return memes, variants


def overlay(frame, sprite, x, y):
    """Alpha-composite BGRA sprite onto BGR frame at top-left (x, y), clipped to the frame."""
    H, W = frame.shape[:2]
    h, w = sprite.shape[:2]
    x0, y0, x1, y1 = max(x, 0), max(y, 0), min(x + w, W), min(y + h, H)
    if x0 >= x1 or y0 >= y1:
        return frame
    s = sprite[y0 - y:y1 - y, x0 - x:x1 - x]
    a = s[:, :, 3:4].astype(np.float32) / 255.0
    roi = frame[y0:y1, x0:x1].astype(np.float32)
    frame[y0:y1, x0:x1] = (a * s[:, :, :3] + (1 - a) * roi).astype(np.uint8)
    return frame


def replace_face(frame, sprite, face, scale=1.24):
    """Composite a face-shaped reaction with transparent, feathered edges."""
    if sprite is None or sprite.size == 0 or face.w <= 0 or face.h <= 0:
        return frame
    target_w = max(8, int(round(face.w * scale)))
    target_h = max(8, int(round(face.h * scale)))
    sprite = to_bgra(sprite)
    sh, sw = sprite.shape[:2]
    if not sh or not sw:
        return frame

    # Crop before resizing to avoid huge intermediate images.
    ratio = target_w / target_h
    if sw / sh > ratio:
        crop_w = max(1, min(sw, int(round(sh * ratio))))
        left = (sw - crop_w) // 2
        cropped = sprite[:, left:left + crop_w]
    else:
        crop_h = max(1, min(sh, int(round(sw / ratio))))
        top = (sh - crop_h) // 2
        cropped = sprite[top:top + crop_h, :]

    # Premultiply alpha before resampling to prevent dark fringes.
    source = cropped.astype(np.float32) / 255.0
    source[:, :, :3] *= source[:, :, 3:4]
    plate = cv2.resize(source, (target_w, target_h), interpolation=cv2.INTER_LINEAR)
    yy, xx = np.ogrid[:target_h, :target_w]
    radius = np.sqrt(((xx - (target_w - 1) / 2) / (target_w / 2)) ** 2
                     + ((yy - (target_h - 1) / 2) / (target_h / 2)) ** 2)
    edge = np.clip((1.0 - radius) / 0.18, 0.0, 1.0).astype(np.float32)
    edge = edge * edge * (3.0 - 2.0 * edge)
    plate *= edge[:, :, None]

    # OpenCV rotates counterclockwise for positive angles.
    matrix = cv2.getRotationMatrix2D((target_w / 2, target_h / 2), -face.roll, 1.0)
    cos, sin = abs(matrix[0, 0]), abs(matrix[0, 1])
    out_w = max(1, int(np.ceil(target_h * sin + target_w * cos)))
    out_h = max(1, int(np.ceil(target_h * cos + target_w * sin)))
    matrix[0, 2] += out_w / 2 - target_w / 2
    matrix[1, 2] += out_h / 2 - target_h / 2
    rotated = cv2.warpAffine(plate, matrix, (out_w, out_h),
                             flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT,
                             borderValue=(0, 0, 0, 0))
    cx, cy = face.center
    x, y = int(round(cx - out_w / 2)), int(round(cy - out_h / 2))
    height, width = frame.shape[:2]
    x0, y0 = max(x, 0), max(y, 0)
    x1, y1 = min(x + out_w, width), min(y + out_h, height)
    if x0 >= x1 or y0 >= y1:
        return frame
    patch = rotated[y0 - y:y1 - y, x0 - x:x1 - x]
    roi = frame[y0:y1, x0:x1].astype(np.float32)
    frame[y0:y1, x0:x1] = np.clip(
        patch[:, :, :3] * 255.0 + roi * (1.0 - patch[:, :, 3:4]), 0, 255
    ).astype(np.uint8)
    return frame

def smooth_face_geometry(face, state, now):
    """Smooth only the rendered placement, leaving expression measurements raw."""
    from types import SimpleNamespace
    current = np.array([*face.center, face.w, face.h, face.roll], dtype=np.float64)
    previous = state.get("render_geometry")
    last_time = state.get("render_time", now)
    if previous is not None:
        elapsed = max(0.0, now - last_time)
        distance = np.linalg.norm(current[:2] - previous[:2])
        if elapsed < 0.3 and distance < max(face.w, 1) * 0.8:
            weight = 1.0 - np.exp(-elapsed / 0.045)
            delta = current - previous
            delta[4] = (delta[4] + 180) % 360 - 180
            current = previous + weight * delta
    state["render_geometry"] = current
    state["render_time"] = now
    return SimpleNamespace(center=tuple(current[:2]), w=current[2], h=current[3], roll=current[4])

@functools.lru_cache(maxsize=16)
def gamma_table(step):
    gamma = 1.0 + step * 0.05
    return np.array([min(255, round(((i / 255.0) ** (1.0 / gamma)) * 255))
                     for i in range(256)], dtype=np.uint8)


def enhance_camera_frame(frame):
    """Adaptive cleanup for dim, low-contrast or mildly soft webcam frames."""
    if frame is None or frame.size == 0:
        return frame
    # Estimate lighting on a thumbnail to avoid full-HD analysis every frame.
    height, width = frame.shape[:2]
    sample = cv2.resize(frame, (min(320, width), max(1, round(height * min(320, width) / width))),
                        interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(sample, cv2.COLOR_BGR2GRAY)
    brightness = float(np.mean(gray))
    contrast = float(np.std(gray))
    result = frame

    # Lift underexposed frames without aggressively washing out normal lighting.
    if brightness < 92:
        step = max(1, min(11, round(min(0.55, (92.0 - brightness) / 150.0) / 0.05)))
        result = cv2.LUT(result, gamma_table(step))

    # Local contrast enhancement helps faces remain separable in haze or flat lighting.
    if contrast < 28 and brightness > 35:
        lab = cv2.cvtColor(result, cv2.COLOR_BGR2LAB)
        light, a, b = cv2.split(lab)
        light = cv2.createCLAHE(clipLimit=1.8, tileGridSize=(8, 8)).apply(light)
        result = cv2.cvtColor(cv2.merge((light, a, b)), cv2.COLOR_LAB2BGR)

    return result


def inference_image(frame, max_width=640):
    """Build a smaller RGB image while retaining normalized landmark coordinates."""
    height, width = frame.shape[:2]
    if width > max_width:
        frame = cv2.resize(frame, (max_width, max(1, round(height * max_width / width))),
                           interpolation=cv2.INTER_AREA)
    return mp.Image(image_format=mp.ImageFormat.SRGB,
                    data=cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))


def dist(a, b):
    return float(np.hypot(a[0] - b[0], a[1] - b[1]))


def upward_gaze(points, face_width):
    """Estimate upward iris movement relative to each eye's lids."""
    if len(points) < 478 or face_width <= 0:
        return 0.0
    scores = []
    for top, bottom, iris in ((159, 145, 468), (386, 374, 473)):
        axis = points[bottom] - points[top]
        length = float(np.linalg.norm(axis))
        if length < face_width * 0.035:
            return 0.0
        position = float(np.dot(points[iris] - points[top], axis) / (length * length))
        scores.append(float(np.clip((0.5 - position) * 2, 0, 1)))
    return min(scores)


def head_pose_angles(matrix):
    """Extract yaw and pitch from a MediaPipe face transform in degrees."""
    if matrix is None:
        return None
    try:
        transform = np.asarray(matrix, dtype=float)
        if transform.shape != (4, 4) or not np.isfinite(transform).all():
            return None
        rotation = transform[:3, :3]
        if abs(np.linalg.det(rotation)) < 1e-6:
            return None
        u, _, vt = np.linalg.svd(rotation)
        rotation = u @ vt
        if np.linalg.det(rotation) < 0:
            return None
        yaw = np.degrees(np.arctan2(rotation[0, 2], rotation[2, 2]))
        pitch = np.degrees(np.arctan2(-rotation[1, 2], np.hypot(rotation[0, 2], rotation[2, 2])))
        return float(yaw), float(pitch)
    except (ValueError, TypeError, np.linalg.LinAlgError):
        return None


class Face:
    def __init__(self, lms, blendshapes, W, H, transform=None):
        p = np.array([[l.x * W, l.y * H] for l in lms], np.float32)
        self.pts = p
        x0, y0 = p.min(0)
        x1, y1 = p.max(0)
        self.box = (int(x0), int(y0), int(x1), int(y1))
        self.w, self.h = float(x1 - x0), float(y1 - y0)
        self.look_up = upward_gaze(p, self.w)
        self.center = ((x0 + x1) / 2, (y0 + y1) / 2)
        self.nose, self.chin, self.top = p[1], p[152], p[10]
        self.mouth = (p[13] + p[14]) / 2
        self.mouth_ratio = dist(p[13], p[14]) / max(dist(p[78], p[308]), 1.0)
        self.eye_y = float((p[33][1] + p[263][1]) / 2)
        # Roll follows the eye line so the replacement stays aligned as the head tilts.
        self.roll = float(np.degrees(np.arctan2(p[263][1] - p[33][1], p[263][0] - p[33][0])))
        cl, cr = p[234], p[454]
        self.turn_signed = float((self.nose[0] - cl[0]) / max(cr[0] - cl[0], 1e-3) - 0.5)
        self.pose_angles = head_pose_angles(transform)
        self.bs = {c.category_name: c.score for c in (blendshapes or [])}

    def b(self, name):
        return self.bs.get(name, 0.0)


class Hand:
    def __init__(self, lms, W, H):
        p = np.array([[l.x * W, l.y * H] for l in lms], np.float32)
        self.palm = p[[0, 5, 9, 13, 17]].mean(0)
        self.thumb, self.index, self.middle = p[4], p[8], p[12]
        d = p[9] - p[0]
        self.horizontal = abs(d[0]) > 1.5 * abs(d[1])
        self.vertical = abs(d[1]) > 1.5 * abs(d[0])
        ext = [dist(p[0], p[t]) > 1.2 * dist(p[0], p[t - 2]) for t in (8, 12, 16, 20)]
        self.open = sum(ext) >= 3
        # A deliberate sideways index point: index extended, remaining fingers
        # curled. This is distinct from general hand movement or a thumbs-up.
        self.pointing = ext[0] and not any(ext[1:])


class Body:
    """Upper-body pose: shoulders 11/12, elbows 13/14, wrists 15/16."""

    def __init__(self, lms, W, H):
        p = np.array([[l.x * W, l.y * H] for l in lms], np.float32)
        self.shoulders, self.elbows, self.wrists = p[[11, 12]], p[[13, 14]], p[[15, 16]]
        vis = [getattr(lms[i], "visibility", 1.0) for i in (11, 12, 13, 14)]
        self.seen = min(vis) > 0.5
        shoulder_y = float(self.shoulders[:, 1].mean())
        self.elbows_up = self.seen and bool((self.elbows[:, 1] < shoulder_y).all())

class GestureTracker:
    """Run slower gesture models on the newest frame without blocking face rendering."""

    def __init__(self, hand_detector, pose_detector, width, height):
        self.hand_detector = hand_detector
        self.pose_detector = pose_detector
        self.width, self.height = width, height
        self.condition = threading.Condition()
        self.latest = None
        self.sequence = 0
        self.closed = False
        self.hands, self.bodies = [], []
        self.hand_time = self.pose_time = 0.0
        self.thread = threading.Thread(target=self._run, name="gesture-tracker", daemon=True)
        self.thread.start()

    def submit(self, image, timestamp):
        with self.condition:
            self.latest = (image, timestamp, time.monotonic())
            self.sequence += 1
            self.condition.notify()

    def results(self):
        with self.condition:
            now = time.monotonic()
            return (self.hands if now - self.hand_time < 0.22 else [],
                    self.bodies if now - self.pose_time < 0.35 else [])

    def _run(self):
        seen = 0
        next_hand = next_pose = 0.0
        try:
            while True:
                with self.condition:
                    self.condition.wait_for(lambda: self.closed or self.sequence != seen)
                    if self.closed:
                        return
                    seen = self.sequence
                    image, timestamp, captured = self.latest
                now = time.monotonic()
                if now >= next_hand:
                    result = self.hand_detector.detect_for_video(image, timestamp)
                    hands = [Hand(points, self.width, self.height) for points in result.hand_landmarks]
                    with self.condition:
                        self.hands, self.hand_time = hands, captured
                    next_hand = time.monotonic() + 0.08
                if now >= next_pose:
                    result = self.pose_detector.detect_for_video(image, timestamp)
                    bodies = [Body(points, self.width, self.height) for points in result.pose_landmarks]
                    with self.condition:
                        self.bodies, self.pose_time = bodies, captured
                    next_pose = time.monotonic() + 0.15
        except Exception as error:
            print(f"Gesture tracking stopped: {error}")
        finally:
            self.hand_detector.close()
            self.pose_detector.close()

    def stop(self):
        with self.condition:
            self.closed = True
            self.condition.notify_all()
        self.thread.join()


class VirtualCameraPublisher:
    """Send the newest completed frame at the camera's requested cadence."""

    def __init__(self, camera):
        self.camera = camera
        self.condition = threading.Condition()
        self.frame = None
        self.closed = False
        self.error = None
        self.thread = threading.Thread(target=self._run, name="virtual-camera", daemon=True)
        self.thread.start()

    def publish(self, frame):
        # The render loop does not modify a frame after publishing it.
        with self.condition:
            self.frame = frame
            self.condition.notify()

    def _run(self):
        try:
            while True:
                with self.condition:
                    self.condition.wait_for(lambda: self.closed or self.frame is not None)
                    if self.closed:
                        return
                    frame = self.frame
                self.camera.send(frame)
                self.camera.sleep_until_next_frame()
        except Exception as error:
            self.error = error

    def stop(self):
        with self.condition:
            self.closed = True
            self.condition.notify_all()
        self.thread.join()


def assign_track_ids(faces, person_state, next_id, now=None):
    """Keep tracks through brief detector dropouts and match each face once."""
    now = time.monotonic() if now is None else now
    for key in list(person_state):
        if now - person_state[key].get("last_seen", now) > 0.65:
            del person_state[key]
    pairs = []
    for i, face in enumerate(faces):
        for key, state in person_state.items():
            distance = dist(face.center, state["center"])
            if distance <= max(face.w * 1.25, 55):
                pairs.append((distance / max(face.w, 1), i, key))
    matches, used = {}, set()
    for _, i, key in sorted(pairs):
        if i not in matches and key not in used:
            matches[i] = key
            used.add(key)
    ids = []
    for i in range(len(faces)):
        if i in matches:
            ids.append(matches[i])
        else:
            ids.append(next_id)
            next_id += 1
    return ids, next_id


def associate_people(faces, hands, bodies):
    """Assign each detected hand/body to at most one nearest face."""
    result = []
    if not faces:
        return result
    hand_groups = [[] for _ in faces]
    body_groups = [[] for _ in faces]
    for hand in hands:
        index = min(range(len(faces)), key=lambda i: dist(hand.palm, faces[i].center))
        if dist(hand.palm, faces[index].center) < max(faces[index].w * 1.8, 75):
            hand_groups[index].append(hand)
    for body in bodies:
        center = body.shoulders.mean(axis=0)
        index = min(range(len(faces)), key=lambda i: dist(center, faces[i].center))
        if dist(center, faces[index].center) < faces[index].h * 2.8:
            body_groups[index].append(body)
    for i in range(len(faces)):
        nearest_body = min(body_groups[i], key=lambda item: dist(item.shoulders.mean(axis=0), faces[i].center)) \
            if body_groups[i] else None
        result.append((hand_groups[i], nearest_body))
    return result



def tongue_score(frame, face, hands, jaw_ready):
    """Fraction of the mouth opening that reads pink: saturated and lit, unlike teeth or throat."""
    if not jaw_ready:
        return 0.0
    if any(dist(h.palm, face.mouth) < 0.7 * face.w for h in hands):
        return 0.0
    poly = face.pts[INNER_LIPS].astype(np.int32)
    x0, y0 = poly.min(0)
    x1, y1 = poly.max(0)
    if x1 - x0 < 8 or y1 - y0 < 8:
        return 0.0
    x0, y0 = max(x0, 0), max(y0, 0)
    roi = frame[y0:y1 + 1, x0:x1 + 1]
    if roi.size == 0:
        return 0.0
    mask = np.zeros(roi.shape[:2], np.uint8)
    cv2.fillPoly(mask, [poly - [x0, y0]], 255)
    k = max(3, int(0.15 * (y1 - y0)))
    mask = cv2.erode(mask, np.ones((k, k), np.uint8))
    n = int(np.count_nonzero(mask))
    if n < 40:
        return 0.0
    h, s, v = cv2.split(cv2.cvtColor(roi, cv2.COLOR_BGR2HSV))
    pink = ((h < 12) | (h > 160)) & (s > 70) & (v > 110)
    return float(np.count_nonzero(pink & (mask > 0)) / n)


class Motion:
    """Noise-resistant, face-normalized motion cues with one-frame gesture events."""

    def __init__(self):
        self.prev, self.energy, self.fw = [], 0.0, 200.0
        self.prev_face = None
        self.face_sample_time = None
        self.prev_body = None
        self.prev_clap_distance = None
        self.nod = self.shake = self.shrug = self.clap = False

    def update(self, hands, face, body=None, now=None):
        if face is not None:
            self.fw = max(face.w, 1.0)
        cur = [h.palm for h in hands]
        speed = 0.0
        if cur and self.prev:
            # Match hands one-to-one; independent nearest-neighbour matching can
            # count one old hand twice and exaggerate motion.
            if len(cur) >= 2 and len(self.prev) >= 2:
                direct = dist(cur[0], self.prev[0]) + dist(cur[1], self.prev[1])
                crossed = dist(cur[0], self.prev[1]) + dist(cur[1], self.prev[0])
                moved = [dist(cur[i], self.prev[i if direct <= crossed else 1 - i])
                         for i in range(2)]
            else:
                moved = [min(dist(c, p) for p in self.prev) for c in cur]
            moved = [value for value in moved if value < self.fw]
            if moved:
                speed = max(moved) / self.fw
        self.energy = 0.72 * self.energy + 0.28 * speed
        self.nod = self.shake = self.shrug = self.clap = False
        sample_due = now is None or self.face_sample_time is None or now - self.face_sample_time >= 0.08
        if face is not None and self.prev_face is not None and sample_due:
            dx = (face.center[0] - self.prev_face[0]) / self.fw
            dy = (face.center[1] - self.prev_face[1]) / self.fw
            # Raise the dead-zone to avoid camera/landmark jitter being read as
            # deliberate head movement. Dominant-axis check rejects diagonals.
            self.nod = abs(dy) > 0.055 and abs(dy) > abs(dx) * 1.35
            self.shake = abs(dx) > 0.060 and abs(dx) > abs(dy) * 1.35
        if face is not None and sample_due:
            self.prev_face = face.center
            self.face_sample_time = now
        if body is not None and body.seen and face is not None:
            shoulders_y = float(body.shoulders[:, 1].mean())
            relative = (face.center[1] - shoulders_y) / self.fw
            if self.prev_body is not None:
                # A shrug raises the shoulders relative to the face. Absolute
                # change also classified leaning/slouching as a shrug.
                self.shrug = relative - self.prev_body > 0.055
            self.prev_body = relative
        if len(cur) >= 2:
            current_distance = dist(cur[0], cur[1])
            # A clap is a closing movement, not simply two hands resting close.
            self.clap = (current_distance < 0.38 * self.fw
                         and self.prev_clap_distance is not None
                         and self.prev_clap_distance - current_distance > 0.025 * self.fw)
            self.prev_clap_distance = current_distance
        else:
            self.prev_clap_distance = None
        self.prev = cur
        return self.energy


def measure(face, base):
    """Every expression channel, raw and in sigma above your own neutral."""
    zpair = lambda n: (base.z(n + "Left", face.b(n + "Left")) + base.z(n + "Right", face.b(n + "Right"))) / 2
    pair = lambda n: (face.b(n + "Left") + face.b(n + "Right")) / 2
    m = {
        "jaw": face.b("jawOpen"), "z_jaw": base.z("jawOpen", face.b("jawOpen")),
        "sneer": pair("noseSneer"), "z_sneer": zpair("noseSneer"),
        "z_brow": zpair("browDown"), "z_frown": zpair("mouthFrown"), "z_lip": zpair("mouthUpperUp"),
        "squint": max(pair("eyeSquint"), pair("eyeBlink")),
        "z_squint": max(zpair("eyeSquint"), zpair("eyeBlink")),
        "turn": abs(face.turn_signed - base.neutral_turn),
        "yaw_deg": abs(face.pose_angles[0]) if getattr(face, "pose_angles", None) is not None else -1.0,
        "side_gaze": max(min(face.b("eyeLookInLeft"), face.b("eyeLookOutRight")),
                         min(face.b("eyeLookOutLeft"), face.b("eyeLookInRight"))),
        "smile": pair("mouthSmile"),
        "pucker": face.b("mouthPucker"),
        "eyes_wide": pair("eyeWide"),
        "brow_up": face.b("browInnerUp"),
        "wink": abs(face.b("eyeBlinkLeft") - face.b("eyeBlinkRight")),
        "blink_left": face.b("eyeBlinkLeft"), "blink_right": face.b("eyeBlinkRight"),
        "smile_left": face.b("mouthSmileLeft"), "smile_right": face.b("mouthSmileRight"),
        "frown": pair("mouthFrown"), "cheek_puff": face.b("cheekPuff"),
        "brow_imbalance": abs(face.b("browDownLeft") - face.b("browDownRight")),
        "mouth_side": max(face.b("mouthLeft"), face.b("mouthRight")),
        "look_up": getattr(face, "look_up", 0.0),
        "mouth_ratio": getattr(face, "mouth_ratio", 0.0),
    }
    cap = lambda v: min(v, Z_CAP)
    m["z_disgust"] = 2 * cap(m["z_sneer"]) + cap(m["z_brow"]) + cap(m["z_frown"]) + cap(m["z_lip"])
    return m


def over(key, m, zkey, rawkey):
    """Sigma above your neutral AND a raw floor, so a tiny sigma can't become a hair trigger."""
    return m[zkey] >= Z[key] and m[rawkey] >= FLOOR[key]


def is_facepalm(hand, face):
    """True only when a palm is actually over the central face, not raised overhead."""
    return (
        abs(hand.palm[0] - face.nose[0]) < 0.55 * face.w
        and face.top[1] - 0.05 * face.h <= hand.palm[1] <= face.chin[1] + 0.10 * face.h
        and dist(hand.palm, face.center) < 0.70 * face.w
    )


def decide(face, hands, body, tongue, gesture, m):
    """Return (pose or None, debug dict)."""
    d = {"hands": len(hands)}
    if face is None:
        gone = not hands and (body is None or not body.seen)
        return ("spin" if gone else None), d

    fw = face.w
    near = lambda a, b, k: dist(a, b) < k * fw
    elbows_up = bool(body and body.elbows_up)
    d.update(m, gesture=gesture, tongue=tongue, elbows_up=elbows_up)
    jaw, smile = m.get("jaw", 0.0), m.get("smile", 0.0)
    # A sustained, wide opening takes priority over nearby fingers and
    # surprise. The gate below requires it to persist before showing art.
    ratio = m.get("mouth_ratio", 0.0)
    if (jaw > 0.52 and smile < 0.30 and m.get("brow_up", 0.0) < 0.55
            and (ratio >= 0.72 or (ratio >= 0.50 and m.get("eyes_wide", 0.0) < 0.22))):
        return "yawn", d
    # Shock is the direct first-frame match; reserve crashing_out for the
    # stronger two-hands-on-head gesture below.
    if (m.get("eyes_wide", 0.0) > 0.30 and m.get("jaw", 0.0) > 0.18
            and m.get("smile", 0.0) < 0.45 and m.get("frown", 0.0) < 0.25):
        return "shocked", d
    screaming = over("scream_jaw", m, "z_jaw", "jaw")

    if len(hands) >= 2:
        a, b = hands[0], hands[1]
        for top, under in ((a, b), (b, a)):
            if top.horizontal and under.vertical and top.palm[1] < under.palm[1] \
                    and near(under.middle, top.palm, 0.6):
                return "time_out", d
        if near(a.index, b.index, 0.3) and near(a.thumb, b.thumb, 0.3) \
                and (a.index[1] + b.index[1]) < (a.thumb[1] + b.thumb[1]):
            return "heart", d
        if (a.open and b.open and near(a.palm, face.mouth, 0.55)
                and near(b.palm, face.mouth, 0.55) and not near(a.palm, b.palm, 0.15)):
            return "cover_nose", d
        on_head = lambda h: (h.palm[1] < face.eye_y and abs(h.palm[0] - face.nose[0]) < 1.1 * fw
                             and h.palm[1] > face.top[1] - 0.8 * face.h)
        if on_head(a) and on_head(b) and screaming:
            return "crashing_out", d

    near_head = lambda h: abs(h.palm[0] - face.nose[0]) < 1.3 * fw and h.palm[1] < face.eye_y + 0.3 * face.h
    if hands and elbows_up and all(near_head(h) for h in hands):
        return ("crashing_out" if screaming else "dance"), d
    if elbows_up:
        return "arms_up", d

    for h in hands:
        if near(h.thumb, face.nose, 0.35) and near(h.index, face.nose, 0.35) and near(h.thumb, h.index, 0.3):
            return "nose_closed", d
        if (h.pointing and jaw < 0.32 and (smile > 0.35 or m.get("pucker", 0.0) > 0.45)
                and near(h.index, face.mouth, 0.18) and not near(h.palm, face.mouth, 0.35)):
            return "flirty", d
        if h.open and h.palm[1] < face.nose[1] and abs(h.palm[0] - face.nose[0]) > 0.8 * fw:
            return "hand_up", d

    # Distinguish mixed expressions before their broader components.
    if (m.get("smile", 0.0) > 0.55 and m.get("eyes_wide", 0.0) > 0.25
            and 0.15 < m.get("jaw", 0.0) < 0.50):
        return "delighted", d
    if (m.get("brow_up", 0.0) > 0.55 and m.get("frown", 0.0) > 0.25
            and m.get("eyes_wide", 0.0) > 0.14):
        return "worried", d
    if (m.get("brow_imbalance", 0.0) > 0.45 and m.get("squint", 0.0) > 0.30
            and m.get("jaw", 0.0) < 0.20):
        return "annoyed", d
    # Combine independent cues before falling back to broad expression matches.
    left, right = m.get("smile_left", smile), m.get("smile_right", smile)
    if m.get("cheek_puff", 0.0) > 0.48 and jaw < 0.22:
        return "cheek_puff", d
    if m.get("mouth_side", 0.0) > 0.55 and jaw > 0.18:
        return "silly", d
    if m.get("look_up", 0.0) > 0.60 and jaw < 0.20:
        return "eye_roll", d
    if abs(left - right) > 0.35 and max(left, right) > 0.45 and jaw < 0.20:
        return "smirk", d
    if m.get("pucker", 0.0) > 0.28 and m.get("frown", 0.0) > 0.30 and jaw < 0.20:
        return "pout", d
    if (m.get("wink", 0.0) > 0.48
            and min(m.get("blink_left", 0.0), m.get("blink_right", 0.0)) < 0.30
            and max(m.get("blink_left", 0.0), m.get("blink_right", 0.0)) > 0.55):
        return "wink", d
    if smile > 0.78 and jaw < 0.18:
        return "grin", d
    if smile > 0.68 or (smile > 0.52 and jaw > 0.20):
        return "laughing", d
    if m.get("brow_up", 0.0) > 0.48 and m.get("z_frown", 0.0) > 1.0:
        return "crying", d
    if m.get("brow_up", 0.0) > 0.42 and m.get("eyes_wide", 0.0) > 0.22:
        return "confused", d
    if m.get("z_brow", 0.0) > 3.2 and m.get("jaw", 0.0) < 0.18:
        return "angry", d
    if tongue > T["tongue"]:
        return "tongue_out", d
    if over("jaw_open", m, "z_jaw", "jaw"):
        return "open_mouth", d
    if over("sneer", m, "z_sneer", "sneer") or m["z_disgust"] >= Z["disgust"]:
        return "disgusted", d
    # Do not map generic hand motion to "talking_to_wall": waving, thumbs-up,
    # adjusting hair, and moving into frame all raised Motion.energy and caused
    # the brick-wall meme in the supplied recording. Require a clear sideways
    # index-point gesture instead.
    for hand in hands:
        dx = float(hand.index[0] - hand.palm[0])
        dy = float(hand.index[1] - hand.palm[1])
        points_away = (hand.index[0] - face.nose[0]) * dx > 0
        if hand.pointing and abs(dx) > 0.45 * fw and abs(dy) < 0.35 * fw and points_away:
            return "talking_to_wall", d
    yaw = m.get("yaw_deg", -1.0)
    turned = yaw >= 17 if yaw >= 0 else m["turn"] > T["head_turn"]
    side_glance = yaw >= 10 and m.get("side_gaze", 0) >= 0.60
    if (turned and over("squint", m, "z_squint", "squint")) or side_glance:
        return "suspicious", d
    return None, d


def match_face_confidences(faces, detections, width, height):
    """Attach the nearest overlapping FaceDetector score to each FaceLandmarker face."""
    boxes = []
    for detection in detections:
        box = detection.bounding_box
        x0, y0 = float(box.origin_x), float(box.origin_y)
        x1, y1 = x0 + float(box.width), y0 + float(box.height)
        score = float(detection.categories[0].score) if detection.categories else None
        boxes.append(((x0, y0, x1, y1), score))
    for face in faces:
        fx0, fy0, fx1, fy1 = face.box
        best_iou, best_score = 0.0, None
        for (dx0, dy0, dx1, dy1), score in boxes:
            ix0, iy0 = max(fx0, dx0), max(fy0, dy0)
            ix1, iy1 = min(fx1, dx1), min(fy1, dy1)
            intersection = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
            face_area = max(0.0, fx1 - fx0) * max(0.0, fy1 - fy0)
            det_area = max(0.0, dx1 - dx0) * max(0.0, dy1 - dy0)
            union = face_area + det_area - intersection
            iou = intersection / union if union > 0 else 0.0
            if iou > best_iou:
                best_iou, best_score = iou, score
        face.detection_confidence = best_score if best_iou >= 0.03 else None
    return sum(1 for _, score in boxes if score is not None)


def draw_untracked_detections(img, detections, faces):
    """Show detector-only boxes when the landmark stage failed to produce a face."""
    tracked_boxes = [face.box for face in faces]
    for detection in detections:
        box = detection.bounding_box
        x0, y0 = int(box.origin_x), int(box.origin_y)
        x1, y1 = x0 + int(box.width), y0 + int(box.height)
        overlaps = False
        for fx0, fy0, fx1, fy1 in tracked_boxes:
            ix0, iy0 = max(x0, fx0), max(y0, fy0)
            ix1, iy1 = min(x1, fx1), min(y1, fy1)
            intersection = max(0, ix1 - ix0) * max(0, iy1 - iy0)
            area = max(1, (x1 - x0) * (y1 - y0))
            if intersection / area >= 0.03:
                overlaps = True
                break
        if not overlaps:
            score = float(detection.categories[0].score) if detection.categories else 0.0
            cv2.rectangle(img, (x0, y0), (x1, y1), (0, 120, 255), 2)
            cv2.putText(img, f"DETECTOR ONLY {score * 100:.0f}% | landmarks missed",
                        (max(4, x0), max(18, y0 - 7)), cv2.FONT_HERSHEY_SIMPLEX,
                        0.45, (0, 120, 255), 1, cv2.LINE_AA)


def draw_hud(img, shown, raw, d, face, hands, body, base, person_id, face_count,
             detector_count=0):
    """Draw per-person tracking diagnostics on the local preview only."""
    if face:
        x0, y0, x1, y1 = face.box
        confidence = getattr(face, "detection_confidence", None)
        colour = (60, 220, 80) if shown else (0, 190, 255)
        cv2.rectangle(img, (x0, y0), (x1, y1), colour, 2)
        selected = shown or "waiting"
        candidate = raw or "none"
        confidence_label = f"{confidence * 100:.0f}%" if confidence is not None else "n/a"
        label = f"ID {person_id} | det: {confidence_label} | meme: {selected} | raw: {candidate}"
        font = cv2.FONT_HERSHEY_SIMPLEX
        scale, thickness = 0.48, 1
        (tw, th), baseline = cv2.getTextSize(label, font, scale, thickness)
        label_y = max(th + 8, y0 - 8)
        cv2.rectangle(img, (max(0, x0), label_y - th - 6),
                      (min(img.shape[1] - 1, x0 + tw + 10), label_y + baseline),
                      (24, 24, 24), -1)
        cv2.putText(img, label, (max(4, x0 + 5), label_y),
                    font, scale, (255, 255, 255), thickness, cv2.LINE_AA)
    for h in hands:
        cv2.circle(img, (int(h.palm[0]), int(h.palm[1])), 5, (0, 200, 255), -1)
    if body and body.seen:
        for pt in np.vstack([body.shoulders, body.elbows]):
            cv2.circle(img, (int(pt[0]), int(pt[1])), 5, (255, 120, 0), -1)
    panel = f"SCREENFILTER DEBUG  detector: {detector_count}  |  landmarks: {face_count}/8  |  D: hide overlay"
    font = cv2.FONT_HERSHEY_SIMPLEX
    (tw, th), baseline = cv2.getTextSize(panel, font, 0.58, 2)
    cv2.rectangle(img, (6, 6), (min(img.shape[1] - 1, tw + 18), th + baseline + 16), (18, 18, 18), -1)
    cv2.putText(img, panel, (12, th + 10), font, 0.58, (255, 255, 255), 2, cv2.LINE_AA)
    if base.generic:
        cv2.putText(img, "Calibration: generic baseline", (12, th + 34), font, 0.45, (0, 165, 255), 1, cv2.LINE_AA)


def main():
    cv2.setNumThreads(1)
    ap = argparse.ArgumentParser()
    ap.add_argument("--camera", type=int, default=0, help="webcam index (try 1 if 0 is your iPhone)")
    ap.add_argument("--expression-model", choices=("human", "emotieff"), default="human",
                    help="select the local per-face expression model")
    ap.add_argument("--calibrate", action="store_true", help="learn your neutral face, save it, and exit")
    ap.add_argument("--no-calibration", action="store_true", help="ignore calibration.json; use the generic baseline")
    ap.add_argument("--no-vcam", action="store_true", help="preview only; don't start the virtual camera")
    ap.add_argument("--require-vcam", action="store_true", help="exit if the virtual camera cannot start")
    ap.add_argument("--status-file", help="write desktop controller status as JSON")
    ap.add_argument("--skip-check", action="store_true", help="skip the MediaPipe startup check")
    ap.add_argument("--size", default="1280x720", help="capture size, e.g. 1280x720 or 640x480 (lower = faster)")
    ap.add_argument("--no-flip", action="store_true", help="don't mirror the image")
    args = ap.parse_args()

    def report_status(state, message):
        if args.status_file:
            try:
                temporary = args.status_file + ".tmp"
                with open(temporary, "w", encoding="utf-8") as status:
                    json.dump({"state": state, "message": message}, status)
                os.replace(temporary, args.status_file)
            except OSError:
                pass

    report_status("starting", "Opening camera and loading models.")

    calib_path = os.path.join(USER_DATA_DIR, CALIB_FILE)
    base = Baseline() if args.no_calibration else Baseline.load(calib_path)
    if base.generic and not args.calibrate and not args.no_calibration:
        print("Using default expression settings. Calibration is optional.")

    model_paths = ensure_models()
    if not args.skip_check:
        preflight(model_paths["face_landmarker.task"])

    cap = cv2.VideoCapture(args.camera)
    if cap.isOpened():
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    if cap.isOpened() and "x" in args.size:
        w, h = args.size.lower().split("x")
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, int(w))
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, int(h))
    ok, frame = False, None
    if cap.isOpened():
        for _ in range(5):
            ok, frame = cap.read()
            if not ok:
                break
    if not ok:
        report_status("error", f"Could not read camera {args.camera}. Check camera permissions or choose another input camera.")
        cap.release()
        sys.exit(f"Could not read from camera {args.camera}.\n"
                 "  - try --camera 1\n"
                 "  - System Settings > Privacy & Security > Camera: allow your terminal app, then re-run")
    H, W = frame.shape[:2]
    print(f"Camera {args.camera}: {W}x{H}")

    clock = Clock()
    window = "it's giving v2  (q quit, d HUD, c recalibrate, 1-9 0 - = [ ] test)"

    if args.calibrate:
        face_det = vision.FaceLandmarker.create_from_options(vision.FaceLandmarkerOptions(
            base_options=mp_tasks.BaseOptions(model_asset_path=model_paths["face_landmarker.task"]),
            running_mode=vision.RunningMode.VIDEO, num_faces=8, output_face_blendshapes=True))
        try:
            new = run_calibration(cap, face_det, clock, args, W, H, window)
        finally:
            face_det.close()
            cap.release()
            cv2.destroyAllWindows()
        if new is None:
            sys.exit(1)
        new.save(calib_path)
        print(f"Saved {CALIB_FILE}. Now run:  python {os.path.basename(__file__)}")
        return

    print("Generating reaction memes:")
    assets, variants = load_meme_assets()

    vcam = None
    if not args.no_vcam:
        try:
            import pyvirtualcam
            vcam = pyvirtualcam.Camera(
                width=W, height=H, fps=30, fmt=pyvirtualcam.PixelFormat.BGR,
                device="OBS Virtual Camera", backend="obs")
            print(f"Virtual camera: '{vcam.device}' (backend: {vcam.backend})  <- pick OBS Virtual Camera in Zoom / Meet")
        except Exception as e:
            print(f"Virtual camera unavailable ({e}).")
            if args.require_vcam:
                missing = "device not found" in str(e).lower() or "not installed" in str(e).lower()
                if missing:
                    report_status("error", "OBS Virtual Camera is unavailable. Install OBS Studio and close OBS before retrying.")
                else:
                    report_status("error", "OBS Virtual Camera could not start. Close OBS Studio and other ScreenFilter instances, then retry.")
                cap.release()
                sys.exit(1)
            print("Continuing with local preview only.")

    face_det, score_face_det, hand_det, pose_det = build_detectors(model_paths)
    gestures = GestureTracker(hand_det, pose_det, W, H)
    expressions = None
    try:
        if args.expression_model == "emotieff":
            expressions = ExpressionTracker(model_paths["emotieff_mbf_va_mtl.onnx"], model_kind="emotieff")
        else:
            expressions = ExpressionTracker(os.path.join(HERE, "models", "human_emotion.onnx"))
    except Exception as error:
        print(f"Expression model unavailable; using landmarks: {error}")
    publisher = VirtualCameraPublisher(vcam) if vcam else None
    report_status("live", "OBS Virtual Camera is publishing." if vcam else "Preview only. No virtual camera output.")
    person_state = {}
    next_person_id = 0
    show_hud = False
    forced, forced_until = None, 0.0
    sm_center, sm_h = np.array([W / 2, H / 2], np.float32), H * 0.45
    print("Running. Focus the preview window: q quit, d HUD, c recalibrate, 1-9 0 - = [ ] test a pose")

    try:
        while True:
            if publisher and publisher.error:
                report_status("error", f"Virtual camera output stopped: {publisher.error}")
                break
            ok, frame = cap.read()
            if not ok:
                print("Camera stopped returning frames.")
                break
            if frame.shape[0] != H or frame.shape[1] != W:
                frame = cv2.resize(frame, (W, H))
            if not args.no_flip:
                frame = cv2.flip(frame, 1)
            frame = enhance_camera_frame(frame)

            ts = clock.next()
            mp_img = inference_image(frame)
            fr = face_det.detect_for_video(mp_img, ts)
            faces = [
                Face(landmarks, fr.face_blendshapes[i] if i < len(fr.face_blendshapes) else None, W, H,
                     fr.facial_transformation_matrixes[i] if i < len(fr.facial_transformation_matrixes) else None)
                for i, landmarks in enumerate(fr.face_landmarks)
            ]
            detector_count = 0
            score_result = None
            if show_hud:
                # Detector boxes are in input pixels, so use the full-sized image for the HUD.
                hud_img = mp.Image(image_format=mp.ImageFormat.SRGB,
                                   data=cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
                score_result = score_face_det.detect_for_video(hud_img, ts)
                detector_count = match_face_confidences(faces, score_result.detections, W, H)
            # Stable left-to-right ordering keeps each person's state independent in a frame.
            faces.sort(key=lambda item: item.center[0])
            if faces:
                gestures.submit(mp_img, ts)
                all_hands, all_bodies = gestures.results()
            else:
                all_hands, all_bodies = [], []
            now = time.monotonic()
            face_ids, next_person_id = assign_track_ids(faces, person_state, next_person_id, now)
            people = associate_people(faces, all_hands, all_bodies)
            if expressions:
                expressions.submit(frame, face_ids, faces)
            expression_scores = expressions.results() if expressions else {}
            shown_items = []
            for person_id, face, (hands, body) in zip(face_ids, faces, people):
                # The association list is frame-ordered; persistent track IDs are
                # dictionary keys and must never be used as list indexes.

                state = person_state.get(person_id)
                if state is None:
                    state = person_state[person_id] = {
                        "motion": Motion(), "shown": None, "hold_until": 0.0,
                        "gate": ReactionGate(), "latch": OverlayLatch(), "variants": VariantSelector(),
                        "smoother": CueSmoother(),
                        "personal_base": PersonalBaseline(base), "shown_since": now,
                        "center": face.center,
                    }
                gap = now - state.get("last_seen", now)
                if gap > 0.2:
                    state["gate"] = ReactionGate()
                    state["smoother"] = CueSmoother()
                if gap > HOLD_SECONDS:
                    state["latch"] = OverlayLatch()
                    state["shown"] = None
                state["center"], state["last_seen"] = face.center, now
                m = state["smoother"].update(measure(face, state["personal_base"]), now)
                tongue = tongue_score(frame, face, hands, over("tongue_jaw", m, "z_jaw", "jaw"))
                gesture = state["motion"].update(hands, face, body, now)
                motion = state["motion"]
                if motion.clap:
                    raw = "clapping"
                    dbg = {"hands": len(hands), **m, "gesture": gesture}
                elif motion.nod:
                    raw = "head_nod"
                    dbg = {"hands": len(hands), **m, "gesture": gesture}
                elif motion.shake:
                    raw = "head_shake"
                    dbg = {"hands": len(hands), **m, "gesture": gesture}
                elif motion.shrug:
                    raw = "shrug"
                    dbg = {"hands": len(hands), **m, "gesture": gesture}
                elif any(is_facepalm(h, face) for h in hands):
                    # A hand merely raised above the forehead is not a facepalm.
                    # Require the palm to occupy the central face area.
                    raw = "facepalm"
                    dbg = {"hands": len(hands), **m, "gesture": gesture}
                else:
                    raw, dbg = decide(face, hands, body, tongue, gesture, m)
                    raw = fuse_expression(raw, m, expression_scores.get(person_id))

                # Never attempt to render an unavailable reaction.
                if raw not in assets:
                    raw = None
                state["personal_base"].observe(face, expression_scores.get(person_id), raw, now)
                confirmed = state["gate"].update(raw, now, reaction_confidence(raw, expression_scores.get(person_id)))
                if forced and now < forced_until:
                    raw = confirmed = forced
                fired = state["latch"].update(raw, confirmed, now)
                if fired != state["shown"]:
                    state["shown_since"] = now
                    if fired:
                        choices = [assets[fired]] + variants.get(fired, [])
                        state["active_asset"] = state["variants"].select(fired, choices, now)
                    state["shown"] = fired
                if not fired:
                    state.pop("render_geometry", None)
                    state.pop("render_time", None)

                if state["shown"]:
                    state["variants"].touch(state["shown"], now)
                    asset = state.get("active_asset", assets[state["shown"]])
                    idx = asset.frame_at(int((now - state["shown_since"]) * 1000))
                    # Quantization avoids resizing again for every landmark jitter.
                    sprite = asset.scaled(idx, max(16, round(face.h * 1.30 / 16) * 16))
                    render_face = smooth_face_geometry(face, state, now)
                    state["last_geometry"] = render_face
                    replace_face(frame, sprite, render_face, scale=1.24)
                shown_items.append((person_id, state["shown"], raw, dbg, face, hands, body))

            # Bridge a brief landmark dropout without painting over another face.
            for missing_id, state in person_state.items():
                if missing_id in face_ids or not state.get("shown"):
                    continue
                geometry = state.get("last_geometry")
                if not geometry or now - state.get("last_seen", 0) > 0.10:
                    continue
                if any(dist(geometry.center, f.center) < max(geometry.w * 0.8, 50) for f in faces):
                    continue
                asset = state["active_asset"]
                idx = asset.frame_at(int((now - state["shown_since"]) * 1000))
                sprite = asset.scaled(idx, max(16, round(geometry.h * 1.30 / 16) * 16))
                replace_face(frame, sprite, geometry, scale=1.24)

            if show_hud:
                preview = frame.copy()
                face_count = len(shown_items)
                draw_untracked_detections(preview, score_result.detections, faces)
                for person_id, shown, raw, dbg, face, hands, body in shown_items:
                    draw_hud(preview, shown, raw, dbg, face, hands, body, base,
                             person_id, face_count, detector_count)
                if not shown_items:
                    message = (f"SCREENFILTER DEBUG  detector: {detector_count}  |  landmarks: 0/8"
                               if detector_count else
                               "SCREENFILTER DEBUG  detector: 0  |  landmarks: 0/8  |  no face found")
                    cv2.putText(preview, message, (12, 28), cv2.FONT_HERSHEY_SIMPLEX,
                                0.58, (0, 0, 255), 2, cv2.LINE_AA)
            else:
                preview = frame

            # OBS receives only the clean processed camera frame. Diagnostic
            # landmarks/dots are drawn on a separate preview copy, never output.
            if publisher:
                publisher.publish(frame)

            cv2.imshow(window, preview)
            key = cv2.waitKey(1) & 0xFF
            if key == ord("q"):
                break
            # Closing the OpenCV preview with its title-bar X exits the engine too.
            try:
                if cv2.getWindowProperty(window, cv2.WND_PROP_VISIBLE) < 1:
                    break
            except cv2.error:
                break
            if key == ord("d"):
                show_hud = not show_hud
            elif key == ord("c"):
                new = run_calibration(cap, face_det, clock, args, W, H, window)
                if new is not None:
                    base = new
                    base.save(calib_path)
                    print(f"Saved {CALIB_FILE}.")
                person_state.clear()
            elif 0 < key < 256 and chr(key) in TEST_KEYS:
                forced, forced_until = POSES[TEST_KEYS.index(chr(key))], now + 2.0
    finally:
        if publisher:
            publisher.stop()
        gestures.stop()
        if expressions:
            expressions.stop()
        cap.release()
        face_det.close()
        score_face_det.close()
        if vcam:
            vcam.close()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
