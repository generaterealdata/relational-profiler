"""Dev-only: start and stop the portable PostgreSQL, MySQL and MariaDB servers used by tests/test_databases.py.

The servers are the official Windows ZIP archives, unpacked under dbservers/ (git-ignored; see CONTRIBUTING.md for the
versions, sizes and checksums). Nothing is installed and no Windows service is created. Each server keeps its data
in dbservers/data/<name>, listens on 127.0.0.1 only, on a fixed test port, and runs only until `stop`.

    python scripts/test_servers.py start      # init on first use, start, write dbservers/test-urls.json
    python scripts/test_servers.py stop
    python scripts/test_servers.py status

tests/test_databases.py reads the admin URLs from the environment (RP_TEST_POSTGRES_URL, RP_TEST_MYSQL_URL,
RP_TEST_MARIADB_URL; set by the GitHub Actions workflow) or, when those are not set, from dbservers/test-urls.json.
"""

from __future__ import annotations

import json
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "dbservers"
DATA = ROOT / "data"
URLS = ROOT / "test-urls.json"
PG = ROOT / "postgresql" / "pgsql" / "bin"
MYSQL = next(iter(sorted((ROOT / "mysql").glob("mysql-*/bin"))), None) if (ROOT / "mysql").exists() else None
MARIADB = next(iter(sorted((ROOT / "mariadb").glob("mariadb-*/bin"))), None) if (ROOT / "mariadb").exists() else None
PORTS = {"postgresql": 55432, "mysql": 53306, "mariadb": 53307}
DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP


def _state() -> dict:
    return json.loads(URLS.read_text("utf-8")) if URLS.exists() else {}


def _save(state: dict) -> None:
    URLS.write_text(json.dumps(state, indent=2), encoding="utf-8")


def _listening(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _wait(port: int, seconds: int = 60) -> None:
    end = time.time() + seconds
    while time.time() < end:
        if _listening(port):
            return
        time.sleep(0.5)
    raise SystemExit(f"nothing is listening on 127.0.0.1:{port} after {seconds} s; see the log in {DATA}")


def _run(args: list, **kw) -> None:
    # No handle of ours may reach a server process: pg_ctl and mysqld start servers that would otherwise keep the
    # caller's console pipe open (a shell waiting on this script would wait for ever).
    kw.setdefault("stdin", subprocess.DEVNULL)
    kw.setdefault("stdout", subprocess.DEVNULL)
    kw.setdefault("stderr", subprocess.DEVNULL)
    subprocess.run([str(a) for a in args], check=True, close_fds=True, **kw)


# ---------------------------------------------------------------- PostgreSQL

def start_postgres(state: dict) -> None:
    data, port = DATA / "postgresql", PORTS["postgresql"]
    if "postgresql" not in state or not data.exists():
        pw = secrets.token_hex(12)
        pwfile = DATA / "pg-password.txt"
        DATA.mkdir(parents=True, exist_ok=True)
        pwfile.write_text(pw, encoding="utf-8")
        try:
            _run([PG / "initdb.exe", "-D", data, "-U", "postgres", "-A", "scram-sha-256", f"--pwfile={pwfile}",
                  "-E", "UTF8", "--locale=C"], stdout=subprocess.DEVNULL)
        finally:
            pwfile.unlink()
        state["postgresql"] = f"postgresql://postgres:{pw}@127.0.0.1:{port}/postgres"
        _save(state)
    if not _listening(port):
        _run([PG / "pg_ctl.exe", "-D", data, "-l", DATA / "postgresql.log", "-w", "-o",
              f"-p {port} -c listen_addresses=127.0.0.1", "start"], stdout=subprocess.DEVNULL)
    _wait(port)


def stop_postgres() -> None:
    data = DATA / "postgresql"
    if data.exists() and _listening(PORTS["postgresql"]):
        _run([PG / "pg_ctl.exe", "-D", data, "-m", "fast", "-w", "stop"], stdout=subprocess.DEVNULL)


# ---------------------------------------------------------------- MySQL and MariaDB

def _mysql_admin(url_port: int, password: str | None):
    import pymysql

    return pymysql.connect(host="127.0.0.1", port=url_port, user="root", password=password or "", autocommit=True)


def start_mysql(state: dict, which: str) -> None:
    data, port = DATA / which, PORTS[which]
    bindir = MYSQL if which == "mysql" else MARIADB
    if bindir is None:
        print(f"{which}: not unpacked under dbservers/{which}; skipped")
        return
    first = which not in state or not data.exists()
    pw = secrets.token_hex(12) if first else None
    if first:
        DATA.mkdir(parents=True, exist_ok=True)
        if which == "mysql":
            _run([bindir / "mysqld.exe", "--initialize-insecure", f"--basedir={bindir.parent}", f"--datadir={data}"],
                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            _run([bindir / "mariadb-install-db.exe", f"--datadir={data}", f"--password={pw}", f"--port={port}"],
                 stdout=subprocess.DEVNULL)
    if not _listening(port):
        log = open(DATA / f"{which}.log", "ab")
        exe = bindir / ("mysqld.exe" if which == "mysql" else "mariadbd.exe")
        args = [exe]
        if which == "mariadb":
            args.append(f"--defaults-file={data / 'my.ini'}")
        else:
            args += [f"--basedir={bindir.parent}", "--mysqlx=OFF"]
        args += [f"--datadir={data}", f"--port={port}", "--bind-address=127.0.0.1"]
        args.append(f"--log-error={DATA / 'mysql.log'}" if which == "mysql" else "--console")
        subprocess.Popen([str(a) for a in args], stdin=subprocess.DEVNULL, stdout=log, stderr=log, close_fds=True,
                         creationflags=DETACHED)
    _wait(port)
    if first:
        if which == "mysql":  # --initialize-insecure leaves root without a password: set one
            con = _mysql_admin(port, None)
            with con.cursor() as cur:
                cur.execute("ALTER USER 'root'@'localhost' IDENTIFIED BY %s", (pw,))
            con.close()
        state[which] = f"mysql://root:{pw}@127.0.0.1:{port}/"
        _save(state)


def stop_mysql(state: dict, which: str) -> None:
    port = PORTS[which]
    if which in state and _listening(port):
        pw = state[which].split("root:", 1)[1].split("@", 1)[0]
        con = _mysql_admin(port, pw)
        with con.cursor() as cur:
            cur.execute("SHUTDOWN")
        con.close()
        end = time.time() + 30
        while _listening(port) and time.time() < end:
            time.sleep(0.5)


# ---------------------------------------------------------------- main

def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "status"
    state = _state()
    if cmd == "start":
        start_postgres(state)
        start_mysql(state, "mysql")
        start_mysql(state, "mariadb")
        print(f"started; admin URLs in {URLS}")
    elif cmd == "stop":
        stop_postgres()
        stop_mysql(state, "mysql")
        stop_mysql(state, "mariadb")
        print("stopped")
    for name, port in PORTS.items():
        print(f"  {name:10} 127.0.0.1:{port}  {'listening' if _listening(port) else 'stopped'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
