"""Start the five StockSync apps without Docker.

  python run_all.py                       # all five
  python run_all.py --only portal pos     # just these
  python run_all.py --skip inventory      # all but these (e.g. to show catch-up after a restart)
  python run_all.py --simulate            # also run the telemetry simulator

Stop with Ctrl+C."""
import argparse
import subprocess
import sys
import time

APPS = {"portal": 8000, "pos": 8001, "inventory": 8002, "supplier": 8003, "equipment": 8004}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", nargs="+", choices=APPS, help="start only these apps")
    parser.add_argument("--skip", nargs="+", choices=APPS, default=[], help="do not start these apps")
    parser.add_argument("--simulate", action="store_true", help="also start the telemetry simulator")
    args = parser.parse_args()

    chosen = [a for a in (args.only or APPS) if a not in args.skip]
    procs = []
    for app in chosen:
        cmd = [sys.executable, "-m", "uvicorn", f"{app}.app:app", "--host", "127.0.0.1", "--port", str(APPS[app])]
        procs.append((app, subprocess.Popen(cmd)))
        print(f"started {app:<10} http://localhost:{APPS[app]}")
    if args.simulate:
        time.sleep(3)
        procs.append(("telemetry", subprocess.Popen([sys.executable, "telemetry/agent.py", "--simulate"])))
        print("started telemetry simulator")
    if "portal" in chosen:
        print("\nOpen the Portal: http://127.0.0.1:8000\n")
    try:
        while True:
            for name, proc in procs:
                if proc.poll() is not None:
                    print(f"{name} stopped (exit code {proc.returncode})")
                    procs.remove((name, proc))
                    break
            if not procs:
                return
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nstopping...")
    finally:
        for _, proc in procs:
            proc.terminate()
        for _, proc in procs:
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    main()
