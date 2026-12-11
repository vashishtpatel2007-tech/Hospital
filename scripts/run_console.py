"""Run the Twin and Sahay console together with disposable demo storage."""
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from threading import Event, Thread

from dotenv import load_dotenv
import httpx
import uvicorn

from dashboard.app import build_console, mount_call_pages
from dashboard.messages import reconcile
from core.db import managed_postgres
from journey.api import create_app
from journey.engine import JourneyEngine
from journey.twin_client import TwinClient, TwinUnavailable, TwinError

ROOT = Path(__file__).resolve().parent.parent


def main():
    load_dotenv(ROOT / ".env")
    managed = managed_postgres()
    with TemporaryDirectory(prefix="sahay-demo-") as data, socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", 8171))
        except OSError:
            raise SystemExit("The demo Twin needs free local port 8171.")
        sock.close()
        twin_url = "http://127.0.0.1:8171"
        env = os.environ.copy()
        if not managed:
            env["TWIN_DB_URL"] = f"sqlite:///{data}/twin.db"
        twin = subprocess.Popen([sys.executable, "-m", "uvicorn", "twin.app:app", "--host", "127.0.0.1",
                                 "--port", "8171", "--no-access-log"], cwd=ROOT, env=env)
        try:
            deadline = monotonic() + 20
            while monotonic() < deadline and twin.poll() is None:
                try:
                    httpx.get(twin_url + "/health", timeout=1).raise_for_status()
                    break
                except httpx.HTTPError:
                    sleep(0.2)
            else:
                raise SystemExit("The demo Twin failed to start.")
            demo_codes = {}
            journey_db = os.environ["JOURNEY_DB_URL"] if managed else f"sqlite:///{data}/journey.db"
            skip_registration_otp = os.getenv("SAHAY_DEMO_SKIP_REGISTRATION_OTP") == "1"
            engine = JourneyEngine(
                journey_db, TwinClient(twin_url),
                otp_sender=lambda phone, code, _purpose: demo_codes.__setitem__(phone, code),
                skip_demo_registration_otp=skip_registration_otp,
            )
            app = create_app(engine)
            mount_call_pages(app)
            app.mount("/console", build_console(engine, demo=True, demo_codes=demo_codes))
            print("\nSahay supervisor   http://127.0.0.1:8170/supervisor/dashboard\n"
                  "Sahay patient      http://127.0.0.1:8170/patient/\n", flush=True)
            if skip_registration_otp:
                print("Demo call mode: new voice registrations skip the registration OTP.", flush=True)
            stop = Event()

            def notifications():
                while not stop.wait(2):
                    try:
                        reconcile(engine)
                    except (TwinUnavailable, TwinError):
                        continue

            worker = Thread(target=notifications, name="simulated-messages", daemon=True)
            worker.start()
            try:
                uvicorn.run(app, host="127.0.0.1", port=8170, access_log=False)
            finally:
                stop.set()
                worker.join(timeout=5)
        finally:
            twin.terminate()
            try:
                twin.wait(timeout=5)
            except subprocess.TimeoutExpired:
                twin.kill()
                twin.wait()


if __name__ == "__main__":
    main()
