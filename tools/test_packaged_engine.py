"""Exercise the packaged engine without requiring a physical webcam."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path


def main():
    with tempfile.TemporaryDirectory() as directory:
        status = Path(directory) / "status.json"
        log = Path(directory) / "engine.log"
        executable = Path(sys.argv[1]).resolve()
        command = [str(executable)] if executable.suffix.lower() == ".exe" else [sys.executable, str(executable)]
        result = subprocess.run([*command, "--self-test",
            "--status-file", str(status), "--engine-log", str(log)], timeout=180)
        report = json.loads(status.read_text(encoding="utf-8")) if status.exists() else {}
        if result.returncode or report.get("state") != "passed":
            print(report, file=sys.stderr)
            if log.exists():
                print(log.read_text(encoding="utf-8", errors="replace")[-5000:], file=sys.stderr)
            return 1
        print(report["message"])
        return 0


if __name__ == "__main__":
    sys.exit(main())
