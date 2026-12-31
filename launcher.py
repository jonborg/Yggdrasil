import errno
import os
import sys
import threading
import time
import tkinter
from tkinter import messagebox
import urllib.error
import urllib.request
import webbrowser

from waitress import create_server

from yggdrasil import create_app, default_data_dir


class InstanceLock:
    def __init__(self, path):
        self.path = path
        self._file = None

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        lock_file = os.fdopen(descriptor, "r+b")
        lock_file.seek(0, os.SEEK_END)
        if lock_file.tell() == 0:
            lock_file.write(b"\0")
            lock_file.flush()
        lock_file.seek(0)

        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            lock_file.close()
            if error.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                return False
            raise

        self._file = lock_file
        return True

    def read_url(self):
        with self.path.open("rb") as lock_file:
            lock_file.seek(1)
            url = lock_file.read().decode("utf-8").strip()
        return url or None

    def set_url(self, url):
        self._file.seek(1)
        self._file.truncate()
        self._file.write(url.encode("utf-8"))
        self._file.flush()

    def release(self):
        if self._file is None:
            return
        self._file.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
        self._file.close()
        self._file = None


def main():
    try:
        run_server()
    except Exception as error:
        try:
            root = tkinter.Tk()
            root.withdraw()
            messagebox.showerror(
                "Yggdrasil could not start",
                f"Yggdrasil could not start its local site.\n\n{error}",
                parent=root,
            )
            root.destroy()
        except tkinter.TclError:
            print(f"Yggdrasil could not start its local site: {error}", file=sys.stderr)
        raise SystemExit(1) from error


def run_server():
    instance_lock = InstanceLock(default_data_dir() / "launcher.lock")
    if not instance_lock.acquire():
        url = instance_lock.read_url()
        if url:
            print(f"Yggdrasil is already running at {url}", flush=True)
        else:
            print(
                "Yggdrasil is already running, but its URL is not available yet.",
                flush=True,
            )
        return

    try:
        _run_locked_server(instance_lock)
    finally:
        instance_lock.release()


def _run_locked_server(instance_lock):
    stop_event = threading.Event()
    app = create_app()
    app.config["STOP_EVENT"] = stop_event
    server = create_server(app, host="127.0.0.1", port=0, threads=8)
    server_thread = threading.Thread(target=server.run, name="yggdrasil-web", daemon=True)
    server_thread.start()
    url = f"http://127.0.0.1:{server.effective_port}/"

    try:
        for _ in range(50):
            if not server_thread.is_alive():
                raise RuntimeError("The local web server stopped unexpectedly.")
            try:
                with urllib.request.urlopen(url + "health", timeout=1) as response:
                    if response.status == 200:
                        break
            except (urllib.error.URLError, TimeoutError):
                time.sleep(0.1)
        else:
            raise RuntimeError("Yggdrasil did not start its local web server.")

        instance_lock.set_url(url)
        print(f"Main page: {url}", flush=True)
        if not webbrowser.open(url):
            raise RuntimeError(
                "Windows could not open a web browser. Check that a default browser "
                "is installed, then try again."
            )
        while server_thread.is_alive() and not stop_event.wait(0.25):
            pass
        if stop_event.is_set():
            time.sleep(1)
    finally:
        server.close()
        server.task_dispatcher.shutdown()
        server_thread.join(timeout=5)
        if server_thread.is_alive():
            raise RuntimeError("Yggdrasil's local web server did not close cleanly.")


if __name__ == "__main__":
    main()
