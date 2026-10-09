"""Application-owned Python worker, with no shell or Windows scheduled task."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any


class LocalPipeline:
    def __init__(self, checkout: Path, output: Path) -> None:
        self.checkout = checkout
        self.output = output
        self.process: Any = None
        self.log: Any = None
        self.stopped = threading.Event()
        self.supervisor: threading.Thread | None = None

    def start(self) -> None:
        if self.process is not None or self.supervisor is not None:
            raise RuntimeError("application_worker_already_started")
        log_dir = self.output / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        path = log_dir / "application-pipeline.log"
        if path.exists() and path.stat().st_size > 5_000_000:
            path.replace(log_dir / "application-pipeline.previous.log")
        self.log = path.open("ab", buffering=0)
        self.stopped.clear()
        try:
            self._spawn()
        except BaseException:
            self.log.close()
            self.log = None
            raise
        self.supervisor = threading.Thread(target=self._supervise, daemon=True)
        self.supervisor.start()

    def _spawn(self) -> None:
        environment = dict(os.environ, PYTHONUTF8="1", PYTHONPATH=str(self.checkout / "src"))
        self.spawned_at = time.monotonic()
        self.process = subprocess.Popen(
            [sys.executable, str(self.checkout / "scripts/run_v030_pipeline.py")],
            cwd=self.checkout,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=self.log,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )

    def _supervise(self) -> None:
        failures = 0
        while not self.stopped.wait(5):
            if self.process is not None and self.process.poll() is None:
                if time.monotonic() - getattr(self, "spawned_at", time.monotonic()) >= 300:
                    failures = 0
                continue
            if self.process is not None:
                self.process.wait()
                self.process = None
                failures += 1
            # An exited worker must not leave an apparently running client
            # permanently idle. Bounded retries never open a shell window.
            if self.stopped.wait(min(30 * (2 ** min(max(failures - 1, 0), 4)), 300)):
                return
            try:
                self._spawn()
                self.log.write(b"worker_supervisor_restarted\n")
            except OSError:
                failures += 1
                self.log.write(b"worker_supervisor_spawn_failed\n")

    def close(self) -> None:
        self.stopped.set()
        if self.supervisor is not None:
            self.supervisor.join(timeout=20)
            if self.supervisor.is_alive():
                raise RuntimeError("worker_supervisor_shutdown_timeout")
            self.supervisor = None
        try:
            if self.process is not None and self.process.poll() is None:
                if os.name == "nt":
                    # Acquisition can own child Python processes; stop the whole
                    # owned process tree before the API releases its database lease.
                    subprocess.run(
                        ["taskkill.exe", "/PID", str(self.process.pid), "/T", "/F"],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                        check=True,
                        timeout=20,
                    )
                else:
                    self.process.terminate()
                self.process.wait(timeout=20)
        finally:
            if self.log is not None:
                self.log.close()
            self.process = None
            self.log = None
