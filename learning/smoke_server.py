"""Start the API server, POST one stub run, print its trace link, stop the server. ERRAND_STUB defaults to 1."""
import json, os, signal, subprocess, sys, time, urllib.error, urllib.request

PORT = int(os.getenv("SMOKE_PORT", "8765"))
env = {**os.environ, "TRACEROOT_FLUSH_INTERVAL": "1", "ERRAND_STUB": os.getenv("ERRAND_STUB", "1")}
server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.server:app", "--port", str(PORT), "--log-level", "warning"],
                          start_new_session=True, env=env)
direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
body = json.dumps({"fields": {"task": "Quest bloodwork next week in the morning", "language": "pa"},
                   "stub": env["ERRAND_STUB"] == "1"}).encode()
status, rid, deadline = 0, None, time.time() + 30
try:
    while not status and server.poll() is None and time.time() < deadline:
        try:
            resp = direct.open(urllib.request.Request(f"http://127.0.0.1:{PORT}/api/run", data=body,
                                                      headers={"Content-Type": "application/json"}), timeout=60)
            status, rid = resp.status, json.load(resp)["run_id"]
        except urllib.error.HTTPError as e:
            status = e.code
        except OSError:
            time.sleep(0.5)
    print("request status:", status, flush=True)
    for _ in range(300):
        r = json.load(direct.open(f"http://127.0.0.1:{PORT}/api/run/{rid}"))
        if r.get("done"):
            break
        time.sleep(1)
    print("RUN", r.get("status"), "steps", len(r.get("steps", [])), "trace", json.dumps(r.get("trace")))
    time.sleep(3)
finally:
    for sig in (signal.SIGINT, signal.SIGKILL):
        try:
            os.killpg(server.pid, sig); server.wait(5)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            pass
sys.exit(0 if 200 <= status < 400 else 1)
