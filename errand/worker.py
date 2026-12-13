"""Sandbox entrypoint: runs one errand inside the smolvm guest and prints the result as JSON.

    python -m errand.worker '{"task": "...", "patient": {}, "language": "es", "playbook": null}'
"""
import json, sys, os, logging

logging.disable(logging.CRITICAL)


def main():
    args = json.loads(sys.argv[1] if len(sys.argv) > 1 else sys.stdin.read())
    os.environ["ERRAND_SANDBOX"] = "0"   # we ARE the sandbox; run in-process
    from errand.engine import run_errand
    r = run_errand(args.get("task", ""), args.get("patient") or {}, args.get("language", "en"),
                   args.get("playbook"), stub=args.get("stub"))
    r["sandbox"] = {"runtime": "smolvm", "guest": os.uname().sysname + " " + os.uname().machine}
    print("__ERRAND_RESULT__" + json.dumps(r))


if __name__ == "__main__":
    main()
