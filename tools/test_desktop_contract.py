"""Static integration checks for the website, Electron shell, and engine contract."""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


class RepositoryContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.package = json.loads(read("desktop/package.json"))
        cls.web_package = json.loads(read("package.json"))
        cls.vercel = json.loads(read("vercel.json"))
        cls.engine_requirements = read("engine/requirements.txt")
        cls.main = read("desktop/main.cjs")
        cls.preload = read("desktop/preload.cjs")
        cls.renderer = read("desktop/renderer.js")
        cls.html = read("desktop/index.html")
        cls.website = read("index.html")
        cls.api = read("api/download.js")
        cls.workflow = read(".github/workflows/windows-app.yml")
        cls.help = read("README.md") + read("desktop/README.md")

    def test_packaged_files_and_engine_resource_are_declared(self):
        build = self.package["build"]
        self.assertEqual(self.package["main"], "main.cjs")
        self.assertTrue({"main.cjs", "preload.cjs", "index.html", "renderer.js"}.issubset(
            set(build["files"])
        ))
        self.assertIn(
            {"from": "resources/ItsGiving.exe", "to": "ItsGiving.exe"},
            build["extraResources"],
        )
        self.assertNotIn({"from": "resources/obs", "to": "obs"}, build["extraResources"])
        self.assertIn("dist:win", self.package["scripts"])
        self.assertIn("assets/**", build["files"])
        self.assertIn({"from": "../assets/REACTION-CREDITS.md", "to": "REACTION-CREDITS.md"},
                      build["extraResources"])

    def test_preload_renderer_and_main_share_the_same_ipc_contract(self):
        exposed_methods = {
            'start: options => ipcRenderer.invoke("engine:start", options)',
            'stop: () => ipcRenderer.invoke("engine:stop")',
            'status: () => ipcRenderer.invoke("engine:status")',
            'obsHelp: () => ipcRenderer.invoke("app:obs-help")',
            'installObs: () => ipcRenderer.invoke("app:install-obs")',
        }
        for declaration in exposed_methods:
            self.assertIn(declaration, self.preload)
        for channel in ("engine:start", "engine:stop", "engine:status", "app:obs-help", "app:install-obs"):
            self.assertIn(f'ipcMain.handle("{channel}"', self.main)
        for method in ("start", "stop", "status", "obsHelp", "installObs", "onState", "onLog"):
            self.assertIn(f"window.itsGiving.{method}", self.renderer)
        self.assertIn('ipcRenderer.on("app:state"', self.preload)
        self.assertIn('ipcRenderer.on("app:log"', self.preload)

    def test_controller_html_contains_every_renderer_target(self):
        ids = set(re.findall('id="([^"]+)"', self.html))
        self.assertTrue({"status", "camera", "size", "start", "stop", "obs", "logs",
                         "call-output", "output-status", "install-obs"}.issubset(ids))
        self.assertIn("ScreenFilter", self.html)
        self.assertIn("assets/screenfilter-mark.svg", self.html)
        self.assertIn("up to 8 faces", self.html)
        engine = read("its_giving_v2.py")
        self.assertIn("num_faces=8", engine)
        self.assertIn("num_hands=8", engine)
        self.assertIn("num_poses=8", engine)
        self.assertIn("class ReactionGate", engine)
        self.assertIn("def enhance_camera_frame(frame):", engine)
        self.assertIn("cv2.createCLAHE", engine)
        self.assertIn("for person_id, face, (hands, body) in zip(face_ids, faces, people):", engine)
        self.assertIn("getWindowProperty(window, cv2.WND_PROP_VISIBLE)", read("its_giving_v2.py"))
        self.assertIn('win.on("close", stopEngine)', self.main)

    def test_video_call_output_is_explicit_and_reports_failure(self):
        engine = read("its_giving_v2.py")
        self.assertIn('callOutput: $("call-output").checked', self.renderer)
        self.assertIn('callOutput ? "--require-vcam" : "--no-vcam"', self.main)
        self.assertIn('"--status-file"', self.main)
        self.assertIn('report_status("error", "OBS Virtual Camera is unavailable.', engine)
        self.assertIn('report_status("live",', engine)
        self.assertIn('role="switch" checked', self.html)

    def test_website_reaction_images_exist(self):
        for name in ("photo_shocked.jpg", "photo_eye_roll.jpg", "photo_delighted.jpg", "photo_confused.jpg", "photo_annoyed.jpg", "photo_worried.jpg"):
            self.assertIn(name, self.website)
            self.assertTrue((ROOT / "assets" / name).is_file())

    def test_obs_virtual_camera_receives_clean_frame_without_hud_dots(self):
        engine = read("its_giving_v2.py")
        send_at = engine.index("publisher.publish(frame)")
        preview_at = engine.index("cv2.imshow(window, preview)", send_at)
        hud_at = engine.index("draw_hud(preview")
        self.assertLess(hud_at, send_at)
        self.assertLess(send_at, preview_at)
        self.assertIn("self.camera.send(frame)", engine)
        self.assertIn("preview = frame.copy()", engine)
        self.assertIn("Diagnostic", engine)

    def test_obs_instructions_match_direct_backend_usage(self):
        text = (self.html + self.main + self.help).lower()
        self.assertIn("close obs before starting", text)
        self.assertIn("obs virtual camera", text)
        self.assertNotIn("open obs and start its virtual camera", text)
        self.assertNotIn("start obs virtual camera; choose", text)

    def test_website_download_route_uses_direct_public_exe(self):
        rewrites = self.vercel.get("rewrites", [])
        self.assertIn(
            {"source": "/download", "destination": "/api/download"},
            rewrites,
        )
        self.assertIn('href="/download"', self.website)
        self.assertEqual(self.web_package.get("type"), "module")
        self.assertIn("releases/latest/download/ItsGiving-Desktop-0.3.0-Windows.exe", self.api)
        self.assertNotIn("WINDOWS_APP_URL", self.api)
        self.assertNotIn("BLOB_READ_WRITE_TOKEN", self.workflow)
        self.assertNotIn("nightly.link/DangerZone8/Meme/workflows/windows-app/main/", self.api)
        self.assertIn("softprops/action-gh-release@v2", self.workflow)
        self.assertIn("GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}", self.workflow)
        self.assertIn("contents: write", self.workflow)
        self.assertIn("ItsGiving-Desktop-0.3.0-Windows.exe", self.workflow)
        self.assertIn('res.status(302).end()', self.api)

    def test_vercel_ignores_preview_deployments_but_builds_main(self):
        command = self.vercel.get("ignoreCommand", "")
        self.assertIn("VERCEL_GIT_COMMIT_REF", command)
        self.assertIn('= "main"', command)
        self.assertIn("then exit 1", command)
        self.assertIn("else exit 0", command)
        self.assertFalse((ROOT / "requirements.txt").exists())
        self.assertIn("mediapipe==0.10.21", self.engine_requirements)



if __name__ == "__main__":
    unittest.main()
