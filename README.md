# It's Giving

It's Giving tracks webcam expressions and overlays a matching meme reaction. The Python engine opens a live preview window and can publish processed frames to OBS Virtual Camera for use in meeting apps.

## Windows portable build

The Windows workflow builds a portable Electron desktop executable with the Python camera engine bundled inside. The distributable is a single `.exe`; users do not need to extract a ZIP or run an installer.

On successful builds to `main`, GitHub Actions publishes the `.exe` itself as a GitHub Release asset using the automatically provided `GITHUB_TOKEN`. No manually configured secrets, Vercel Blob store, or Vercel environment variables are required.

The ScreenFilter website's `/download` endpoint redirects directly to the latest `.exe` asset:

`https://github.com/DangerZone8/Meme/releases/latest/download/ItsGiving-Desktop-0.3.0-Windows.exe`

The Release exists as the binary-hosting mechanism, but users clicking the website's Download button are sent directly to the executable rather than to the Release page. GitHub Actions artifacts remain available separately for CI diagnostics.

## OBS Virtual Camera

1. Start video call output in ScreenFilter. If OBS Studio is missing, ScreenFilter offers to download the official installer and Windows requests administrator approval. Existing installations are reused.
2. Close OBS before starting It's Giving. The Python engine writes frames directly to the OBS Virtual Camera device through `pyvirtualcam`.
3. Start the meme camera from the desktop controller.
4. In Zoom, Google Meet, Teams, or Discord, select **OBS Virtual Camera** as the camera.
5. Do not also click **Start Virtual Camera** inside OBS while It's Giving is publishing to that same device.

The synthetic OBS CI test verifies that the backend opens and accepts frames. It does not prove that a physical webcam works, that a meeting app receives the stream, or that face tracking behaves correctly on a person's live camera. Those still require a real Windows webcam test.

## Local Python setup

Use Python 3.11 or 3.12:

```bash
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# macOS/Linux: source .venv/bin/activate
python -m pip install -r engine/requirements.txt
python its_giving_v2.py --calibrate
python its_giving_v2.py
```

The Windows CI build bundles the MediaPipe model files into the executable. For a local source run, the engine downloads missing model files on first launch.

## Desktop shell

See [desktop/README.md](desktop/README.md) for Electron development and packaging details.

## Reaction artwork

ScreenFilter includes 34 reaction types. Photo credits and licenses are listed in [assets/REACTION-CREDITS.md](assets/REACTION-CREDITS.md).

## Expression detection and reaction variants

The camera engine combines MediaPipe landmarks and gestures with the
[Human](https://github.com/vladmandic/human) Oarriaga expression model.
The expression model runs locally in a background worker about six times
per second. Its scores can refine broad reactions when the landmarks
agree. Specific gestures retain priority. If the model cannot load,
landmark detection continues.

The model is an ONNX conversion of Human revision
[d0c4c831](https://github.com/vladmandic/human/tree/d0c4c83155fd2325dbb4725ffcaf0ed0109f319c/models).
The conversion tool is in `tools/convert_human_emotion.py`. Supply the
upstream `emotion.json` and `emotion.bin` followed by the output path.
Conversion requires NumPy and ONNX. Runtime inference uses OpenCV.
The upstream licenses are in `models/HUMAN-LICENSE.txt` and
`models/OARRIAGA-LICENSE.txt`.

Several reactions now cycle through additional photographic variants
on successive activations. Cartoon reactions for covering the nose
were removed. Photo credits are in `assets/REACTION-CREDITS.md`.

Expression labels are estimates of visible facial cues. Accuracy varies
with lighting, pose, occlusion and the individual. The automated tests
check conversion and fusion behavior. Measuring real-world accuracy
requires labeled webcam footage.

## Troubleshooting camera startup

Use **Open engine log** in Camera control after a failed start. The log
is overwritten on each start. Check the final lines for the startup error.

ScreenFilter checks standard and registered OBS Studio locations before
offering setup. An existing installation is never replaced by the bundled
installer. For a portable or custom installation, choose **Use existing OBS**
and select its `bin/64bit/obs64.exe`. Close OBS and other camera tools before
starting video call output. If the installed virtual camera is unavailable,
check its installation in OBS or use the setup button to repair it where
the OBS installation provides a repair script.

### Automatic personal baseline

When no saved calibration is present, each tracked face can learn its own
resting blendshape values after a sustained, confidently neutral period.
Learning pauses during reactions and when the face turns away. Explicit
calibration remains available with `--calibrate`.

The expression worker samples up to about 12 times per second. The render
loop uses time-based cue smoothing and short confirmation windows. These
settings are intended to improve responsiveness. Accuracy and latency on
real calls depend on the webcam, lighting and hardware.

### Stable reaction display

The engine confirms expressions over time and holds the last confirmed
overlay through brief tracking dropouts. Yawns require a sustained wide
mouth opening. The finger-at-mouth reaction requires a nearby index finger
and a small smile or pucker. Original nose reactions are available again.
Animated artwork is resized and cached within a memory budget.

Automated regression tests cover the yawn/finger conflict, alternating
labels, track loss, stale gesture results, artwork mappings and animation
caching. Real webcam accuracy still depends on lighting, camera position
and the person using it.

### Head pose and temporal voting

The [Gesture Meme Cam](https://gesturememecam.vercel.app/) demo uses MediaPipe
landmarks and temporal voting. ScreenFilter uses its own time-weighted voting
window to tolerate brief landmark dropouts while rejecting alternating labels.
It also uses MediaPipe's facial transformation matrix and bilateral eye
direction to support side-glance detection, with a landmark fallback when
a transform is unavailable. The demo does not supply a validated accuracy
benchmark for this desktop camera pipeline.

### Optional EmotiEffLib expression model

The Windows build bundles EmotiEffLib's compact MobileFaceNet multitask ONNX
weights. Launch the engine with `--expression-model emotieff` to select it.
The default remains the Human expression model. Both model paths classify each
tracked face independently and preserve the existing gesture rules and meme
routing. The EmotiEffLib model predicts broad AffectNet expressions, so yawns,
winks, poses and other specific meme reactions still depend on landmark cues.

To measure personal accuracy, record consented clips for each person and label
each clip with the intended reaction. Keep different people and recording
sessions separated between tuning and evaluation. Compare both model choices
on those held-out clips before setting a default. Public expression datasets
and pretrained benchmarks do not establish 100% accuracy for a particular
webcam, person or set of meme gestures.
