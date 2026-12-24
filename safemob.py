"""Starts Safemob.

    uv run safemob.py demo                      everything here, with a simulated car
    uv run safemob.py run --jetson 192.168.1.50 the application, for the real car
    uv run safemob.py run                       the same, before you know the Jetson's address

Stop with Ctrl+C. Settings and tokens are in .env, which is made on the first start.
"""
import argparse
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENV_FILE = ROOT / ".env"
LOCAL = ROOT / ".local"
DB_PORT = 55432
TOKENS = ("DEVICE_TOKEN", "APP_TOKEN", "MCP_TOKEN")


def read_env():
    values = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            name, eq, value = line.strip().partition("=")
            if eq and not name.startswith("#"):
                values[name.strip()] = value.strip()
    missing = [t for t in TOKENS if not values.get(t)]
    if missing:
        made = {t: secrets.token_urlsafe(24) for t in missing}
        with open(ENV_FILE, "a", encoding="utf-8") as fh:
            fh.write("# Made by safemob.py. Keep this file private.\n")
            fh.writelines("%s=%s\n" % item for item in made.items())
        values.update(made)
        print("Made access tokens in .env")
    return values


def lan_address():
    """This computer's address on the Wi-Fi. Nothing is sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
        except OSError:
            return None


def port_free(port):
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


# Ctrl+C should reach only this program, which then stops the others in the right order.
OWN_GROUP = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}


class Processes:
    def __init__(self):
        self.running = []

    def start(self, name, command, env, cwd=ROOT):
        self.running.append((name, subprocess.Popen(command, env=env, cwd=cwd, **OWN_GROUP)))

    def failed(self):
        return next((name for name, p in self.running if p.poll() is not None), None)

    def stop(self):
        for _, p in reversed(self.running):
            if p.poll() is None:
                p.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM)
                try:
                    p.wait(8)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()


class LocalDatabase:
    """PostgreSQL with PostGIS from .local/pgsql or the PATH, for use without Neon."""

    def __init__(self):
        exe = ".exe" if os.name == "nt" else ""
        found = LOCAL / "pgsql" / "bin" / ("pg_ctl" + exe)
        self.bin = found.parent if found.exists() else None
        if not self.bin and shutil.which("pg_ctl"):
            self.bin = Path(shutil.which("pg_ctl")).parent
        self.data = LOCAL / "data"
        self.started = False

    def run(self, tool, *arguments, check=True):
        subprocess.run([str(self.bin / tool), *arguments], check=check, stdout=subprocess.DEVNULL, **OWN_GROUP)

    def start(self):
        if not self.bin:
            sys.exit("No database. Either put your Neon address in .env as DATABASE_URL=postgresql://..., or\n"
                     "install PostgreSQL 14+ with PostGIS. See START_HERE.md, section 'Database'.")
        if not (self.data / "PG_VERSION").exists():
            print("Making a local database")
            LOCAL.mkdir(exist_ok=True)
            self.run("initdb", "-D", str(self.data), "-U", "postgres", "-A", "trust", "-E", "UTF8")
        url = "postgresql://postgres@127.0.0.1:%d/postgres" % DB_PORT
        if not port_free(DB_PORT):
            # Left over from a run that was cut off. pg_ctl only says yes for our own data folder.
            if subprocess.run([str(self.bin / "pg_ctl"), "-D", str(self.data), "status"],
                              stdout=subprocess.DEVNULL).returncode == 0:
                self.started = True
                return url
            sys.exit("Port %d is in use by another program." % DB_PORT)
        # Only programs on this computer can connect.
        self.run("pg_ctl", "-D", str(self.data), "-l", str(LOCAL / "postgres.log"), "-w",
                 "-o", "-p %d -c listen_addresses=127.0.0.1" % DB_PORT, "start")
        self.started = True
        return url

    def stop(self):
        if self.started:
            self.run("pg_ctl", "-D", str(self.data), "-m", "fast", "-w", "stop", check=False)


def use_local_database(demo, has_local, url, allow_url):
    """Whether to use the local database instead of DATABASE_URL. Made-up data never goes to DATABASE_URL by itself."""
    if not demo:
        return not url
    if allow_url:
        if not url:
            sys.exit("--use-database-url needs DATABASE_URL in .env.")
        return False
    if not has_local:
        sys.exit("The demo needs a local PostgreSQL 14+ with PostGIS, and none was found in .local/pgsql or on the PATH.\n"
                 + ("It does not use the DATABASE_URL in .env, because that would put made-up hazards in your real database.\n"
                    "If you want that anyway, add --use-database-url." if url else
                    "Or put the address of a database for test data in .env as DATABASE_URL and add --use-database-url."))
    return True


def wait_for(url, processes, seconds=60):
    end = time.time() + seconds
    while time.time() < end:
        if processes.failed():
            return False
        try:
            urllib.request.urlopen(url, timeout=2).close()
            return True
        except urllib.error.HTTPError:
            return True
        except OSError:
            time.sleep(0.3)
    return False


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("mode", choices=["demo", "run"])
    p.add_argument("--jetson", help="address of the Jetson on the same Wi-Fi or hotspot")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--speedup", type=float, default=1.0, help="demo only")
    p.add_argument("--use-database-url", action="store_true",
                   help="demo only: store the made-up data in the database of DATABASE_URL")
    args = p.parse_args()
    values = read_env()
    demo = args.mode == "demo"
    database, processes = LocalDatabase(), Processes()
    local = use_local_database(demo, bool(database.bin), values.get("DATABASE_URL"), args.use_database_url)
    for port in (args.port, 8090) + ((8766,) if demo else ()):
        if not port_free(port):
            sys.exit("Port %d is in use. Is Safemob already running?" % port)

    env = dict(os.environ, **values, PYTHONUNBUFFERED="1", PYTHONUTF8="1")
    # Coordinates of real hazards go to the public Nominatim service only if you turn this on.
    env.setdefault("GEOCODE_HAZARDS", "false")
    env.setdefault("MAP_STYLE_URL", "https://tiles.openfreemap.org/styles/positron")
    if demo:
        env["JETSON_STREAM_URL"] = "ws://localhost:8766"
    elif args.jetson:
        env["JETSON_STREAM_URL"] = "ws://%s:8766" % args.jetson

    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    try:
        if local:
            env["DATABASE_URL"] = database.start()
        subprocess.run([sys.executable, "-m", "safemob_backend.migrate"], env=env, check=True, cwd=ROOT)
        host = "127.0.0.1" if demo else "0.0.0.0"
        processes.start("application", [sys.executable, "-m", "uvicorn", "app.server:create_app", "--factory", "--host",
                                        host, "--port", str(args.port), "--no-access-log", "--log-level", "warning"],
                        env)
        if not wait_for("http://127.0.0.1:%d/app/config" % args.port, processes):
            raise RuntimeError("The application did not start. The reason is above.")
        # The MCP server needs its own token name for the backend. It is only reachable from this computer.
        processes.start("reports", [sys.executable, "-m", "safemob_mcp"],
                        dict(env, BACKEND_URL="http://127.0.0.1:%d" % args.port, REPORTER_INTERVAL_S="5" if demo else
                             env.get("REPORTER_INTERVAL_S", "30")))
        if demo:
            cache = LOCAL / "demo-cache.sqlite"
            LOCAL.mkdir(exist_ok=True)
            processes.start("simulated car", [sys.executable, "-m", "safemob_edge", "--simulate", "--host", "127.0.0.1",
                                              "--speedup", str(args.speedup), "--device-id", "mock-car-01"],
                            dict(env, BACKEND_URL="http://127.0.0.1:%d" % args.port, CACHE_FILE=str(cache),
                                 PYTHONPATH=str(ROOT / "edge")))
        address = "http://localhost:%d" % args.port
        print("\nSafemob is running: %s" % address)
        if not demo:
            lan = lan_address()
            if lan:
                print("From a phone on the same Wi-Fi: http://%s:%d   (access code: APP_TOKEN in .env)" % (lan, args.port))
                print("On the Jetson, in edge/.env:    BACKEND_URL=http://%s:%d" % (lan, args.port))
            if not args.jetson:
                print("No Jetson address given. You can type it in the application under Connection.")
        print("Stop with Ctrl+C\n", flush=True)
        if not args.no_browser:
            webbrowser.open(address)
        while not processes.failed():
            time.sleep(1)
        print("The %s stopped unexpectedly." % processes.failed())
        return 1
    except KeyboardInterrupt:
        print("\nStopping")
        return 0
    except (RuntimeError, subprocess.CalledProcessError) as e:
        print(e)
        return 1
    finally:
        processes.stop()
        database.stop()


if __name__ == "__main__":
    sys.exit(main())
