# Technical reference

The details behind the dashboard: what each control needs, how parts are detected, what the settings write to
`config.toml`, storage and the API. For a step-by-step installation see [How to set up](SETUP.md); for daily use
see the [User manual](MANUAL.md). Working on the code (or with an AI assistant)? Start with
[AI_HANDOVER.md](../AI_HANDOVER.md) and [AGENTS.md](../AGENTS.md).

Quick start without machines: double-click `demo.bat` (or `python run.py --demo`), then http://localhost:8080 (simulated machines with
two days of history).

## Real machines

1. **Windows: double-click `install.bat`** (or `install.bat --yes` from a script / AI agent - no questions).
   It installs Python 3.11+ if missing (winget), creates `.venv` with the packages, runs `--doctor`, and can
   add a start at logon (`--autostart`; remove with `--remove-autostart`). Other systems: Python **3.11+**,
   `python -m venv .venv`, `.venv/bin/pip install -r requirements.txt`.
2. `start.bat` (or `python run.py`). The first start creates an empty `config.toml`.
3. Add machines in the dashboard (**⚙ Settings**, see below), with
   `python run.py --add-machine m1 --control fanuc --host 192.168.1.21`, or by copying `config.example.toml`
   to `config.toml`. FANUC on Windows: FANUC's FOCAS2 DLLs in `FOCAS\` (found there automatically).
4. **Check**: `doctor.bat` / `python run.py --doctor` (`--json` for scripts; exit code 0 = no problems):
   Python, packages, config, FANUC library, data folder, port, admin password and whether every machine
   answers on its port. Read-only.

AI agents: see **`AGENTS.md`** (install, checks, and the safety rules for real machines).

### Raspberry Pi (permanent installation)

Raspberry Pi 4 with **Raspberry Pi OS Lite (32-bit)** - 32-bit is required for the FANUC library
(`FOCAS/libfwlib32-linux-armv7.so.1.0.5`, included - FANUC allows the Linux library to be redistributed; the
Pi 4's 64-bit kernel is fine). The Windows folder stays the
master copy; the Pi never needs access to the PC. Address of the Pi: `pi\pi_settings.local.bat` (not in Git; `pi\pi_settings.bat` holds only a placeholder).

| on the PC | what it does |
|---|---|
| `setup_pi.bat` | once: SSH key (no more passwords), upload, optionally copy the history database, install (Python, service that starts on boot, nightly backup at 02:15 keeping 14 days) |
| `deploy.bat` | send the current version incl. `config.toml` to the Pi, restart, show the log. The Pi keeps its `data\` |
| `tools\rollback_pi.bat` | back to the version before the last deploy |
| `tools\logs_pi.bat` | status + log of the Pi (copied to `data\monitor_pi.log`) |
| `tools\probe_pi.bat m9` | `--probe` for one machine, run on the Pi |
| `tools\probe_ip_pi.bat 192.168.1.45 siemens` | `--probe` for an IP **not in config** (control + optional port); OPC UA tries 4840 and 4848 |
| `tools\backup_pi.bat` | copy the newest nightly database backup to `backups\` on the PC |

One `config.toml` serves both: on Linux a Windows `fwlib_path` is ignored and the right `.so` is picked
automatically. Only ONE monitor may run at a time (Siemens allows few OPC UA sessions) - stop `start.bat`
on the PC once the Pi runs. Dashboard: `http://<pi-address>:8080`.

### Per control

| Control | What it needs | Main program from | Part finished signal |
|---|---|---|---|
| Siemens 840D sl / ONE / 828D | OPC UA option enabled, user with read rights, port 4840 | `/Channel/ProgramInfo/selectedWorkPProg` | `actParts` / `totalParts` (whichever is enabled), `oldProgNetTimeCounter` |
| Heidenhain TNC 530/620/640/TNC7 | LSV2 port 19000, DNC option (#18) | program stack *main* | status **FINISHED** / **CANCELLED** |
| Fanuc 0i/16i/18i/30i/31i | FOCAS2 Ethernet (port 8193), FANUC FOCAS2 library (part no. A02B-0207-K737) | `cnc_pdf_rdmain` or `cnc_rdprgnum.mdata` | part counter macro #3901 |
| Bambu Lab X1C, H2D (P1S / P1P / A1 untested) | Local MQTT over TLS (port 8883), Serial Number & LAN Access Code (no extra packages) | `subtask_name` (or `gcode_file`) | `gcode_state` **FINISH** / **FAILED** |

**Testing an IP not yet in config**: `python run.py --probe <ip> --control <siemens|mtconnect|fanuc|heidenhain|dmgmdc|haas|bambu> [--port N]` (or `tools\probe_ip_pi.bat <ip> <control> [port]`). For Siemens OPC UA, leaving the port off tries 4840 then 4848. For Bambu Lab, add `--serial <SN> --access-code <CODE>`.

**Listing a whole OPC UA server** (when the node layout is unknown, e.g. a DMG MORI MDC / IoTconnector that doesn't use the native SINUMERIK paths): `python run.py --browse <ip>` (or `tools\browse_opcua_pi.bat <ip>`) prints every NodeId, name and value. DMG MDC exposes its own address space (`Channelinformation/ExecutionState`, `OverallTimerAndCounter/PartCounter`, `MessagesAndAlarms/...`) rather than `/Channel/State/...`.

**Siemens**: `python run.py --probe <id>` (or `tools\probe.bat <id>`) tests login, security and every value and writes the result to `data\monitor.log`. Verified on DN Solutions DNM6700/NHP5000: `chanStatus` 1 = active, `workPNameLong` is only the workpiece folder, umati not offered. Otherwise check the node paths with UaExpert (free from Unified Automation). They can differ slightly by software version. Override them in `[machine.nodes]`.
**Fanuc**: the part counter must count on M30 (parameter 6700/6710). If counting is switched off, the system falls back to reset detection.
**DMG MORI MDC** (`control = "dmgmdc"`): DMG MORI machines with an IoTconnector / CELOS expose a *Machine Data Connector* OPC UA server (port 4840) with their own, control-independent address space - not the native SINUMERIK/FANUC paths. Read-only, one OPC UA read per second: ExecutionState, ControllerMode, CurrentNcProgram, NumberOfActiveTool (+ ToolName), PartCounter, EmergencyStop and the active-alarm list. Anonymous login, usually unencrypted. Use it when `--browse <ip>` shows nodes under `.../ChannelInformation` and `.../OverallTimerAndCounter` instead of `/Channel/State/...`. Multi-channel: set `channel = 2`. Verified on a CLX 450TC (MDC 2.22.4).

**Haas** (`control = "haas"`) - one control type, two connections, both read-only. Choose with `protocol` (dashboard: *Connection*). Both were tested step by step on a VF-3SS with NGC 100.22 (Dec 2026): [HAAS_TEST_PLAN.md](HAAS_TEST_PLAN.md) has every test and what each connection reported.
- **`protocol = "mtconnect"`** - **recommended on an NGC**: the NGC's **built-in MTConnect agent** (Settings > Network > MTConnect ON), port empty = `8082`, driver `haas_mtconnect.py` (the MTConnect driver plus the Haas differences). State, M30 part counter (`M30Counter1`), main and running program, tool in the spindle (from the `Pocket` list), alarm number and text (`ActiveAlarms`), M00/M01 stops (the `ThisCycle` timer stops). It came through a network drop without trouble. Use `control = "haas"`, not `control = "mtconnect"`: the plain MTConnect driver shows a Haas as paused after every program and never counts a part.
- **`protocol = "mdc"`** (default) - **Machine Data Collection, Q-commands**, port = Setting 143 (empty = `5051`): `?Q500` (program and status: IDLE, `STATUS BUSY`, FEED HOLD, DOOR HOLD, SINGLE BLOCK STOP, ALARM ON), `?Q402` (M30 part counter #1), `?Q104` (mode), `?Q201` (tool), `?Q600` of macros #3023 (part timer: stops at M00/M01), #3024 (last cycle time) and #4115 (program running now), one question at a time, about once per second. Works on the **classic control** too (Setting 143 ON, RS-232 + a serial to Ethernet converter in raw TCP server mode). Limits found on the NGC:
  - **No alarm number or text** - only "alarm" (no Q-command or macro variable has it).
  - The selected program is only named when its file name is an O number (`O01234.nc`); while running, the program comes from #4115.
  - **One client at a time**: a second connection is accepted, but the two get each other's answers. Don't run a probe, another monitor or another Q-command tool against the same machine.
  - **After a network drop the control can stop answering** (it still accepts the connection) until Setting 143 is set to 0 and back; Reset doesn't help. The connection error says so.
- Port 8082 belongs to the MTConnect agent and 9090-9999 to the control: with `protocol = "mdc"` the connection test says so.
- Test: `python run.py --probe <ip> --control haas [--port 5051]` (or `tools\probe_ip_pi.bat <ip> haas`) prints every Q-answer, 30 s of live status words, and whether the MTConnect agent on 8082 answers. `tools/haas_record.py <ip>` logs both connections side by side (and what the cycle engine makes of each) while someone works at the control.

**MTConnect** (`control = "mtconnect"`): any machine with an MTConnect agent (DMG MORI CELOS/MDC, Okuma, Mazak, or an adapter + agent). Read-only HTTP to `/current` once per second: Execution, ControllerMode, Program (MAIN/ACTIVE), PartCount, ToolNumber, Block, EmergencyStop and Conditions (shown as alarms). `--probe <id>` finds the agent's port and lists every data item it offers. Experimental - not yet verified on a real machine.

**Bambu Lab** (`control = "bambu"`, port `8883`): connects directly to the printer's local MQTT broker over TLS using a built-in zero-dependency MQTT 3.1.1 client (no extra `pip` packages). Strictly read-only: subscribes to `device/<serial>/report` and sends a single read-only `pushall` status sync on connect - the only message it ever sends to the printer (`pushall = false` turns it off). Needs `host` (printer IP), `serial` (*Settings > Device*) and `access_code` (X1/H2: *Settings > LAN Mode* or *Network*, P1: *Settings > WLAN*, A1: *Settings > LAN Only Mode*; read-only monitoring works with **LAN-Only mode off**, keeping Bambu Cloud / Bambu Handy active).
- **Prepare / Warm-up**: `PREPARE`, `SLICING` and pre-print stages before layer 1 (heating, homing, auto bed leveling, nozzle cleaning, vibration/lidar/extrusion calibration) are recorded as **Warm-up** and excluded from print cycle time (`prepare_stages = true`, default).
- **Cycles, tools & alarms**: `FINISH` closes a cycle as `COMPLETED` and `FAILED` as `ABORTED`; active AMS slot (`A1-1`..`A4-4`) or external spool (`EXT`) is tracked as the active tool (`read_tool = true`); HMS alerts (`HMS_XXXX-XXXX-XXXX-XXXX`) and `print_error` codes are shown in the machine detail view's alarms panel (as the code: Bambu's descriptions are not shipped). The enlarged machine card also displays live print progress, layer count, ETA and nozzle/bed/chamber temperatures.
- Test: `python run.py --probe <ip> --control bambu --serial <SERIAL> --access-code <CODE>` (or `python run.py --probe <id>` once added in Settings / `config.toml`).

## How start/end is detected (sub-programs and M-code macros)

The program name the control is executing right now is **not** used to split cycles. During `M6 → O9001`, `M98 P8000`, `CALL PGM`, `L6`, `CYCLE800`… it changes, but that is still the same part. Instead:

- **Start**: the channel goes to *running* in AUTO mode while no cycle is open.
- **Stays in the cycle**: sub-programs, macros, feed hold, M0/M1, alarms, switching to JOG to clear chips, short network drops (< 2 min). Sub-programs are only recorded as "sub-programs seen".
- **End**, using the strongest signal available:
  1. part counter goes up (Fanuc #3901, Siemens actParts)
  2. program-end counter goes up (Siemens, M30/M2)
  3. program status FINISHED (Heidenhain)
  4. CANCELLED (Heidenhain) → *aborted*
  5. control stays in RESET for 5 s → *completed* or, if the machine normally gives signal 1–3 but didn't this time, *aborted*
- **Program name**: the control's own main program where available. Otherwise the first program at cycle start, skipping names matching `subprogram_patterns` (O9xxx, L…, CYCLE…, TOOL_CHANGE), is kept for the whole cycle and marked *(latched)* in the log.
- **Counter before the program end** (e.g. Lynx: counted, then the door opens, then M30): the cycle stays open until the program really ends, so the part is one cycle. If the program keeps running for `counter_end_window_s` (30 s) after the count - an **M99 loop / bar feeder** - the cycle is split exactly at the counter moment and a new one continues. History from before this fix: `python run.py --merge-split-cycles` (`tools\fix_history_pi.bat`).
- **Warm-up programs**: per machine (Settings page, or `warmup_programs = ['^O?9000$']` in `config.toml`).
  While one runs in automatic mode the timeline shows *Warm-up*: no cycle, no part, not counted as running time.
- **Alarms that mean "waiting for the operator"**: some machines keep reporting the program running while they wait
  for an answer (e.g. a HEIDENHAIN PLC message `PLC 215 Correct tool in spindle ?`). List those per machine
  (Settings page, or `operator_alarms = ["PLC 215"]`): whole words, any case, matched against the alarm's number and
  text. While one is active the machine shows *Waiting for operator* with the message; inside a part that time is
  waiting, not machining time. Other alarms stay display only.
- **Waiting for robot / operator**: per machine (Settings page, or `[[machine.wait]]` in `config.toml`), rules mark program names (e.g. a robot handshake macro `O9022` or a robot load program `LOAD_PRODUCT_0.H`) as waiting. The timeline shows *Waiting for robot* and *Waiting for operator* separately; that time is never counted in the cycle time (`action = "end"`: the part is done when the wait starts, `"pause"`: wait inside the cycle). The cycle log shows the waiting time and the time spent per sub-program/macro.
- **M00/M01 = waiting for operator**: per machine, `m00_waiting = true` (Settings: *M00/M01 stop = waiting for operator*). A stop the driver recognises as a programmed M00/M01 then shows as *Waiting for operator* instead of *Paused*; the part stays open and the time counts as waiting. Feed hold stays *Paused*. Recognised on FANUC (PMC signals DM00/DM01, needs `read_m00_signals`), MTConnect (`PROGRAM_STOPPED` = M00, `OPTIONAL_STOP` = M01) and Haas (both connections: the part timer stands still while the program is active). Not on SINUMERIK and HEIDENHAIN: they report an M00 the same as an NC stop.
- **Pallet machines (Siemens)**: `[machine.cycle_signal] block_regex = '\bM0?60\b'` ends the cycle at the M60 block and shows the clearance wait as *Waiting for operator*.
- **Partial cycles**: a part that was already running when the monitor started or reconnected is logged as **Partial**: it counts as a part, but not for cycle-time statistics. `--merge-split-cycles` (`tools\fix_history_pi.bat`) also marks such cycles in older history.
- **Restarts (`deploy.bat`, reboot, a machine's settings saved)**: on a clean stop the monitor saves the part each machine has open (`data/handover.json`) and continues it after the restart - when the gap is under 3 minutes, the same program is running, no part counter rose and the next part could not have started yet (from the usual start-to-start time). The gap counts as the state it was in. Otherwise the saved part is stored as Partial (a part, unless a part counter shows it was reset). After a power cut parts are still Partial.
- **Noise**: cycles with less than 3 s actual running time are ignored.

## Settings page (machines in the browser)

**⚙ Settings** (top right) adds, changes and removes machines: name, control, IP address/port, login, program
transfer (off / browse + fetch / + send), the control-specific options, and the *waiting for robot/operator*
rules (type a program name such as `9021` or `LOAD_PRODUCT_0.H`; a regular expression also works).
*Test connection* tries the values before saving. After *Save* only that machine reconnects; the others keep
running.

- **Admin password**: chosen on the first visit to the page, stored hashed in `data/admin.json`. Forgotten?
  `tools\reset_admin_pi.bat` (or `python run.py --set-admin-password` on the monitor) sets a new one and logs out
  every browser.
- Changes are written to **`config.toml`**, line by line: comments and everything the page doesn't show
  (OPC UA node overrides, cycle signals, transfer folders, `[defaults]`) stay as they are. The previous
  version is kept in `data/config_backup/` (last 20). Passwords are never sent back to the browser.
- **Raspberry Pi**: `deploy.bat` keeps a `config.toml` that was changed in the dashboard and copies it back to
  the PC afterwards (your PC's version is kept as `config.toml.before_deploy`). If it was changed on both, the
  dashboard version wins and the deploy says so.
- `[defaults]`, `[server]` and `[transfer]` (PIN, backups) are still edited in `config.toml` (restart needed).

### E-mail notifications
Settings page → **✉ E-mail notifications**. One e-mail when a problem starts, not again while it lasts:
- **every new alarm** except the ones on the *Don't e-mail* list (so a new kind of problem is never missed); door / guard open alarms are skipped by default ("Skip door open");
  DMG `M:` messages are skipped by default; the same alarm at most once per cooldown (30 min);
- **waiting for the robot / the operator** longer than N minutes (10), **offline** longer than N minutes (30).
**When**: always, only outside working hours, or only during them (working days + start/end time; an end before
the start is a night shift past midnight). A problem still there when the window opens - e.g. a machine left in
alarm at the end of the day - is e-mailed at that moment.
Each e-mail has the machine, program, tool and a link to the machine on the dashboard; *Last e-mails* shows what
was sent and any error. **Send test e-mail** checks the setup.

Mail server: by default **Microsoft 365 direct send** - port 25, STARTTLS, no login, server
`<domain-with-dashes>.mail.protection.outlook.com` from the sender's domain. 365 accepts it from the building's
own public IP and only delivers to addresses in the own domain. Any other SMTP server (with login) can be set
under *Mail server*. Settings are stored in `data/notify.json` on the monitor.

### Programs: default folder and the server's program folder
Per machine, in Settings (machines with program transfer):
- **Default folder on the control** - opened first in *Programs*, as its folder line shows it, e.g.
  `TNC:\nc_prog\BMO\` or `//CNC_MEM/USER/PATH1/`. Empty = where the selected program is.
- **Program folder on the server** - where this machine's programs wait to be sent, e.g.
  `N:\Programma's DVF5000-BMO`. *Programs* then lists that folder (newest first, filter, sub-folders) with a
  **Send →** button per file: it goes to the folder open on the left, with the same PIN, protected/in-use checks
  and backup of a replaced program as an uploaded file. The server's files are only read.
  - Monitor on a **Windows PC**: `N:\...` works as it is (the monitor runs as the logged-in user).
  - Monitor on a **Raspberry Pi**: run `tools\mount_share_pi.bat` once per drive letter. It asks the share path
    (`\\SERVER\share`, what `net use` shows for N:), a user and the password, mounts it **read-only** at
    `/mnt/n` and keeps it mounted after a reboot. The password is stored only on the Pi, in a root-only file.
    `N:\...` then maps to `/mnt/n/...` by itself; another place can be set with
    `[transfer] drives = { "N:" = "/media/programs" }`.

## Alarms & messages (machine detail view)

Click a machine: below the status and parts charts, **Alarms & messages** shows what is active on the control right now, how often each alarm occurred in the selected period and for how long, and a list of every occurrence. This is **for information only** - alarms never change the machine state or the cycles.

- **Fanuc**: CNC alarms (`SV0401`, `PS0011`, `EX1001` …) via `cnc_rdalmmsg2` (older series: `cnc_rdalmmsg`) and operator messages (`MSG 2010`, #3006 / PMC messages) via `cnc_rdopmsg`.
- **Heidenhain**: the error window via LSV2 (pyLSV2 `get_error_messages`) - **iTNC 530 only**. TNC 640/620/TNC7 don't support this request over LSV2; there the section says alarms can't be read (would need the Heidenhain OPC UA option).
- **Siemens**: OPC UA Alarms & Conditions (best effort: if the control doesn't send them, the view says so).

**Heidenhain PLC messages (TNC 640/620/TNC7)**: in the machine detail view, *PLC message files* → enter the control's PLC code number → *Copy from control*. The monitor copies the PLC text files (message table, texts, symbols) once, read-only, to `data/plc_<id>/` on the monitor. They tell which PLC marker belongs to which message (e.g. "door open"), so the monitor can read just those markers. `tools\get_plc_files_pi.bat m1` copies them from the Pi to the PC if you want to look at them.

Read every 5 s (`alarm_poll_s`); switch off per machine with `alarms = false`.

**Limitation**: a control that gives *only* a program name (no counter, no status) can't tell an aborted program from a finished one. Those cycles are logged as completed.

Thresholds are in `[defaults]` in the config. Scenario tests: `python -m unittest discover tests`.

## Tools and tool life

The card of a selected machine shows the tool in the spindle; the detail view lists **Tools in <program>**
(median running time per tool per part, from the last 10 finished parts). Tool life is shown only where the
**control** manages it - there is no manual counting.

**HEIDENHAIN**: a part can start while the tool's CUR_TIME is below TIME2 (the control checks TIME2 only at TOOL
CALL - a tool in the spindle keeps cutting) and must not take it past TIME1; *parts left* is counted that way.

**Tool life used up**: when the machine stands still in automatic and the program's tool life is used up (e.g.
FANUC message *TOOL LIFE COUNT END ALARM*), it shows as *Waiting for operator: tool change* instead of
stationary.

**When the tool life runs out**: next to *parts left* the card shows *out ≈ 14:35* while the machine is producing:
the rest of the current part + the remaining parts x the usual time from one part start to the next (median of the
last part starts of that program, so robot loading and other time between parts is included; being a median, an
occasional break does not count). When the machine is not producing it shows how much production time is left instead.

- **Fanuc**: the tool in the spindle from macro `#4120`. With tool life management (e.g. `T0199` = group 1) the
  monitor reads the groups (life, counter, sister tools) at the end of a part and shows *parts left* for the program.
- **Siemens**: tool number and identifier (`actTNumber`, `actToolIdent`) with the normal values. Tools with
  **tool monitoring** on (piece count or time) are read at connect, at the end of every part for the tools it used
  (and once more 15 s later, as the control lowers the count at the end of the program). Piece count: *parts left*
  = the remaining count; a tool used up or locked on the control counts as 0. Switch off with `tool_life = false`.
- **Heidenhain**: the monitor asks the control once at connect whether it answers *tool in spindle*:
  - **yes** (e.g. iTNC 530): tool number from that request, name and life (`TIME1`/`TIME2`, `CUR.TIME`) read as
    single tool table fields - once per tool, and at the end of a part for the tools it used;
  - **no** (TNC 640): the PLC keeps the tool number in `DG_TOOL_IN_SPINDLE`; its address is taken from the
    machine's own PLC compiler output (`MainPgm.map` or `MainPgm.lst`) after *Copy from control* (see below), or
    set per machine with `tool_in_spindle = "D17032"`. Names and life come from `TNC:\table\tool.t`, read when
    connecting, at the start of a part after a setup, at the end of every part and for an unknown tool number.
    Tools swapped or a life reset in manual mode show their new life from the start of the next part.
- **MTConnect** (e.g. Okuma): the tool number from `ToolNumber` in `/current`; tool life from the agent's
  `/assets?type=CuttingTool` (`ToolLife` in minutes or part count, counting up or down; status *EXPIRED* counts
  as 0), read at connect and at the end of every part. First version, built from an Okuma sample.
- Life in minutes is turned into parts with the tool's usual time per part.

> **⚠ Machines with an external tool manager (e.g. Soflex on older Hermle machines with an extra tool
> magazine): untick *Read the tool in the spindle* for that machine** (`read_tool = false`). Such a system keeps
> the control's tool table in sync from outside. On a Hermle with Soflex, reading tool data from the monitor
> caused a communication error between the machine and Soflex, after which the magazine had to be emptied and
> loaded again. With tool reading off the monitor never touches the tool table (no tool, names or tool life);
> status, programs, parts, alarms and PLC messages are not affected. Machines whose magazine is managed by the
> control itself showed no problem. Try a new machine of this kind while the tool manager is idle.

`tools\probe_tools_pi.bat <id>` shows, read-only, what a control offers.

## Periods (weeks, months, years)

Next to the quick buttons (*Today*, *Last 8 h*, *Last 24 h*, *Last 7 days*) is one **📅 Period** button:
rolling periods (last 7/30/90 days, last 12 months), calendar periods (this/last week, month, quarter, year) or
any custom from–to range. **◀ ▶** step to the previous/next period of the same size (October → September,
week 46 → week 45, a day → the day before). The period is part of the address (e.g. `?period=2026-10`), so a
report can be bookmarked or shown on a shop-floor screen.

Periods longer than about a week show one bar per day in the timeline. These come from a **daily summary**
that the monitor builds in the background (the first start after an update summarises the existing history
once), so a whole year opens just as fast as a single day.

## Storage, and when to add a time series database

All history is stored in one SQLite file (`data/monitor.db`): roughly 300–400 kB per day for 13 machines,
about 150 MB per year. For this kind of data (states, cycles, alarms) SQLite is the right tool, and nothing has to
be installed to try the system.

If you later want to log **continuous signals** - feed rate, spindle speed, spindle load, overrides, axis loads,
power - several times per second, add a **time series database** next to it for those signals (SQLite would
need 30–50 bytes per value; a time series database 1–3 bytes, plus automatic averaging and clean-up):
**TimescaleDB** (PostgreSQL extension, one SQL database for everything) or **VictoriaMetrics** (light, signals
only). Note: the Raspberry Pi runs 32-bit because the FANUC FOCAS library only exists as 32-bit for ARM; most
time series databases need a 64-bit system (e.g. a small x86 PC). See `AI_HANDOVER.md` section 5d.

## Home Assistant (MQTT Auto-Discovery)

Built-in Home Assistant integration via **MQTT Auto-Discovery** — no custom component, HACS add-on, or extra Python package required.

### Architecture

- **`machine_monitor/mqtt_client.py`**: minimal, zero-dependency MQTT 3.1.1 client written with Python's standard library (`socket`, `ssl`, `struct`). Supports TCP and TLS (with optional self-signed certificate bypass for LAN brokers), `CONNECT` with username/password and Last Will & Testament (LWT), human-readable `CONNACK` errors, `PUBLISH` (QoS 0 and QoS 1 with `PUBACK`, retain), `SUBSCRIBE` / `SUBACK`, keepalive `PINGREQ` / `PINGRESP`, incoming packet polling, and clean `DISCONNECT`.
- **`machine_monitor/home_assistant.py`**: `HomeAssistantPublisher` runs in a background daemon thread and is **strictly read-only** — it only reads from `Store` and never communicates with machine drivers or controls.
- **Demo mode**: disabled when running `python run.py --demo` (not started; API returns `{"available": false}`).
- **Publishing & reconnect**: checks every 1 s for immediate changes (state, program, alarm, active alarm text, parts today, waiting) and republishes all states every `publish_interval_s` (1–300 s, default `5`). Reconnects with exponential backoff (2 s to 60 s).
- **Live machine reconciliation**: adding, renaming, disabling, or removing a machine in Settings triggers `refresh_machines()`, which updates discovery payloads and clears retained discovery and state topics (empty retained payload) for removed or disabled machines.

### Storage & security

- Configuration is stored in **`data/home_assistant.json`** (atomic write, `chmod 0600` on POSIX) — never in `config.toml` or Git (`data/` is gitignored).
- The stored MQTT password is never returned to the browser (`password` is returned empty alongside `password_set: true/false`; send `clear_password: true` to clear it).
- Settings keys and defaults: `enabled` (`false`), `host` (`""`), `port` (`1883`), `tls` (`false`), `tls_insecure` (`false`), `username` (`""`), `password` (`""`), `base_topic` (`"cnc_monitoring"`), `discovery_prefix` (`"homeassistant"`), `publish_interval_s` (`5`), `shop_name` (`"CNC Shop"`), `dashboard_url` (`""`).

### MQTT topics

| Topic | Direction | QoS / Retain | Purpose |
|---|---|---|---|
| `<base_topic>/status` | publish | QoS 1, retained | Availability & LWT (`online` while connected, `offline` on clean stop or unexpected drop) |
| `<base_topic>/machine/<id>/state` | publish | QoS 0, retained | Per-machine JSON state payload (`<id>` sanitized to `[A-Za-z0-9_-]`) |
| `<base_topic>/shop/state` | publish | QoS 0, retained | Shop-wide summary & week record JSON payload |
| `<discovery_prefix>/<component>/cnc_monitoring/<object_id>/config` | publish | QoS 0, retained | Home Assistant MQTT Discovery config (`<component>` is `sensor` or `binary_sensor`; `<object_id>` is `<id>_<key>` or `shop_<key>`) |
| `<discovery_prefix>/status` | subscribe | QoS 0 | Listens for Home Assistant's `online` birth message to immediately republish availability, discovery, and state after a HA restart |

### Exposed entities

**Per-machine device** (`cnc_monitoring_<id>`, linked to the Shop hub via `via_device: cnc_monitoring_shop`, state topic `<base_topic>/machine/<id>/state`):

| Category | Key | Component | Name | Device / state class | Unit / payload |
|---|---|---|---|---|---|
| Live status & cycle | `state` | `sensor` | State | — | `Running`, `Setup / MDI`, `Warm-up`, `Paused`, `Waiting for operator`, `Waiting for robot`, `Stationary`, `Alarm`, `Offline` |
| Live status & cycle | `mode` | `sensor` | Mode | — | `AUTO`, `MDI`, `MANUAL`, `UNKNOWN` |
| Live status & cycle | `program` | `sensor` | Program | — | active/selected main program |
| Live status & cycle | `subprogram` | `sensor` | Subprogram | — | active sub-program (if different from `program`) |
| Live status & cycle | `cycle_elapsed` | `sensor` | Cycle Elapsed | `duration` / `measurement` | `s` |
| Live status & cycle | `cycle_progress` | `sensor` | Cycle Progress | `measurement` | `%` |
| Live status & cycle | `cycle_eta` | `sensor` | Cycle ETA | `timestamp` | UTC ISO-8601 |
| Live status & cycle | `running` | `binary_sensor` | Running | `running` | `ON` / `OFF` |
| Live status & cycle | `online` | `binary_sensor` | Online | `connectivity` | `ON` / `OFF` |
| Live status & cycle | `waiting` | `binary_sensor` | Waiting | `problem` | `ON` / `OFF` (attribute: `waiting_for`) |
| Production & utilization (today) | `parts_today` | `sensor` | Parts Today | `total_increasing` | `parts` |
| Production & utilization (today) | `completed_today` | `sensor` | Completed Cycles Today | `total_increasing` | `cycles` |
| Production & utilization (today) | `aborted_today` | `sensor` | Aborted Cycles Today | `total_increasing` | `cycles` |
| Production & utilization (today) | `utilization_today` | `sensor` | Utilization Today | `measurement` | `%` |
| Production & utilization (today) | `running_hours_today` | `sensor` | Running Hours Today | `duration` / `total_increasing` | `h` |
| Alarms | `alarm` | `binary_sensor` | Alarm | `problem` | `ON` / `OFF` |
| Alarms | `alarm_count` | `sensor` | Active Alarms | `measurement` | count |
| Alarms | `active_alarm` | `sensor` | Active Alarm | — | top active alarm text, or `"None"` |
| Tools & tool life | `tool` | `sensor` | Tool | — | tool name or `T<n>` (raw slot name on Bambu) |
| Tools & tool life | `tool_life_left` | `sensor` | Tool Life Left | `measurement` | `parts` (when managed by control) |
| Tools & tool life | `tool_life_expired` | `binary_sensor` | Tool Life Expired | `problem` | `ON` / `OFF` |

**Bambu Lab extras** (published on the machine device **only** when `control == "bambu"`):

| Key | Component | Name | Device / state class | Unit |
|---|---|---|---|---|
| `nozzle_temp` | `sensor` | Nozzle Temperature | `temperature` / `measurement` | `°C` |
| `bed_temp` | `sensor` | Bed Temperature | `temperature` / `measurement` | `°C` |
| `print_progress` | `sensor` | Print Progress | `measurement` | `%` |
| `current_layer` | `sensor` | Current Layer | `measurement` | — |
| `total_layers` | `sensor` | Total Layers | `measurement` | — |

**Shop hub device** (`cnc_monitoring_shop`, state topic `<base_topic>/shop/state`):

| Key | Component | Name | Device / state class | Unit / payload |
|---|---|---|---|---|
| `machines_total` | `sensor` | Machines Total | `measurement` | count |
| `machines_running` | `sensor` | Machines Running | `measurement` | count |
| `machines_waiting` | `sensor` | Machines Waiting | `measurement` | count |
| `machines_alarm` | `sensor` | Machines in Alarm | `measurement` | count |
| `machines_offline` | `sensor` | Machines Offline | `measurement` | count |
| `shop_parts_today` | `sensor` | Parts Today | `total_increasing` | `parts` |
| `week_running_hours` | `sensor` | Week Running Hours | `duration` / `total_increasing` | `h` |
| `week_record_hours` | `sensor` | Week Record Hours | `duration` | `h` |
| `week_record_beaten` | `binary_sensor` | Week Record Beaten | — | `ON` / `OFF` |

### Admin Web API

All Home Assistant endpoints require the `X-Admin-Token` header:

- `GET /api/home-assistant` — returns `{available, ...settings, password: "", password_set, status: {connected, last_publish_ts, last_error, published_machines}}`.
- `POST /api/settings/home-assistant` — validates, saves to `data/home_assistant.json`, wakes the publisher immediately, and returns the updated settings + status.
- `POST /api/settings/home-assistant-test` — tests TCP/TLS + MQTT `CONNECT` / `CONNACK` / `DISCONNECT` using the submitted (optionally unsaved) values without writing any retained topics.

## Files

```
run.py                     start (python run.py / --demo)
config.example.toml        template for your machines
machine_monitor/engine.py  cycle detection (control-independent)
machine_monitor/drivers/   siemens_opcua.py, heidenhain_lsv2.py, fanuc_focas.py, simulator.py
machine_monitor/store.py   SQLite (data/monitor.db)
machine_monitor/web.py     API + dashboard (static/index.html)
machine_monitor/mqtt_client.py     zero-dependency stdlib MQTT 3.1.1 client (TCP/TLS)
machine_monitor/home_assistant.py  Home Assistant MQTT Auto-Discovery publisher (read-only)
tests/test_engine.py       scenarios: macros, feed hold, M99 loops, aborts, network drops
tests/test_home_assistant*.py      MQTT client, HA discovery/state publisher & web API tests
install.bat, demo.bat, start.bat, doctor.bat, setup_pi.bat, deploy.bat    everyday scripts (Windows)
tools/                     helper scripts: probes, Pi maintenance, repairs (see tools/README.md)
pi/                        the Raspberry Pi side: install, deploy, rollback, backup, systemd units
docs/                      set-up guide, user manual, this reference, screenshots
```

API (JSON, for Excel/Power BI): `/api/search?q=<text>` (all history), `/api/overview`, `/api/timeline`, `/api/cycles`, `/api/programs`, `/api/cycles.csv`, all with `?from=<unix>&to=<unix>&machine=<id>`.
