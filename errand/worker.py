"""Sandbox entrypoint: runs one errand inside the smolvm guest and prints the result as JSON.

    python -m errand.worker '{"task": "...", "patient": {}, "language": "es", "playbook": null, "preferences": {}, "run_id": "..."}'
"""
import json, logging, os, sys

logging.disable(logging.CRITICAL)


def main():
    args = json.loads(sys.argv[1] if len(sys.argv) > 1 else sys.stdin.read())
    os.environ["ERRAND_RUNS_DIR"] = "/tmp/runs"
    from errand.engine import run_errand
    r = run_errand(args.get("task", ""), args.get("patient") or {}, args.get("language", "en"),
                   args.get("playbook"), preferences=args.get("preferences"), run_id=args.get("run_id"),
                   sandbox="host-in-vm", stub=args.get("stub"))
    r["sandbox"] = {"runtime": "smolvm", "guest": os.uname().sysname + " " + os.uname().machine}
    r.setdefault("metrics", {})["sandbox"] = r["sandbox"]
    print("__ERRAND_RESULT__" + json.dumps(r))


if __name__ == "__main__":
    main()
