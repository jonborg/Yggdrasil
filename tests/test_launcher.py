import os
import subprocess
import sys
from pathlib import Path

from launcher import InstanceLock


def test_launcher_lock_prevents_another_process_and_shares_url(tmp_path):
    lock = InstanceLock(tmp_path / "launcher.lock")
    assert lock.acquire()
    lock.set_url("http://127.0.0.1:54321/")

    try:
        result = subprocess.run(
            [sys.executable, "launcher.py"],
            cwd=Path(__file__).resolve().parents[1],
            env={**os.environ, "YGGDRASIL_DATA_DIR": str(tmp_path)},
            check=True,
            capture_output=True,
            text=True,
        )

        assert result.stdout.strip() == (
            "Yggdrasil is already running at http://127.0.0.1:54321/"
        )
    finally:
        lock.release()
