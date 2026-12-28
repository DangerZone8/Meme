# ScreenFilter desktop

Electron controls the Python webcam engine and OBS Virtual Camera output.

## Windows build

The Windows CI workflow builds the Python engine and packages it with Electron.
OBS Studio is installed separately. ScreenFilter checks standard and registered
locations, and users can select an existing installation with **Use existing OBS**.
Only when OBS is missing does ScreenFilter offer to download the official
installer. The download is checked against the pinned SHA-256 before Windows
requests administrator approval. Internet access is needed for this step.

For a local build, download the MediaPipe models as in the Windows workflow,
then build the engine from the repository root.

```powershell
pyinstaller --noconfirm --clean --onefile --windowed --name ItsGiving --collect-all mediapipe --collect-all cv2 --collect-all numpy --collect-all PIL --hidden-import pyvirtualcam --add-data "assets;assets" --add-data "models;models" engine_entry.py
New-Item -ItemType Directory -Force desktop/resources | Out-Null
Copy-Item dist/ItsGiving.exe desktop/resources/ItsGiving.exe -Force
Set-Location desktop
npm install
npm run dist:win
```

## Video calls

Close OBS and other camera tools. Enable **Video call output**, start the
camera, and select **OBS Virtual Camera** in your meeting app. ScreenFilter
publishes directly to that device. Do not start OBS's own Virtual Camera output
at the same time.

Use **Open engine log** after a failed start. The log is overwritten on the next
start. If OBS is installed but its virtual camera is unavailable, use
**Set up / repair OBS** to repair it when the installation provides a repair
script. An existing installation is never replaced by the installer.

CI exercises the packaged camera models and assets and sends synthetic frames
to OBS Virtual Camera. A physical webcam and meeting app still require a live
Windows test.

Camera use begins when the user presses Start. Tell meeting participants when
using effects. Photo attribution is available through **Reaction credits**.
