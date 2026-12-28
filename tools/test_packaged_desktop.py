"""Verify the packaged Electron window loads and exits."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def main():
    with tempfile.TemporaryDirectory() as directory:
        result_file = Path(directory) / "startup.json"
        profile = Path(directory) / "profile"
        profile.mkdir()
        env = {**os.environ, "SCREENFILTER_STARTUP_TEST_PATH": str(result_file),
               "SCREENFILTER_STARTUP_TEST_PROFILE": str(profile)}
        result = subprocess.run([str(Path(sys.argv[1]).resolve()), "--startup-test"],
                                env=env, timeout=90)
        report = json.loads(result_file.read_text(encoding="utf-8")) if result_file.exists() else {}
        if result.returncode or not report.get("ok"):
            print(f"Desktop startup failed: exit {result.returncode}, {report}", file=sys.stderr)
            return 1
        print(report["message"])
        return 0


if __name__ == "__main__":
    sys.exit(main())
