"""Start the camera engine with diagnostics even in a windowed executable."""
import json
import os
import sys
import traceback
from pathlib import Path


def argument(name):
    try:
        return sys.argv[sys.argv.index(name) + 1]
    except (ValueError, IndexError):
        return None


def write_status(path, state, message):
    if not path:
        return
    try:
        temporary = path + ".tmp"
        Path(temporary).write_text(json.dumps({"state": state, "message": message}), encoding="utf-8")
        os.replace(temporary, path)
    except OSError:
        pass


def self_test():
    import cv2
    import numpy as np
    import mediapipe as mp
    import its_giving_v2 as engine

    paths = engine.ensure_models()
    detectors = engine.build_detectors(paths)
    try:
        image = mp.Image(image_format=mp.ImageFormat.SRGB, data=np.zeros((240, 320, 3), np.uint8))
        for detector in detectors:
            detector.detect_for_video(image, 1)
        from expression_tracker import ExpressionTracker, emotieff_probabilities
        human_net = cv2.dnn.readNetFromONNX(os.path.join(engine.HERE, "models", "human_emotion.onnx"))
        human_net.setInput(np.zeros((1, 1, 64, 64), np.float32))
        if not np.isfinite(human_net.forward()).all():
            raise RuntimeError("Human expression model returned invalid values")
        emotieff_path = paths["emotieff_mbf_va_mtl.onnx"]
        emotieff_net = cv2.dnn.readNetFromONNX(emotieff_path)
        emotieff_net.setInput(np.zeros((1, 3, 112, 112), np.float32))
        emotieff_scores = emotieff_probabilities(emotieff_net.forward())
        if set(emotieff_scores) != {"angry", "disgust", "fear", "happy", "sad", "surprise", "neutral"}:
            raise RuntimeError("EmotiEffLib expression model returned invalid labels")
        tracker = ExpressionTracker(emotieff_path, model_kind="emotieff")
        tracker.stop()
        for pose in engine.POSES:
            engine.load_asset(pose)
    finally:
        for detector in detectors:
            detector.close()


def main():
    status = argument("--status-file")
    log_path = argument("--engine-log")
    if log_path:
        index = sys.argv.index("--engine-log")
        del sys.argv[index:index + 2]
    if log_path or sys.stdout is None or sys.stderr is None:
        try:
            if log_path:
                Path(log_path).parent.mkdir(parents=True, exist_ok=True)
            stream = open(log_path or os.devnull, "w", encoding="utf-8", buffering=1)
        except OSError:
            stream = open(os.devnull, "w", encoding="utf-8")
        sys.stdout = sys.stderr = stream
    print("Starting ScreenFilter camera engine.", flush=True)
    try:
        if "--self-test" in sys.argv:
            self_test()
            write_status(status, "passed", "Camera models and reaction assets loaded successfully.")
            return 0
        import its_giving_v2
        its_giving_v2.main()
        return 0
    except Exception as error:
        traceback.print_exc()
        write_status(status, "error", f"Camera engine could not start: {error}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
