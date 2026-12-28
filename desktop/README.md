# It's Giving desktop shell

Electron provides the desktop controller. The Python/MediaPipe engine remains responsible for webcam capture, expression tracking, meme overlays, and virtual-camera frames.

## Windows build

The portable package includes the official OBS Studio installer and its license
notices. Run `./scripts/bundle_obs.ps1` from the repository root before
packaging locally. This downloads the pinned installer and verifies its SHA-256.
Starting video call output repairs the installed OBS virtual camera when its
setup script is available, or installs bundled OBS when it is absent. Windows
requests administrator approval. The camera is retried once after setup.
Use **Set up / repair OBS** to retry setup manually.
The installer adds OBS Studio to Windows with normal administrator consent.
The full OBS interface remains separate. ScreenFilter uses its registered
virtual camera directly.

The repository's **Windows portable app CI** workflow builds the Python engine first, copies it into `desktop/resources/ItsGiving.exe`, and packages the Electron app with electron-builder. The portable executable is emitted under `desktop/dist/` and uploaded as the `ItsGiving-Electron-Portable-Windows-v0.3.0` Actions artifact.

For a local build, first create the engine executable at the repository root:

```powershell
pyinstaller --noconfirm --clean --onefile --windowed --name ItsGiving --collect-all mediapipe --collect-all cv2 --collect-all numpy --collect-all PIL --hidden-import pyvirtualcam --add-data "assets;assets" --add-data "models;models" its_giving_v2.py
New-Item -ItemType Directory -Force desktop/resources | Out-Null
Copy-Item dist/ItsGiving.exe desktop/resources/ItsGiving.exe -Force
Set-Location desktop
npm install
npm run dist:win
```

The desktop shell launches the engine as a child process and terminates it when the app closes. The webcam preview remains the engine's OpenCV window.

## OBS Virtual Camera

The engine connects directly to `OBS Virtual Camera` using the OBS backend in `pyvirtualcam`. Use **Install OBS Studio** in Camera control to run the bundled official installer once, then **close OBS before starting ScreenFilter**. Enable **Video call output**, start the camera, and select **OBS Virtual Camera** in Zoom, Google Meet, Teams, or Discord. Do not also start OBS's own Virtual Camera output while the engine is using the device.

In Camera control, enable **Video call output** and press **Start camera**. The status shows when publishing starts or when the virtual camera is unavailable. Stop the camera before changing output mode. Turn the switch off for a local preview. Each calling app must support virtual cameras and must be configured to use OBS Virtual Camera in its own settings.

The CI smoke test opens that backend and sends synthetic frames. It does not test a physical webcam or verify reception inside a meeting app. Those require a live Windows test.

Camera use is opt-in: users press Start, can stop the engine, and should tell meeting participants when using effects.

Reaction photo attribution is available through the desktop app's **Reaction credits** button.
