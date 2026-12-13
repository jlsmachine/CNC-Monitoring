"""Start the CNC monitor.

    python run.py                       uses config.toml
    python run.py --config other.toml
    python run.py --demo                simulated machines + 2 days of history (no CNC needed)
"""
import argparse
import logging
import logging.handlers
import os
import sys
import threading
import time
import tomllib

from machine_monitor.collector import MachineWorker, load_handover, save_handover
from machine_monitor.store import Store
from machine_monitor.web import serve

HERE = os.path.dirname(os.path.abspath(__file__))
OPCUA_PROBE_PORTS = (4840, 4848)          # OPC UA: 4840 standard, 4848 seen on some SINUMERIK/DMG setups

NEW_CONFIG = """# Created by the monitor on its first start. Machines are added in the dashboard (Settings, top right)
# or by hand - config.example.toml explains every setting.

[server]
host = "0.0.0.0"          # reachable from other PCs on the network
port = 8080
database = "data/monitor.db"

[defaults]
poll_interval_s = 1.0
"""


def _lower_control(cfg):
    for m in cfg.get("machine", []):
        if isinstance(m.get("control"), str):
            m["control"] = m["control"].strip().lower()
    return cfg


class Runtime:
    """The running machine workers. After a change on the Settings page only the machine that changed is
    stopped and started again with its new settings; the other machines keep running undisturbed."""

    def __init__(self, cfg_path, cfg, store):
        self.cfg_path, self.cfg, self.store = cfg_path, cfg, store
        self.workers: dict = {}
        self.plc_jobs = self.transfers = self.settings = self.ha_pub = None
        self.lock = threading.Lock()

    def reload(self, mid=None):
        with self.lock:
            with open(self.cfg_path, "rb") as f:
                new = _lower_control(tomllib.load(f))
            defaults = self.cfg.get("defaults", {})       # [defaults] changes still need a restart
            old_m = {m["id"]: m for m in self.cfg.get("machine", [])}
            new_m = {m["id"]: m for m in new.get("machine", [])}
            for i in sorted(set(old_m) | set(new_m)):
                if old_m.get(i) == new_m.get(i):
                    continue
                w = self.workers.pop(i, None)
                handover = None
                if w is not None:
                    w.stop_evt.set()
                    w.join(20)
                    handover = w.engine.export_open() if not w.is_alive() else None
                    logging.info("[%s] stopped for new settings", i)
                m = new_m.get(i)
                if m is None:
                    self.store.forget_machine(i)
                    logging.info("[%s] removed from the dashboard (its history stays in the database)", i)
                elif m.get("enabled", True):
                    try:
                        w = MachineWorker(m, defaults, self.store)
                        w.take_over(handover)        # a part in progress carries on with the new settings
                        w.start()
                        self.workers[i] = w
                        logging.info("[%s] started with new settings", i)
                    except Exception as e:
                        logging.error("[%s] cannot start with the new settings: %s", i, e)
                else:
                    self.store.set_offline(i)
            self.cfg = {**self.cfg, "machine": new.get("machine", [])}
            active = [m for m in new.get("machine", []) if m.get("enabled", True)]
            if self.transfers is not None:
                self.transfers.set_machines([{**defaults, **m} for m in active])
            if self.plc_jobs is not None:
                self.plc_jobs.set_machines(active)
            if self.ha_pub is not None:
                self.ha_pub.refresh_machines()


def _card_list(m):
    """Memory card file names via cnc_rdmcdfinfo (verified read-only on the 2600LY)."""
    import ctypes as C
    from machine_monitor.drivers import fanuc_focas as F

    class ODBFILESTATUS(C.Structure):
        _fields_ = [("size", C.c_uint32), ("min", C.c_ubyte), ("hour", C.c_ubyte), ("day", C.c_ubyte),
                    ("month", C.c_ubyte), ("year", C.c_ushort), ("reserve", C.c_ubyte * 2),
                    ("filename", C.c_char * 20)]
    drv = F.FanucFocasDriver(dict(m))
    drv.connect()
    L, h, out = drv.lib, drv.h.value, {}
    try:
        L.cnc_rdmcdfinfo.argtypes = [C.c_ushort, C.c_int32, C.POINTER(ODBFILESTATUS)]
        L.cnc_rdmcdfinfo.restype = C.c_short
        for i in range(200):                       # like FANUC's tool: entry 1, then -1 = next, until empty
            st = ODBFILESTATUS()
            if L.cnc_rdmcdfinfo(h, 1 if i == 0 else -1, C.byref(st)) != 0:
                break
            name = st.filename.split(b"\0")[0].decode(errors="replace")
            if not name:
                break
            out[name] = st.size
    finally:
        L.cnc_canmcdfinfo.argtypes = [C.c_ushort]
        L.cnc_canmcdfinfo(h)
        drv.close()
    return out


def fanuc_card_send(cfg, cfg_path, argv):
    """Send a tiny test program to the FANUC memory card (CF_TEXT), read it back and compare.
    Refuses if the name already exists on the card, so nothing is overwritten."""
    from machine_monitor.fanuc_card import CardStream
    mid, name = argv[0], argv[1].upper()
    overwrite = len(argv) > 2 and argv[2].lower() == "overwrite"
    m = next((m for m in cfg.get("machine", []) if m["id"] == mid), None)
    if not m or m.get("control") != "fanuc":
        sys.exit(f"'{mid}' is not a FANUC machine in {cfg_path}")
    m = {**cfg.get("defaults", {}), **m}
    num = "".join(ch for ch in name.split(".")[0] if ch.isdigit()) or "7778"
    prog = f"%\r\nO{num} (TEST MONITOR {'OVERWRITE ' + time.strftime('%H%M%S') if overwrite else 'SEND'})\r\nM30\r\n%\r\n".encode()
    print(f"Send test program {name} to the memory card of {m.get('name', mid)} ({m.get('host')}).")
    print("Machine NOT in a cycle, someone at the control.")
    before = _card_list(m)
    print("card now:", ", ".join(f"{k} ({v} B)" for k, v in before.items()) or "(empty)")
    exists = any(k.upper() == name for k in before)
    if exists and not overwrite:
        sys.exit(f"{name} is already on the card - pick another name (or add 'overwrite' for a test file), nothing was sent")
    if overwrite and not exists:
        sys.exit(f"{name} is not on the card - nothing to overwrite")
    if overwrite:
        print(f"OVERWRITE TEST: {name} is replaced with new content ('10000:' as FANUC's tool does, no delete).")
    if input("Type YES to send: ").strip() != "YES":
        sys.exit("cancelled")
    with CardStream(m["host"], int(m.get("port", 8193))) as cs:
        cs.send(name, prog, overwrite=overwrite)
        print("sent", len(CardStream.prepare(prog)), "bytes")
        back = cs.fetch(name)
    print("read back:", back.decode("ascii", "replace").strip().replace("\r\n", " | "))
    after = _card_list(m)
    print("card now:", ", ".join(f"{k} ({v} B)" for k, v in after.items()))
    ok = back.strip(b"\r\n") == CardStream.prepare(prog).strip(b"\r\n")
    print("MATCH" if ok else "DIFFERENT - send me this output")
    print("done - check the control screen for alarms. Delete the test file at the control if you like.")


def fanuc_card_fetch(cfg, cfg_path, argv):
    """Fetch ONE file from the FANUC memory card (CF_TEXT) with the exact messages FANUC's Program Transfer
    Tool used in the Wireshark recording (machine_monitor/fanuc_card.py). Read only: nothing is written to
    the control. The file is saved in data/card_test/."""
    from pathlib import Path
    from machine_monitor.fanuc_card import CardStream
    mid, name = argv[0], argv[1]
    m = next((m for m in cfg.get("machine", []) if m["id"] == mid), None)
    if not m or m.get("control") != "fanuc":
        sys.exit(f"'{mid}' is not a FANUC machine in {cfg_path}")
    m = {**cfg.get("defaults", {}), **m}
    print(f"Fetch {name} from the memory card of {m.get('name', mid)} ({m.get('host')}), read only.")
    print("Only run this with the machine NOT in a cycle and someone at the control.")
    if input("Type YES to continue: ").strip() != "YES":
        sys.exit("cancelled")
    with CardStream(m["host"], int(m.get("port", 8193))) as cs:
        data = cs.fetch(name)
    out = Path("data/card_test"); out.mkdir(parents=True, exist_ok=True)
    (out / name).write_bytes(data)
    print(f"received {len(data)} bytes -> {out / name}")
    print("first lines:")
    for line in data.decode("ascii", "replace").splitlines()[:6]:
        print("   ", line)
    print("done - check the control screen for alarms.")


def fanuc_card_test(cfg, cfg_path, argv):
    """Read-only test of the FANUC memory card file list (cnc_rdmcdfinfo), entry by entry.
    Background: on 2026-11-11 opening an unreported drive crashed a 0i-D (SYS_ALM198). This test only calls
    cnc_rdmcdfinfo + cnc_canmcdfinfo, stops at the first non-zero answer and prints every raw answer."""
    import ctypes as C
    from machine_monitor.drivers import fanuc_focas as F
    mid, n = argv[0], int(argv[1]) if len(argv) > 1 else 1
    n = max(1, min(n, 200))
    m = next((m for m in cfg.get("machine", []) if m["id"] == mid), None)
    if not m or m.get("control") != "fanuc":
        sys.exit(f"'{mid}' is not a FANUC machine in {cfg_path}")
    m = {**cfg.get("defaults", {}), **m}
    print(f"FANUC memory card test on {m.get('name', mid)} ({m.get('host')}): reads {n} entr{'y' if n == 1 else 'ies'} "
          "of the card's file list with cnc_rdmcdfinfo, nothing else.")
    print("Only run this with the machine NOT in a cycle and someone at the control.")
    if input("Type YES to continue: ").strip() != "YES":
        sys.exit("cancelled")

    class ODBFILESTATUS(C.Structure):          # fwlib32.h: memory card access
        _fields_ = [("size", C.c_uint32), ("min", C.c_ubyte), ("hour", C.c_ubyte), ("day", C.c_ubyte),
                    ("month", C.c_ubyte), ("year", C.c_ushort), ("reserve", C.c_ubyte * 2),
                    ("filename", C.c_char * 20)]
    drv = F.FanucFocasDriver(dict(m))
    drv.connect()
    L, h = drv.lib, drv.h.value
    try:
        if not hasattr(L, "cnc_rdmcdfinfo"):
            sys.exit("cnc_rdmcdfinfo is not in this FOCAS library")
        L.cnc_rdmcdfinfo.argtypes = [C.c_ushort, C.c_int32, C.POINTER(ODBFILESTATUS)]
        L.cnc_rdmcdfinfo.restype = C.c_short
        for i in range(1, n + 1):                  # entry 1, then -1 = next entry (as FANUC's own tool does)
            st = ODBFILESTATUS()
            ret = L.cnc_rdmcdfinfo(h, 1 if i == 1 else -1, C.byref(st))
            name = st.filename.split(b"\0")[0].decode(errors="replace")
            print(f"  entry {i}: ret={ret}  name={name!r}  size={st.size}  "
                  f"date={st.year:04d}-{st.month:02d}-{st.day:02d} {st.hour:02d}:{st.min:02d}")
            if ret != 0 or not name:
                break
    finally:
        if hasattr(L, "cnc_canmcdfinfo"):
            L.cnc_canmcdfinfo.argtypes = [C.c_ushort]
            L.cnc_canmcdfinfo.restype = C.c_short
            print("  cnc_canmcdfinfo ->", L.cnc_canmcdfinfo(h))
        drv.close()
    print("done - check the control screen for alarms.")



def db_stats(db):
    """--db-stats: read-only overview of the SQLite database (opened read-only, safe while the monitor runs)."""
    import sqlite3

    def mb(n):
        return f"{n / 1048576:8.2f} MB"
    print(f"database: {db}")
    total = 0
    for suf in ("", "-wal", "-shm"):
        f = db + suf
        if os.path.exists(f):
            total += os.path.getsize(f)
            print(f"  {os.path.basename(f):<20} {mb(os.path.getsize(f))}")
    print(f"  {'total':<20} {mb(total)}")
    main = os.path.getsize(db) if os.path.exists(db) else 0
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    sizes = {}
    try:
        for name, b in con.execute("SELECT name, SUM(pgsize) FROM dbstat GROUP BY name"):
            sizes[name] = b
    except sqlite3.Error:
        pass                                   # dbstat not compiled in: rows only
    tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    print(f"\n  {'table':<16}{'rows':>10}{'size':>12}   period")
    first = None
    for t in tables:
        n = con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
        cols = [c[1] for c in con.execute(f'PRAGMA table_info("{t}")')]
        col = next((c for c in ("start_ts", "ts", "end_ts") if c in cols), None)
        span = ""
        if col and n:
            lo, hi = con.execute(f'SELECT MIN({col}), MAX({col}) FROM "{t}"').fetchone()
            if lo:
                span = time.strftime("%Y-%m-%d", time.localtime(lo)) + " .. " + time.strftime("%Y-%m-%d", time.localtime(hi))
                first = lo if first is None else min(first, lo)
        idx = sum(v for k, v in sizes.items() if k != t and con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND name=? AND tbl_name=?", (k, t)).fetchone())
        size = mb(sizes.get(t, 0) + idx) if sizes else ""
        print(f"  {t:<16}{n:>10}{size:>12}   {span}")
    if first:
        days = max((time.time() - first) / 86400, 1 / 24)
        print(f"\n  recorded since {time.strftime('%Y-%m-%d', time.localtime(first))} ({days:.1f} days): "
              f"about {main / days / 1048576:.2f} MB per day, {main / days * 365 / 1048576:.0f} MB per year "
              f"(database file; the -wal file is temporary)")
    rows = con.execute("SELECT machine_id, COUNT(*) FROM state_segments GROUP BY machine_id ORDER BY 2 DESC").fetchall() \
        if "state_segments" in tables else []
    if rows:
        print("\n  state changes per machine: " + ", ".join(f"{m} {n}" for m, n in rows))
    con.close()

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.path.join(HERE, "config.toml"))
    ap.add_argument("--demo", action="store_true", help="run config.demo.toml with simulated history")
    ap.add_argument("--backfill-hours", type=float, default=48)
    ap.add_argument("--probe", metavar="MACHINE_ID_OR_IP",
                    help="test the connection to one machine and exit. Also accepts an IP/host not in config; "
                         "add --control (default mtconnect) and --port. OPC UA (siemens) tries 4840 and 4848.")
    ap.add_argument("--browse", metavar="MACHINE_ID_OR_IP",
                    help="OPC UA: list the whole address space (NodeId, name, value). For a server whose layout we "
                         "don't know (e.g. DMG MORI MDC). Accepts an IP not in config; add --port (else tries 4840, 4848).")
    ap.add_argument("--fetch-plc", metavar="MACHINE_ID",
                    help="Heidenhain: copy the PLC text files (messages, symbols) once, read-only, to data/plc_<id>/")
    ap.add_argument("--probe-files", metavar="MACHINE_ID",
                    help="program transfer check, READ-ONLY: list the drives/folders the control offers and exit")
    ap.add_argument("--opcua-rights", metavar="MACHINE_ID",
                    help="SINUMERIK: show the OPC UA user's access rights and exit")
    ap.add_argument("--probe-alarms", metavar="MACHINE_ID",
                    help="SINUMERIK: which objects send alarm events (read-only); with --listen N also subscribe "
                         "for N seconds and print the alarm events")
    ap.add_argument("--listen", type=float, default=0.0, help="with --probe-alarms: seconds to listen")
    ap.add_argument("--opcua-grant", nargs=2, metavar=("MACHINE_ID", "RIGHT"),
                    help="SINUMERIK: give the configured OPC UA user a right, e.g. FsWrite (the user must be the "
                         "OPC UA admin or allowed to manage rights)")
    ap.add_argument("--fanuc-card-send", nargs="+", metavar=("MACHINE_ID", "NAME"),
                    help="test: send a tiny test program to a FANUC memory card, read it back and compare")
    ap.add_argument("--fanuc-card-fetch", nargs=2, metavar=("MACHINE_ID", "FILE"),
                    help="read-only test: fetch one file from a FANUC memory card (CF_TEXT)")
    ap.add_argument("--probe-tools", metavar="MACHINE_ID",
                    help="read-only: which tool data (current tool, tool life) the control offers")
    ap.add_argument("--fanuc-card-test", nargs="+", metavar=("MACHINE_ID", "N"),
                    help="FANUC test, READ-ONLY: read the first N entries (default 1) of the memory card file list "
                         "with cnc_rdmcdfinfo. Asks for confirmation; not used by the monitor or the dashboard.")
    ap.add_argument("--db-stats", action="store_true",
                    help="read-only: size of the database, rows and bytes per table, how much it grows per day")
    ap.add_argument("--doctor", action="store_true",
                    help="read-only check of this installation (Python, packages, config, FANUC library, port, "
                         "machines reachable). Exit code 0 = no problems")
    ap.add_argument("--json", action="store_true", help="with --doctor: print the result as JSON")
    ap.add_argument("--no-connect", action="store_true", help="with --doctor: don't try to reach the machines")
    ap.add_argument("--add-machine", metavar="ID", help="add a machine to config.toml (with --control and --host)")
    ap.add_argument("--control", choices=["fanuc", "siemens", "heidenhain", "mtconnect", "dmgmdc", "haas", "bambu"], help="with --add-machine (and --probe)")
    ap.add_argument("--host", help="with --add-machine: IP address (MTConnect: also a full URL)")
    ap.add_argument("--port", type=int, help="with --add-machine: only if not the control's usual port")
    ap.add_argument("--name", help="with --add-machine: name shown on the dashboard (default: the ID)")
    ap.add_argument("--serial", help="Bambu Lab: printer serial number (with --add-machine or --probe)")
    ap.add_argument("--access-code", dest="access_code", help="Bambu Lab: LAN access code (with --add-machine or --probe)")
    ap.add_argument("--set-admin-password", action="store_true",
                    help="set a new password for the dashboard's Settings page (also when it was forgotten)")
    ap.add_argument("--clear-alarms", metavar="MACHINE_ID",
                    help="delete one machine's alarm history (stop the monitor first, or it re-logs the open ones)")
    ap.add_argument("--fix-reset-aborts", metavar="MACHINE_ID",
                    help="reclassify past COMPLETED cycles that ended by RESET as ABORTED for one machine "
                         "(cold-start cleanup for a machine that has a part counter, e.g. a new DMG MDC machine)")
    ap.add_argument("--merge-split-cycles", action="store_true",
                    help="repair history: merge 'counted before program end' fragments, mark partially seen cycles")
    args = ap.parse_args()

    os.makedirs(os.path.join(HERE, "data"), exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    fh = logging.handlers.RotatingFileHandler(os.path.join(HERE, "data", "monitor.log"),
                                              maxBytes=5_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(sh)
    root.addHandler(fh)
    # protocol libraries are very chatty - only show their real problems
    for noisy in ("asyncua", "LSV2 Client", "pyLSV2"):
        logging.getLogger(noisy).setLevel(logging.ERROR)
    if args.doctor:
        from machine_monitor import doctor
        logging.getLogger().handlers = [fh]                 # keep the output clean (and valid JSON)
        sys.exit(doctor.main(HERE, args.config, args.json, not args.no_connect))

    if args.add_machine:
        if not (args.control and args.host):
            sys.exit("--add-machine needs --control and --host, e.g.: "
                     "python run.py --add-machine m14 --control fanuc --host 192.168.1.40")
        if not os.path.exists(args.config):
            with open(args.config, "w", encoding="utf-8") as f:
                f.write(NEW_CONFIG)
        from machine_monitor.settings import SettingsService
        logging.getLogger().handlers = [fh]
        vals = {"name": args.name or args.add_machine, "host": args.host, "port": args.port or ""}
        if args.serial:
            vals["serial"] = args.serial
        if args.access_code:
            vals["access_code"] = args.access_code
        try:
            SettingsService(args.config, os.path.join(HERE, "data"), None).save(
                {"id": args.add_machine, "new": True, "control": args.control, "values": vals})
        except ValueError as e:
            sys.exit(str(e))
        print(f"added {args.add_machine} to {args.config}. Test it: python run.py --probe {args.add_machine}. "
              "A running monitor picks it up after a restart (machines added in the dashboard start at once).")
        return

    if args.set_admin_password:
        from machine_monitor.admin import set_password
        if sys.stdin.isatty():
            import getpass
            pw = getpass.getpass("New admin password for the Settings page: ")
            if getpass.getpass("Same password again: ") != pw:
                sys.exit("the two passwords are not the same - nothing changed")
        else:
            pw = sys.stdin.readline().rstrip("\r\n")
        try:
            set_password(os.path.join(HERE, "data"), pw)
        except ValueError as e:
            sys.exit(str(e))
        print("admin password set - browsers that were logged in must log in again")
        return

    cfg_path = os.path.join(HERE, "config.demo.toml") if args.demo else args.config
    if not os.path.exists(cfg_path) and not args.demo and cfg_path == os.path.join(HERE, "config.toml"):
        # first start: an empty config, machines are added in the dashboard (Settings)
        with open(cfg_path, "w", encoding="utf-8") as f:
            f.write(NEW_CONFIG)
        logging.info("created %s - add machines in the dashboard (Settings) or see config.example.toml", cfg_path)
    if not os.path.exists(cfg_path):
        sys.exit(f"config not found: {cfg_path}  (copy config.example.toml to config.toml)")
    with open(cfg_path, "rb") as f:
        cfg = tomllib.load(f)
    # control type in any capitals ("FANUC", "Siemens"): the code compares lowercase; the dashboard shows it
    # in capitals anyway
    _lower_control(cfg)

    if args.browse:
        from machine_monitor.drivers.siemens_opcua import SiemensOpcUaDriver
        m = next((mm for mm in cfg.get("machine", []) if mm["id"] == args.browse), None)
        if m is None:
            m = {**cfg.get("defaults", {}), "id": "browse", "host": args.browse}
            logging.info("browsing OPC UA on %s (not in config) ...", args.browse)
        else:
            logging.info("browsing OPC UA on %s (%s) ...", m["id"], m.get("host"))
        ports = [m["port"]] if m.get("port") else (list(OPCUA_PROBE_PORTS) if not m.get("endpoint") else [None])
        d = None
        for p in ports:
            d = SiemensOpcUaDriver({**m, "control": "siemens", **({"port": p} if p else {})})
            try:
                d.connect()
                logging.info("browse | connected on port %s", p or "default")
                break
            except Exception as e:
                logging.info("browse | port %s: %s: %s", p or "default", type(e).__name__, e)
                d = None
        if d is None:
            sys.exit("could not connect to the OPC UA server")
        try:
            for line in d.browse_dump():
                logging.info("browse | %s", line)
        finally:
            d.close()
        return

    if args.probe:
        from machine_monitor.drivers import make_driver
        m = next((mm for mm in cfg.get("machine", []) if mm["id"] == args.probe), None)
        if m is None:                             # not a config id: treat the argument as an IP / host / URL
            control = (args.control or "mtconnect").lower()
            m = {**cfg.get("defaults", {}), "id": "probe", "name": args.probe, "control": control,
                 "host": args.probe}
            if args.port:
                m["port"] = args.port
            if args.serial:
                m["serial"] = args.serial
            if args.access_code:
                m["access_code"] = args.access_code
            logging.info("probing %s on %s (not in config) ...", control, args.probe)
        else:
            logging.info("probing %s (%s, %s) ...", m["id"], m.get("name"), m.get("control"))
        for noisy in ("LSV2 Client", "pyLSV2"):      # their warnings help when probing
            logging.getLogger(noisy).setLevel(logging.WARNING)

        class Live(list):          # print every probe line the moment it is produced
            def append(self, x):
                logging.info("probe %s | %s", m["id"], x)
                super().append(x)

            def extend(self, xs):
                for x in xs:
                    self.append(x)

            def __iadd__(self, xs):
                self.extend(xs)
                return self

        if hasattr(make_driver(m), "probe"):         # MTConnect: its own probe scans the common ports itself
            make_driver(m).probe(Live())
            return
        out = Live()
        control = m.get("control", "").lower()
        if args.port:
            ports = [args.port]
        elif control in ("siemens", "sinumerik", "opcua") and not m.get("endpoint"):
            ports = list(OPCUA_PROBE_PORTS)
        else:
            ports = [m.get("port")]                   # None -> the driver's own default port
        d = None
        for p in ports:
            cand = make_driver({**m, **({"port": p} if p else {})})
            try:
                cand.connect()
            except Exception as e:
                out.append(f"port {p or 'default'}: could not connect: {type(e).__name__}: {e}")
                cand.close()
                continue
            out.append("CONNECT OK" + (f" on port {p}" if p and len(ports) > 1 else ""))
            d = cand
            break
        if d is None:
            out.append("FAILED: no connection on port(s) " + ", ".join(str(p or "default") for p in ports))
            return
        try:
            out.append(repr(d.read()))
            # alarms/messages: 30 s live, so a message can be triggered (e.g. open the door) while it runs
            out.append("alarms/messages for 30 s (None = could not be read):")
            last = object()
            for _ in range(15):
                try:
                    a = d.read_alarms()
                except Exception as e:
                    a = f"ERROR {type(e).__name__}: {e}"
                raw = getattr(d, "last_alarm_raw", None)
                praw = getattr(d, "last_plc_raw", None)
                if a != last:
                    out.append(f"  alarms: {a}")
                    if raw is not None:
                        out.append(f"  raw:    {raw}")
                    if praw is not None:
                        out.append(f"  plc:    {praw}")
                    last = a
                time.sleep(2)
            if hasattr(d, "probe_extra"):
                out.append("PLC marker check (read-only):")
                d.probe_extra(out)
        except Exception as e:
            out.append(f"FAILED: {type(e).__name__}: {e}")
        d.close()
        return

    if args.probe_tools:
        from machine_monitor.tool_probe import probe
        m = next((m for m in cfg.get("machine", []) if m["id"] == args.probe_tools), None)
        if not m:
            sys.exit(f"no machine with id '{args.probe_tools}' in {cfg_path}")
        m = {**cfg.get("defaults", {}), **m}
        print(f"Tool probe on {m.get('name', m['id'])} ({m.get('control')}, {m.get('host')}) - read only.")
        if m.get("control") == "fanuc":
            print("FANUC: reads the current T code and the tool life groups. Run it with the machine idle.")
            if input("Type YES to continue: ").strip() != "YES":
                sys.exit("cancelled")
        try:
            probe(m)
        except Exception as e:
            sys.exit(f"probe failed: {e}")
        print("\ndone - nothing was written to the control.")
        return

    if args.fanuc_card_send:
        return fanuc_card_send(cfg, cfg_path, args.fanuc_card_send)
    if args.fanuc_card_fetch:
        return fanuc_card_fetch(cfg, cfg_path, args.fanuc_card_fetch)
    if args.fanuc_card_test:
        return fanuc_card_test(cfg, cfg_path, args.fanuc_card_test)

    if args.probe_alarms:
        from machine_monitor.drivers.siemens_opcua import SiemensOpcUaDriver
        m = next((m for m in cfg.get("machine", []) if m["id"] == args.probe_alarms), None)
        if not m or m.get("control") != "siemens":
            sys.exit(f"'{args.probe_alarms}' is not a SINUMERIK machine in {cfg_path}")
        try:
            print("\n".join(SiemensOpcUaDriver({**cfg.get("defaults", {}), **m}).probe_alarms(args.listen)))
        except Exception as e:
            sys.exit(f"failed: {e}")
        return

    if args.opcua_rights or args.opcua_grant:
        from machine_monitor.transfer import SiemensFiles
        mid = args.opcua_rights or args.opcua_grant[0]
        m = next((m for m in cfg.get("machine", []) if m["id"] == mid), None)
        if not m or m.get("control") != "siemens":
            sys.exit(f"'{mid}' is not a SINUMERIK machine in {cfg_path}")
        m = {**cfg.get("defaults", {}), **m}
        try:
            with SiemensFiles(m) as s:
                if args.opcua_grant:
                    right = args.opcua_grant[1]
                    print(f"GiveUserAccess({m.get('username')!r}, {right!r}) ->", s.grant(m.get("username", ""), right))
                print("rights of", repr(m.get("username")), "->", s.my_rights())
        except Exception as e:
            print(f"failed: {e}")
            try:
                with SiemensFiles(m) as s:
                    print("\nWhat this control offers under Objects (send this to whoever helps you):")
                    print("\n".join(s.tree()))
            except Exception as e2:
                print("cannot list the control's objects:", e2)
            sys.exit(1)
        return

    if args.probe_files:
        from machine_monitor.transfer import TransferService
        m = next((m for m in cfg.get("machine", []) if m["id"] == args.probe_files), None)
        if not m:
            sys.exit(f"no machine with id '{args.probe_files}' in {cfg_path}")
        m = {**cfg.get("defaults", {}), **m}
        svc = TransferService([m], None, os.path.join(HERE, "data"), cfg.get("transfer", {}))
        if not svc.supported(m):
            sys.exit("file transfer is not switched on for this machine (FANUC: needs transfer = \"read\" or \"send\")")
        print("sending:", "ON" if svc.can_send(m) else 'off (transfer = "send" turns it on)')
        try:
            with svc.session(m) as s:
                if hasattr(s, "drives"):
                    try:
                        print("drives reported by the control:", ", ".join(s.drives()) or "(none)")
                    except Exception as e:
                        print("drives reported by the control: cannot read -", e)
                    print("   ", getattr(s, "last_drive_raw", ""))
                roots = s.roots()
                for r in roots:
                    print(f"\n== {r['label']}  {r['path']}  {r['note']}")
                    try:
                        items = s.list(r["path"])
                        for e in items[:25]:
                            print(f"   {'[dir] ' if e['dir'] else '      '}{e['name']:<40} {e.get('size') or '':>10}"
                                  f"  {e.get('comment') or ''}")
                        print(f"   ({len(items)} entries)")
                    except Exception as e:
                        print(f"   cannot list: {e}")
        except Exception as e:
            sys.exit(f"cannot open a file session: {e}")
        return

    if args.fetch_plc:
        m = next((m for m in cfg.get("machine", []) if m["id"] == args.fetch_plc), None)
        if not m or m.get("control") != "heidenhain":
            sys.exit(f"'{args.fetch_plc}' is not a heidenhain machine in {cfg_path}")
        # the PLC code number comes from stdin, so it is not visible in the command line / shell history
        if sys.stdin.isatty():
            import getpass
            pw = getpass.getpass("PLC code number: ")
        else:
            pw = sys.stdin.readline().strip()
        from machine_monitor.plc_fetch import fetch_plc_files
        try:
            fetch_plc_files(m, pw, os.path.join(HERE, "data"))
        except Exception as e:
            logging.error("fetch-plc %s failed: %s: %s", m["id"], type(e).__name__, e)
            sys.exit(1)
        return

    if args.db_stats:
        db = cfg.get("server", {}).get("database", "data/monitor.db")
        db_stats(db if os.path.isabs(db) else os.path.join(HERE, db))
        return

    if args.clear_alarms:
        db = cfg.get("server", {}).get("database", "data/monitor.db")
        db = db if os.path.isabs(db) else os.path.join(HERE, db)
        n = Store(db).clear_alarms(args.clear_alarms)
        logging.info("done - %d alarm row(s) deleted for %s", n, args.clear_alarms)
        return

    if args.fix_reset_aborts:
        db = cfg.get("server", {}).get("database", "data/monitor.db")
        db = db if os.path.isabs(db) else os.path.join(HERE, db)
        rows = Store(db).reset_cycles_to_aborted(args.fix_reset_aborts)
        for r in rows:
            logging.info("reclassified COMPLETED->ABORTED: %s  %s  %.0fs",
                         time.strftime("%Y-%m-%d %H:%M", time.localtime(r["start_ts"])),
                         r.get("program"), r.get("duration_s") or 0)
        logging.info("done - %d reset cycle(s) reclassified as aborted for %s", len(rows), args.fix_reset_aborts)
        return

    if args.merge_split_cycles:
        db = cfg.get("server", {}).get("database", "data/monitor.db")
        db = db if os.path.isabs(db) else os.path.join(HERE, db)
        done = Store(db).merge_split_cycles()
        per = {}
        for mid, prog, *_ in done:
            per[(mid, prog)] = per.get((mid, prog), 0) + 1
        for (mid, prog), n in sorted(per.items()):
            logging.info("merged %d split cycles: %s %s", n, mid, prog)
        logging.info("done - %d fragments merged into their part", len(done))
        part = Store(db).mark_partial_cycles()
        for mid, prog, ts in part:
            logging.info("marked partial (monitor started/reconnected mid-part): %s %s %s", mid, prog,
                         time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)))
        logging.info("done - %d cycles marked partial", len(part))
        return

    server = cfg.get("server", {})
    db = server.get("database", "data/monitor.db")
    if not os.path.isabs(db):
        db = os.path.join(HERE, db)
    fresh_demo = args.demo and not os.path.exists(db)
    store = Store(db)
    defaults = cfg.get("defaults", {})

    rt = Runtime(cfg_path, cfg, store)
    for m in cfg.get("machine", []):
        if not m.get("enabled", True):
            continue
        w = MachineWorker(m, defaults, store)
        if fresh_demo and m.get("control") == "simulator":
            logging.info("generating %.0f h of simulated history for %s ...", args.backfill_hours, m["id"])
            w.backfill(args.backfill_hours)
        rt.workers[m["id"]] = w
    workers = list(rt.workers.values())
    data_dir = os.path.join(HERE, "data")
    if not args.demo:
        handover = load_handover(data_dir)       # parts open when the previous run stopped (deploy, reboot)
        for w in workers:
            w.take_over(handover.get(w.id))
    for w in workers:
        w.start()

    # systemd stops the service with SIGTERM (deploy, reboot): stop like Ctrl+C, so the open parts are saved
    import signal

    def _term(signum, frame):
        raise KeyboardInterrupt
    try:
        signal.signal(signal.SIGTERM, _term)
    except (ValueError, OSError):
        pass

    def resource_watch():
        while True:
            try:
                fds = len(os.listdir("/proc/self/fd")) if os.path.isdir("/proc/self/fd") else -1
            except OSError:
                fds = -1
            logging.info("resources: %s open files, %d threads", fds if fds >= 0 else "?", threading.active_count())
            time.sleep(1800)
    threading.Thread(target=resource_watch, daemon=True, name="resource-watch").start()

    def daily_summary():
        """Month/year views read a per-day summary. Fill it in the background: the first run after an
        update summarises the whole history (can take a few minutes on a Pi), then just the new day."""
        while True:
            try:
                t = time.time()
                n = store.refresh_daily()
                if n:
                    logging.info("daily summary: %d day(s) summarised in %.1f s", n, time.time() - t)
            except Exception as e:
                logging.warning("daily summary failed: %s", e)
            time.sleep(600)
    threading.Thread(target=daily_summary, daemon=True, name="daily-summary").start()

    host, port = server.get("host", "0.0.0.0"), int(server.get("port", 8080))
    from machine_monitor import __version__
    from machine_monitor.plc_fetch import PlcJobs
    from machine_monitor.transfer import TransferService
    from machine_monitor.admin import Admin
    from machine_monitor.settings import SettingsService
    from machine_monitor.notify import Notifier
    from machine_monitor.home_assistant import HomeAssistantPublisher
    active = [m for m in cfg.get("machine", []) if m.get("enabled", True)]
    rt.plc_jobs = PlcJobs(active, os.path.join(HERE, "data"))
    rt.transfers = TransferService([{**defaults, **m} for m in active], store, os.path.join(HERE, "data"),
                                   cfg.get("transfer", {}))
    rt.settings = SettingsService(cfg_path, os.path.join(HERE, "data"), Admin(os.path.join(HERE, "data")),
                                  rt.reload)
    notifier = None
    ha_pub = None
    if not args.demo:
        notifier = Notifier(store, data_dir, active=lambda: list(rt.workers)).start()
        ha_pub = HomeAssistantPublisher(store, data_dir, active=lambda: list(rt.workers), version=__version__)
        rt.ha_pub = ha_pub
        ha_pub.start()
    srv = serve(store, host, port, rt.plc_jobs, rt.transfers, server.get("source_url"), rt.settings, defaults,
                notifier, ha_pub=ha_pub)
    logging.info("dashboard on http://%s:%d  (%d machines)", "localhost" if host == "0.0.0.0" else host, port,
                 len(workers))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)     # a second stop signal ends it the hard way
        if ha_pub is not None:
            try:
                ha_pub.stop()
            except Exception as e:
                logging.warning("home assistant publisher stop failed: %s", e)
        ws = list(rt.workers.values())
        for w in ws:
            w.stop_evt.set()
        deadline = time.time() + 15
        for w in ws:
            w.join(max(0.1, deadline - time.time()))       # finish the poll in progress, close the connection
        if not args.demo:
            try:
                n = save_handover([w for w in ws if not w.is_alive()], data_dir)
                logging.info("stopped - %d open part(s) saved for the next start", n)
            except Exception as e:
                logging.warning("open parts not saved: %s", e)
        srv.server_close()


if __name__ == "__main__":
    main()
