import threading
import time
import sys
import tkinter
from tkinter import messagebox
import urllib.error
import urllib.request
import webbrowser

from waitress import create_server

from yggdrasil import create_app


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
