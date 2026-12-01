#!/usr/bin/env python3
"""Minimal process supervisor for the single-container hosted image (stdlib only, PID 1).

Runs two children: FastAPI (uvicorn, loopback only) and the Next.js standalone server (the ONLY public listener, on $PORT).
* If either child exits, the other is stopped and this process exits non-zero, so Render restarts the whole service
  (a half-working container never keeps serving).
* SIGTERM / SIGINT: both children get SIGTERM at once; uvicorn's lifespan shutdown then expires this instance's job leases
  (see app/blog/jobs/runner.py). After GRACE seconds anything still alive is killed. Render's default SIGTERM-to-SIGKILL
  window is 30 s, so GRACE defaults to 25.
* No shell, no restart loop, no third process.
"""
import os
import signal
import subprocess
import sys
import time

GRACE = float(os.environ.get("SHUTDOWN_GRACE_SECONDS", "25"))
PORT = os.environ.get("PORT", "10000")
API_PORT = os.environ.get("BACKEND_INTERNAL_PORT", "8000")


def main() -> int:
    env = dict(os.environ)
    api = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", API_PORT, "--workers", "1",
         "--no-server-header", "--no-access-log", "--no-proxy-headers",     # client address is decided only by TRUSTED_XFF_INDEX (auth/web.py)
         "--timeout-keep-alive", "30", "--timeout-graceful-shutdown", str(int(max(5, GRACE - 5)))],
        cwd="/app/backend", env=env)
    web_env = {**env, "PORT": PORT, "HOSTNAME": "0.0.0.0", "BACKEND_INTERNAL_PORT": API_PORT,
               "NODE_OPTIONS": env.get("NODE_OPTIONS", "--max-old-space-size=160")}
    web = subprocess.Popen(["node", "server.js"], cwd="/app/web", env=web_env)
    children = {"api": api, "web": web}
    stopping = {"flag": False}

    def stop(_signum=None, _frame=None) -> None:
        if stopping["flag"]:
            return
        stopping["flag"] = True
        for p in children.values():
            if p.poll() is None:
                p.terminate()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    code = 0
    while True:
        dead = [(n, p) for n, p in children.items() if p.poll() is not None]
        if dead and not stopping["flag"]:
            name, p = dead[0]
            print(f"[supervisor] {name} exited with code {p.returncode}; stopping the container", flush=True)
            code = p.returncode or 1
            stop()
        if stopping["flag"]:
            break
        time.sleep(0.5)

    deadline = time.monotonic() + GRACE
    while time.monotonic() < deadline and any(p.poll() is None for p in children.values()):
        time.sleep(0.2)
    for n, p in children.items():
        if p.poll() is None:
            print(f"[supervisor] {n} did not stop within {GRACE:.0f}s; killing", flush=True)
            p.kill()
    for p in children.values():
        p.wait()
    return code


if __name__ == "__main__":
    sys.exit(main())
