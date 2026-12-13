# AI handover - CNC Machine Monitoring

**For an AI assistant helping someone install, adapt or extend this project. Read this first,
then docs/TECHNICAL.md and docs/MANUAL.md (user-level documentation).** Written at handover (Nov 2026), after the system had been
running in a real job shop with 13 machines (Siemens/SINUMERIK, HEIDENHAIN TNC, FANUC).

---

## 1. What it is

A small, self-hosted machine monitoring system for CNC machines:

- Polls each control once per second (Siemens via **OPC UA**, Heidenhain via **LSV2** = the DNC option,
  Fanuc via **FOCAS2**).
- Derives per machine a **state timeline** (Running, Setup/MDI, Paused, Waiting for operator, Waiting for
  robot, Stationary, Alarm, Offline) and **part cycles** (program name, start, end, cycle time, running /
  paused / waiting time, completed/aborted, sub-programs + time spent in each).
- Web dashboard (no internet/CDN needed): live machine cards, timeline (today / 8 h / 24 h / 7 days / a day),
  per-machine detail view (donut + bars of time per status, parts per program), cycle-time statistics and
  trend per program, cycle log, program search over the whole history, CSV export, JSON API.
- Pure Python (3.11+) + SQLite + standard library HTTP server. Runs on Windows or a Raspberry Pi 4.

## 2. The core idea (do not break this)

**The cycle is never derived from "the program name changed".** Many controls report the program that is
executing *right now* - during a sub-program (M98, CALL PGM, L6), an M-code/G-code macro (Fanuc O9xxx), a
cycle (CYCLE800) that name changes, but it is the same part. All cycle logic lives in one control-independent
place: `machine_monitor/engine.py` (`CycleEngine.update(sample)`). Drivers only translate their control into a
normalized `Sample` (`machine_monitor/model.py`).

- **Start**: channel RUNNING in AUTO (or UNKNOWN mode) while no cycle is open.
- **Stays open**: sub-programs, macros, feed hold, M0/M1, alarms, mode switch to JOG, network drops < 120 s.
- **End**, strongest signal first: part counter rises / program-end counter rises / program status FINISHED /
  CANCELLED (-> aborted) / NC end marker / wait rule "end" / channel in RESET for 5 s (fallback; classed
  ABORTED if this machine has ever produced a real completion signal, else COMPLETED) / offline > 120 s.
- **Main program name**: from the control when it reports one (preferred), else the first non-sub-program
  name seen at cycle start is "latched" (`subprogram_patterns` in config).
- **Counter before program end** (very common: part counted, then door opens, then M30): the cycle stays open
  until the program really ends. If the program keeps running for `counter_end_window_s` (30 s) after the
  count (M99 loop / bar feeder), the cycle is split exactly at the counter moment (`_split_at`).
- **Wait rules** (`[[machine.wait]]`): program names or blocks that mean "waiting for robot/operator".
  `action="end"`: part done when the wait starts (robot load program between parts). `action="pause"`: wait
  inside the cycle, excluded from cycle time (`Cycle.duration_s = wall time - wait_s`).
- **Partial**: a cycle opened on the first sample after (re)start or after OFFLINE while already running
  never saw its start -> result `PARTIAL` (counts as a part, excluded from cycle-time statistics).
- **Wait "end" after an idle moment**: the cycle ends when the control went idle, not when the wait program
  starts (DVF BMO: ~1 s idle between part program and robot load program showed up as "pause").
- **Noise**: cycles with < `min_run_s` (3 s) actual running time are dropped.

**Alarms are display only** (deliberate choice of the user): drivers implement `read_alarms()` ->
list of `{code, text}` or None (can't read). The collector polls it every `alarm_poll_s` (5 s), diffs it
against the open set and writes rows to the `alarms` table (`start_ts`/`end_ts`; closed on clear, on
offline and at restart). Shown only in the machine detail view (`/api/alarms?machine=`). They are NOT fed to
the engine and must not influence states or cycles. Fanuc: `cnc_rdalmmsg2`/`cnc_rdalmmsg` + `cnc_rdopmsg`;
Heidenhain: `get_error_messages()`; Siemens: A&C event subscription on the Server object +
ConditionRefresh (verified on the DNM6700: ConditionName is always `SystemCondition`, the alarm number is
at the start of the message, `700209 | [M,Door] ...` -> `split_alarm_text()` makes it the code). Tests:
`tests/test_alarms.py`. DB schema version in `PRAGMA user_version` (v1: removed unverified PLC rows,
v2: split Siemens alarm numbers).

There are 19 scenario tests in `tests/test_engine.py` that encode real situations from the shop floor.
**Run `python -m unittest discover tests` after every engine change.** When you fix a new real-world case,
add a test with the observed pattern first.

## 3. Files

| path | role |
|---|---|
| `run.py` | entry point: `python run.py`, `--demo`, `--probe <id>`, `--probe-files <id>` (read-only list of the control's program folders), `--fetch-plc <id>`, `--merge-split-cycles` (history repair: merge counter fragments + mark partial cycles), `--db-stats`, `--set-admin-password`, `--doctor [--json] [--no-connect]`, `--add-machine ID --control .. --host ..`. `Runtime` restarts only the machine whose settings changed |
| `machine_monitor/settings.py` | Settings page backend: editable fields per control (`FIELDS`), validation, save/delete, connection test with unsaved values, wait-rule names <-> regex (`9021` <-> `^O?9021$`) |
| `machine_monitor/config_edit.py` | line-level edits of `[[machine]]` blocks in config.toml (comments kept); every edit re-parsed and checked that nothing else changed |
| `machine_monitor/doctor.py` | `--doctor`: read-only install check (Python, packages per configured control, config, FOCAS library *loaded* not connected, data folder, port 8080, admin password, TCP connect per machine); exit code 0 = no FAIL |
| `AGENTS.md`, `install.bat`, `doctor.bat` | for AI agents / new installs: agent instructions + never-do list; Windows installer (Python via winget, `.venv`, packages, `--doctor`, Startup-folder autostart; `--yes` = no questions, no pause); `start.bat`/`tools\probe.bat` use `.venv` when present |
| `machine_monitor/admin.py` | admin password (PBKDF2 hash in `data/admin.json`), login tokens, `Attempts`: 5 wrong tries per IP in 5 min -> that IP waits (also used for the transfer PIN) |
| `machine_monitor/transfer.py` | program transfer (see 5b): one `FileSession` per control (`FanucFiles`, `HeidenhainFiles`, `SiemensFiles`, `DemoFiles`), `TransferService` with all safety rules, background jobs, history in table `transfers` |
| `machine_monitor/model.py` | `Sample`, `ExecState`, `Mode`, `MachineState`, `display_name()` |
| `machine_monitor/engine.py` | cycle/state detection (see 2) |
| `machine_monitor/collector.py` | one thread per machine: driver -> engine -> store, reconnect with backoff |
| `machine_monitor/store.py` | SQLite: `machines`, `state_segments`, `cycles` (auto-migrates new columns). Live status in memory, persisted once a minute (SD card friendly) |
| `machine_monitor/web.py` | HTTP server + JSON API (`/api/overview`, `/timeline`, `/cycles`, `/programs`, `/search`, `/cycles.csv`, admin settings, notify, Home Assistant) |
| `machine_monitor/mqtt_client.py` | zero-dependency stdlib MQTT 3.1.1 client over TCP/TLS (`CONNECT`, LWT, QoS 0/1 `PUBLISH` + `PUBACK`, `SUBSCRIBE`/`SUBACK`, keepalive `PINGREQ`/`PINGRESP`, `DISCONNECT`) |
| `machine_monitor/home_assistant.py` | read-only Home Assistant MQTT Auto-Discovery publisher (Shop hub + per-machine devices, settings in `data/home_assistant.json`) |
| `machine_monitor/static/index.html` | the whole dashboard: vanilla JS + SVG, no external libraries |
| `machine_monitor/drivers/*.py` | `siemens_opcua.py`, `heidenhain_lsv2.py`, `fanuc_focas.py` (ctypes), `dmg_mdc.py`, `haas_mdc.py`, `haas_mtconnect.py`, `mtconnect.py`, `bambu_mqtt.py` (stdlib TLS MQTT 3.1.1), `simulator.py` |
| `config.example.toml` | all options with comments; copy to `config.toml` |
| `config.demo.toml` | 4 simulated machines for `--demo` |
| `start.bat`, `tools\probe.bat` | Windows run / test one machine |
| `setup_pi.bat`, `deploy.bat`, `tools\rollback_pi.bat`, `tools\logs_pi.bat`, `tools\probe_pi.bat`, `tools\probe_files_pi.bat`, `tools\opcua_rights_pi.bat`, `tools\backup_pi.bat`, `tools\fix_history_pi.bat`, `tools\db_stats_pi.bat`, `tools\reset_admin_pi.bat` | Raspberry Pi installation and maintenance from the Windows PC |
| `pi/` | Pi side: `setup_pi.sh`, `after_deploy.sh`, `rollback.sh`, `backup.py`, systemd user units; `pi_settings.bat` = Pi address |
| `tools/` | helper scripts (probes, Pi maintenance, repairs), listed in `tools/README.md`. They start with `cd /d "%~dp0.."` so they run from the project folder; only `install`, `demo`, `start`, `doctor`, `setup_pi` and `deploy` stay in the root |
| `docs/` | `SETUP.md` (step-by-step installation), `MANUAL.md` (user manual), `TECHNICAL.md` (per-control details, detection rules, config, API - the old README content), `images/` (screenshots from a demo with neutral machine names - never a real shop's names or addresses) |

## 4. Setup for a new site

1. Python 3.11+ on the PC (`python --version`; on Windows maybe `py`). `pip install -r requirements.txt`
   (asyncua, pyLSV2). Fanuc needs no pip package.
2. `python run.py --demo` -> http://localhost:8080 to see it working without machines.
3. Copy `config.example.toml` to `config.toml`; one `[[machine]]` block per machine. Give each machine a
   stable `id` (it keys the history - changing it later splits the history); `name` can change any time.
   `enabled = false` skips a machine.
4. Per control - checklist below. Test each machine with `python run.py --probe <id>`: it prints and logs
   (`data/monitor.log`) the connection, security, and every value it reads.
5. `python run.py` (or `start.bat`). For permanent use: the Raspberry Pi route (section 6) or Windows Task
   Scheduler/NSSM.

**Only one monitor instance per machine at a time** (SINUMERIK allows very few OPC UA sessions).

### Siemens SINUMERIK (OPC UA)
- Needs the OPC UA option licensed and activated on the control, a user with read rights
  (HMI: Commissioning > Network > OPC UA), port 4840. `BadUserAccessDenied` = wrong user/password
  (or no rights); "connection refused" = OPC UA not running/licensed or wrong IP/port.
- Unencrypted login worked at our site. Encrypted: `security = "Basic256Sha256,SignAndEncrypt"` - the client
  certificate is created in `certs/` and must be moved to "trusted" on the control once.
- Paths verified on DN Solutions (Doosan) machines with SINUMERIK - may differ per software version, the
  probe shows it:
  - `/Channel/State/chanStatus`: **0 RESET, 1 ACTIVE (running), 2 INTERRUPTED**. (Some docs suggest other
    numbering - this was verified on a running machine.)
  - `/Channel/State/progStatus`: 1 interrupted, 2 stopped, 3 in progress, 4 waiting, 5 aborted/ended.
  - Main program: `/Channel/ProgramInfo/selectedWorkPProg` (full path). **`workPNameLong` is only the
    workpiece folder** - do not use it.
  - Current program: `/Channel/ProgramInfo/progName`. Current block text: `/Channel/ProgramInfo/actBlock`.
  - Parts: `actParts` and `totalParts` are enabled independently per machine (MD27880) - the driver reads
    both and counts a part when either rises (jumps > 50 = counter set by hand, ignored).
    `oldProgNetTimeCounter` rises at M30 on some machines, stays 0 on others.
  - umati / OPC UA for Machine Tools was **not** offered by these controls (driver supports it:
    `profile = "umati"`).
  - User variables from SGUD.DEF (GUDs) were **not** visible over OPC UA (`BadNodeIdUnknown`).
- The driver uses a 60 s session timeout so broken connections don't block the control's few session slots.

### HEIDENHAIN TNC (LSV2 / DNC option)
- `pip install pyLSV2`, port 19000, DNC option (#18) needed for status/program stack.
- **pyLSV2's `safe_mode` must be off** (`safe_mode=False`, done in the driver): safe mode blocks the `DNC`
  login that is required to read run status and the program stack. The driver only calls read functions.
- The control reports main and current program separately, and FINISHED / CANCELLED status.
  **In the robot cells the robot selects the next program right away, so FINISHED can be too short for the
  1 s poll** (CLEAN_VISE.H was logged ABORTED via the RESET fallback). A real abort always shows CANCELLED,
  so the driver treats STARTED -> IDLE as a normal end too. DB v3 corrected old Heidenhain cycles
  (`end_reason='RESET'`, ABORTED, no pause time -> COMPLETED).
- **Error list (alarms) is NOT readable over LSV2 on the DVF BMO's TNC**: `get_error_messages()` (R_RI
  first/next error) is answered with `T_ER_UNKNOWN_TELE` (22). pyLSV2 then returns `[]` as if there were no
  errors. The driver now only asks iTNC 530 controls (`versions.is_itnc()`, same as the commercial Chatter
  connector does) and reports "not readable" for the others; `last_error` is checked as a second guard. Alternatives:
  a PLC marker for e.g. "door open" via pyLSV2 `read_plc_memory` (address from the machine builder), or the
  TNC OPC UA option. `--probe <id>` prints `raw: ... | LSV2 status: <code> <name>` for this.
- **PLC messages on TNC 640 (built)**: detail view button "Copy from control" (PLC code number, read-only,
  `plc_fetch.py`) copies the PLC files to `data/plc_<id>/` on the monitor. The control hides `plc\language`
  and `plc\program` from the listing (and reports folders as files of 4096 bytes), but they open directly;
  their paths come from `config/plc.cfg` (`errorTable`, `mainPgm`). `plc_messages.py` builds
  `messages.json` from `PlcError.pet` (NR | ERROR text | MARKER symbol) + `plc/program/*.def`
  (`PN_error 4800[500]`, `/c PN_error_xxx &PN_error + nnn`): DN Solutions DVF BMO = 280 messages on
  M4800..M5198. The driver reads that marker range once per alarm poll (`read_plc_memory`, PLCDEBUG login)
  and shows set markers as `PLC <nr>`. Only fixed-address markers work (symbols like `A_PLC_win [150]` are
  placed by the PLC compiler and are skipped). On automatically once `messages.json` exists; `plc_messages = false` switches a machine off.
  After building the list, `plc_messages.prune()` deletes the copied files except `messages.json`, `*.pet`,
  `plc/program/*.def`, `config/plc.cfg`, `config/oem.cfg` and `filelist.txt` (also run once at start).
  **Read markers in blocks of max 128** (`MARKER_BLOCK`): one 399-marker `read_plc_memory` call is split by
  pyLSV2 into several telegrams and on this TNC 640 the groups after the first returned the wrong markers
  (phantom PT100/fixture messages, real PLC 279 door message missed). Verified with the door: M5079 = PLC 279.
  `--probe` saves a snapshot of all markers and prints which went on/off since the previous probe run.

### FANUC (FOCAS2)
- Needs the FANUC FOCAS2 library (FANUC part number **A02B-0207-K737**; not on pip, licensed - from FANUC /
  the machine builder; **not included in the repository**). Put the files in a `FOCAS/` folder in the project.
- Windows: `fwlib_path` -> `Fwlib64.dll` for 64-bit Python. **All** `fwlib*64.dll` series DLLs
  (`fwlibe64.dll`, `fwlib30i64.dll`, `fwlib0iD64.dll`, ...) must be in the same folder. `Fwlib64.dll` loads
  them by name at connect time and Windows does not search its own folder - the driver pre-loads them. Error
  `-15` = series DLL not found.
- Linux/Pi: the right `libfwlib32-linux-<arch>.so*` is picked automatically from `FOCAS/` (a Windows
  `fwlib_path` in config is ignored on Linux) -> one config.toml serves both.
- The **main** program comes from `cnc_pdf_rdmain` / `cnc_rdprgnum.mdata`; `cnc_exeprgname` is the program
  executing now (may be a macro). Part counter: macro #3901 (`part_count_macro`), must count at M30.
- **DNC (aut 10 = RMT)**: `cnc_rdprgnum.mdata` / `cnc_pdf_rdmain` keep reporting the program SELECTED in memory
  mode (a Puma 2600LY kept showing the memory-mode program while running a DNC file from the memory card; a 2600LM the same). The driver drops
  the main program in DNC (`extra.dnc`) and the engine latches the name from `cnc_exeprgname` at cycle start
  (macros like O9015 skipped) - verified 2026-11-11: the 2600LY then shows the `<...>` name from the DNC file.
- **Alarms**: on the Puma 2600LM `cnc_rdalmmsg2(type=-1 "all")` returned OK but no alarms while
  `cnc_statinfo.alarm` was set. The driver then asks per alarm type (only while the alarm flag is set), never
  gives up permanently, and adds `EMG Emergency stop` from `statinfo.emergency`. Verified working.
  `--probe` prints the return codes (`raw: statinfo alarm=.. | rdalmmsg2(all)=ret/count, ...`).

## 5. Site-specific findings worth knowing (patterns you will see elsewhere)

- **Pallet machine** (NHP5000): program ends with **M60**, which waits until the outside pallet is cleared.
  That wait must not count as cycle time. Solution: `[machine.cycle_signal] block_regex = '\bM0?60\b'` -
  the cycle ends when M60 becomes the current block, the wait shows as *Waiting for operator*.
- **Robot cells**: (a) Heidenhain + Erowa robot runs `LOAD_PRODUCT_0.H` as its own main program between
  parts -> wait rule `program='^LOAD_PRODUCT', reason="robot", action="end"`. (b) Fanuc lathe with robot
  handshake macro (O9022 suspected) inside the cycle -> `action="pause"`. Use the "sub-programs (time)" column
  in the cycle log to identify which macro is the robot wait before enabling a rule. The O9022 rule is active
  on the Puma 2600MB. **Wait rules only apply in automatic mode**: the program was held inside O9022 while the
  operator switched to JOG (`aut=5`, `run=2` hold) and it showed 3 h of "waiting for robot".
- **Counter before program end** (Lynx, GT3100, Puma 5100): counted ~4 s before M30 while the door opens.
  Before the fix every part was split into 88 s + 4 s; `python run.py --merge-split-cycles` repairs old
  history (idempotent).
- Machines being set up produce long cycles with lots of pause time; they count in the median (open idea:
  exclude setup cycles).

## 5b. Selected-machine view: enlarged card + program transfer

- **Card** (only when one machine is selected): progress of the current part against the median of the last
  10 COMPLETED cycles of that program (`store.typical()`, cached 60 s, fields `typical_s`/`last_part_ts` in
  `/api/overview`) with "ready ≈ HH:MM"; mode badge (AUTO/MDI/JOG) and "now in / held in <sub>" + line.
  Line: Heidenhain from the program stack (free); Siemens `act_block` only if already read for `block_regex`;
  FANUC N-number only with `read_sequence_number = true` (one extra `cnc_rdseqnum` per poll - off by default
  on purpose, the user does not want extra control load for display).
- **Transfer panel** next to the card (`#topRow.single`). It is a persistent element: `renderCards()` runs every
  second and must NOT rebuild it (it only calls `xferMachine()` which reacts to a machine change).
- Every operation opens its own connection and closes it (never the monitoring connection); one operation per
  machine at a time (lock). Fetch/send run as jobs; the page polls `/api/transfer/job`. Upload is a raw body
  (`POST /api/transfer/send?machine&folder&name`, PIN in header `X-Transfer-Pin`) streamed to `data/transfer_tmp/`.
- Send flow: name rules -> send allowed (`transfer = "send"`) -> PIN -> protected? -> selected/running? ->
  (job) exists? -> state `exists` -> user confirms -> `/api/transfer/replace` -> fetch old version to
  `data/transfer_backup/<id>/` -> delete -> send. The in-use check runs again right before writing.
  HEIDENHAIN exception (user, 2026-11-16): the program selected for program run may be replaced while the
  control is online in a MANUAL mode - the control and TNCremo allow that too. In AUTO, MDI, unknown mode or
  offline it stays blocked (`TransferService._use`; listing returns `in_use` + `replace_ok`).
- **INCIDENT 2026-11-11: a file probe crashed a FANUC Series 0i-D (Puma 2600LY, D6G1) with SYS_ALM198
  (software system error, power cycle needed).** The probe called `cnc_rdpdf_alldir` on drive names the control
  had NOT reported (`//CF_TEXT/`, `//HDD/` ...) and `cnc_rdpdf_drive` with `max_num` preset to 16. Both were
  removed. Rules since then: FANUC transfer is OFF unless the machine has `transfer = "read"` or `"send"`;
  only drives the control reports via `cnc_rdpdf_drive` are ever opened; never "try" paths on a FANUC.
  The 2600LY's memory card (CF_TEXT in FANUC's Program Transfer Tool) is not in its drive list - never open it
  through the program-folder functions. **It CAN be listed with the memory card functions** (verified 2026-11-11,
  0i-D, no alarm): `cnc_rdmcdfinfo(h, 1, ODBFILESTATUS*)` for the first file, then **`-1` = next file**, until an
  entry with an empty name (asking for entry 2 directly answers ret 5 - that's how FANUC's own tool does it, seen in
  the capture). `cnc_canmcdfinfo` before and after (ret 5 = nothing open, harmless).
  **Fetch / send to that card WORK (verified 2026-11-11 on the 2600LY, no alarm)** - not via a FOCAS library call but
  with the exact messages FANUC's Program Transfer Tool sends (Wireshark `cf_text.pcapng`), in
  `machine_monitor/fanuc_card.py`: own TCP connection, open `0101` body `0001`; fetch `1501` body
  `80 09 00 01` + `"0:" + name` zero-padded to 516 bytes -> `1502`, data in `1604` blocks, `1701` -> answer `1702`;
  send `1101` same body -> `1102`, data in `1204` blocks (file starts with LF, ends with `%`), `1301` -> `1302`;
  close `0201`. Machine setting `memory_card = "dnc"` shows it in the panel as **"Memory card" (`card:/`)**,
  removes the reported `CF_TEXT` drive and blocks the folder functions on it. **Overwrite** (capture
  `cf_overwrite.pcapng`): `0:` for an existing name is answered `1103`; FANUC's tool then sends the same request
  with **`10000:` instead of `0:`** -> `1102`, file replaced in one step - no delete (verified 2026-11-11 on the
  2600LY: O7778.NC 34 B -> 46 B, listed once, read back identical, no alarm). The panel's replace does the
  same (old version first copied to `data/transfer_backup/`). Delete on the card: not supported. Test commands (on
  the monitor): `run.py --fanuc-card-test m5` (list), `--fanuc-card-fetch m5 0001.NC`, `--fanuc-card-send m5 O7778.NC`.
  Do NOT use cnc_mcdp_mount/unmount or the
  async data read/punch functions (they change the control's state).
- **Verified 2026-11-11 on the Puma 2600MB (FANUC, reports `CNC_MEM` + `MEMCARD`)**: drive list, listing,
  fetch, send to `//CNC_MEM/USER/PATH1/` and to `//MEMCARD/` (DNC from the card), replace (backup + `cnc_pdf_del`
  + send). Sizes in the listing come back as round numbers (500, 1000, 12000) - probably allocation units, not
  bytes. **Verified on the Heidenhain DVF BMO**: listing (folders reported as 4 kB files are detected), send,
  replace dialog. Switch FANUC machines on one at a time: `transfer = "read"`, probe, fetch test, then `"send"`.
- **Verified 2026-11-11 on the DNM6700 (SINUMERIK 828D)**: listing, fetch, send, replace - via the standard
  OPC UA file model (Part 20), NOT the Siemens CopyFile* methods (this control has no `Sinumerik/Methods/`):
  - Browse `Sinumerik/FileSystem/...`; entries are Siemens subtypes, so file/folder is decided by members
    (Open/Read/Size = file, CreateFile/CreateDirectory = folder); the folder's methods are skipped.
  - Fetch: file node Open(1) -> Read(handle, 16384)... -> Close. Send: folder CreateFile(NAME, True) ->
    [nodeId, handle]; **the returned node id uses the name as sent ('TEST.mpf') and has no members - use the
    file as the folder lists it (upper case)**; names are upper-cased for SINUMERIK. Delete: folder Delete(nodeId).
  - Writing needs the OPC UA right **FsWrite**: the user had only `SinuReadAll` (`BadUserAccessDenied`).
    `OpcUaClient` is the OPC UA admin on these 828Ds and may grant itself rights:
    `tools\opcua_rights_pi.bat m10` shows them, `tools\opcua_rights_pi.bat m10 FsWrite` grants (GetMyAccessRights /
    GiveUserAccess, found at `/Methods/...` node ids, not in the browse tree).
- **Still unverified**: other FANUC series; other SINUMERIK versions.

## 5b2. Tools and tool life (step 1, Nov 2026)

- `Sample.tool` (key = tool number as the control knows it), `tool_name` (HEIDENHAIN NAME / SINUMERIK ident;
  shown FIRST - never a bare number on those controls), `tool_group` (FANUC tool life group in use).
  `Cycle.tool_times` = running seconds per tool, `tool_info` = name/group; stored in `cycles.tool_times/tool_info`.
- **FANUC** (verified on the Puma 2600LY / 0i-D and 5100LY with `tools\probe_tools_pi.bat`, read-only,
  `machine_monitor/tool_probe.py`): `#4120` = the tool in the spindle. After a group call **T0199** it holds the
  tool the control PICKED (e.g. 101), so a group call is recognised by `cnc_rdtlusegrp().use` (0 = direct call
  like T0101). Groups: `cnc_rdngrp`, `cnc_rdtlgrp` (one group per call), `cnc_rdtltool` (buffer of exactly the
  asked size) - functions/structs from FANUC's `fwlib32.h`. Per tool status: 1 available, 2 life expired,
  3 skipped. `use_tool` = POSITION in the group. Left = (life - count) on the tool in use + life x other available
  tools (`tool_life.group_left`; 2600LY: life 9, count 1, T101 expired, T1212 skipped -> 17 parts).
  Driver reads `#4120` each poll (`read_tool`, default on), group in use on a tool change + every 10 s, group
  life at connect and after every cycle that used a group -> table `tool_life` (one row per CHANGE).
- **SINUMERIK**: `/Channel/State/actTNumber` + `actToolIdent` read with the other values (driver, `read_tool`).
  Catalogue entries (`/Tool/Catalogue/...[u1,i]`, i = 1..numTools) are POSITIONS, not tool numbers - map them with
  `toolNo[u1,i]`; `/Tool/Data/toolMon[u1,T]` / `toolState[u1,T]` are per TOOL NUMBER. On the DNM6700 only ~3 of
  237 tools have monitoring on - tool life is barely used there.
  **Tool life (built 2026-11-16, NHP5000 840D sl, 36 of 163 tools on piece count):** the monitoring table is
  `/Tool/Supervision/data[u1, c<T>, k]` - COLUMN = TOOL NUMBER, row k = parameter of edge D1 (the other order,
  `c<k>,<T>`, gives Bad). k: 1 prewarning time, 2 remaining time, 3 prewarning count, 4 remaining count,
  5 target time, 6 target count (T17 CENTERBOOR-10: k4 = 294, k6 = 650). `toolMon` ($TC_TP9) 1 = time,
  2 = count (a value, not bits); `toolState` bit 2 = locked. `/Tool/Data/data`, `duploNo`, `numSupervParams` do
  not exist there. Driver `read_tool_life`: one-tool groups -T like HEIDENHAIN (count -> count_type "cycles",
  life = k6, count = k6 - k4; time -> "minutes" with time1 = k5). Read at connect (full scan of toolNo, at most
  every 10 min), after every part for its tools, again 15 s later (`tool_life_reread_s`: the count is lowered at
  program end for every tool of the program) and every 60 s while waiting for a tool change
  (`tool_life_cheap`). A used-up tool cannot be called, so the machine never stops halfway a part for it. No
  sister tools on the NHP5000 yet (duplo numbers not grouped - would need grouping by toolIdent).
- **HEIDENHAIN (DVF BMO, TNC 640, pyLSV2 1.8)**: `spindle_tool_status()` and `read_data_path` give nothing, the API
  symbols have no tool number. **The PLC has it**: HEIDENHAIN's example PLC keeps the tool in the spindle in the
  double word `<Global>\SPINDLE[0].DG_TOOL_IN_SPINDLE` - D16356 or D17032 depending on the PLC version (address
  placed by the PLC compiler, so it is NOT in the .def files, only in the compiler output `MainPgm.map`). Verified
  2026-11-12: D17032 = 59 = T59 LANGFAN in the spindle. "Copy from control" also copies `MainPgm.map` (own size
  limit, ~3 MB, kept after prune). On the TNC 640 it is BINARY (`PLCCOMP V 4.10 MAPFILE`): `plc_messages.map_address`
  finds the struct member record (`D` + offset 400 for DG_TOOL_IN_SPINDLE) and the struct variable record (`SPINDLE`,
  type `s`, base 16632; the variable name comes from the sources, `Spindle[KG_S1].DG_tool_in_spindle`, default
  SPINDLE) -> 16632 + 400 = D17032, matches. A first, too loose text search picked "B01" - fixed.
  **DVF Erowa (TNC 640, other PLC version): no MainPgm.map on the control**, only the compiler LISTING
  `MainPgm.lst` (`PLCCOMP V6.21`, ~7 MB; copied since the .map/.lst size limit is 40 MB, kept after prune). The
  listing gives struct members WITHOUT an address (`1638 DG_tool_in_spindle D`; the struct `Spindle` is at IS15968),
  but where the code takes the symbol's address (`PS K&SPINDLE[0].DG_TOOL_IN_SPINDLE`) the compiled bytes that follow
  hold it as a constant: `C7 04 02 E4 3F 00 00` = 0x3FE4 = **16356** -> `plc_messages.listing_addresses`. Probe
  confirmed D16356 = 3 = T3 VF-8.0-UNI. Several different addresses -> stored as `candidates`; the driver keeps the
  one holding the tool with the newest LAST_USE in tool.t (only if exactly one matches) - the user's idea. A fixed
  list of guessed addresses was rejected by the user ("the addresses will be different on any machine").
  `plc_messages.build_symbols()` writes `plc_symbols.json` (kept after prune, rebuilt at start); machine setting
  `tool_in_spindle = "D17032"` overrides, `false` switches off. The driver reads it every poll (one PLC read, like
  the PLC messages); 0 = empty spindle. Names + life come from `TNC:\table\tool.t` (LSV2 only transfers whole
  files, ~30 kB; one-field `read_data_path` doesn't work on the TNC 640). **When the table is read (agreed with the
  user - polling it was rejected):** at connect; at the START of a part only after a setup (manual/MDI mode seen,
  or another main program) - tool numbers are often reused with new names at setup; at the END of every part
  (collector -> `read_tool_life`, driver flag `tool_life_after_every_cycle`; min 20 s between reads); and for an
  unknown tool number (max once a minute). Tools with TIME1 (else TIME2) set are stored in `tool_life` as a
  one-tool group with number **-T** (count_type minutes, life = TIME1, count = CUR_TIME, TL = L -> expired).
  `store.tool_status` turns minutes into parts with the tool's median running time per part and takes off the
  tool's running time in the current part (`cycle_tool_times` in the live snapshot) until the end-of-part read
  corrects it. On the BMO only T9 has a life time (and it was far past it: CUR_TIME 1722 of 32 min).
- **HEIDENHAIN iTNC 530 (VC630)**: the control's own LSV2 functions work here (not on the TNC 640):
  `spindle_tool_status()` answers (ToolInformation; tool number read from `.number`) and `read_data_path` reads
  ONE tool table field (`/TABLE/TOOL/T/9/NAME` -> 'VLAKFREES-44'; TIME1 -> 0; CUR_TIME -> None, so `CUR.TIME` is
  tried too). `TNC:\table\tool.t` can't be read there (other path) and isn't needed: number every poll, NAME once
  per tool (cache cleared at the start of a part after a setup), TIME1/TIME2/CUR at the end of a part for the tools
  it used. No PLC address involved. Verified 2026-11-12 (probe m3): spindle_tool_status ->
  {_number: 39, _index: 0, _axis: 'Z', _length, _radius, _name: ''} (name always empty -> NAME field); CUR_TIME ->
  None but **CUR.TIME -> 1687**; TIME1/TIME2 -> 0; TL -> False (a bool).
  **Route choice by capability, not by type name (user's choice):** at connect the driver asks
  `spindle_tool_status()` once; tool data back -> direct route, None/error -> PLC route (`_spindle_status_works`).
  A `tool_in_spindle` setting forces the PLC route. Logged at connect and shown by the tool probe.
- Dashboard: card line "Tool life N parts left · group g (T...)" = the group with the least left of the groups
  the running program used in its last 10 cycles (`store.tool_status`); detail view "Tools in <program>":
  median running time per tool per part, sister tools of a group combined into one row.
- No manual tool life counting (user's decision): tools without control-side life show "not managed".
- Planned: step 3 - "can these jobs run tonight" check against group life.

## 5b2b. FANUC M00/M01 stop (2026-11-13, not yet verified)

- Puma 2600: waiting at M01 (orange light on the machine) still showed green - `cnc_statinfo.run` stays 3 (STRT)
  there. The driver now reads PMC F9 (`pmc_rdpmcrng`, type F, byte) when run = 3 and motion = 0: DM00 = F9.7,
  DM01 = F9.6 -> PAUSED, `extra.m_stop`. Read-only; switched off after 5 failed reads; setting
  `read_m00_signals = false`. `extra` also shows `mstb` now (for the probe).

## 5b3. MTConnect driver (Nov 2026, being tried on the DMG MORI CLX 450 TC, m13)

- `machine_monitor/drivers/mtconnect.py`, `control = "mtconnect"`: standard library only (urllib + ElementTree), GET
  `http://host:port[/device]/current` every poll, namespace-agnostic parse (`parse_current` -> rows), mapping in
  `sample_from_rows` (see the module docstring). Path choice: `path = "..."` else the first component with an
  Execution. Conditions Fault/Warning -> `read_alarms` (display only). `probe()` tries ports 5000/7878/5001/8082/80,
  prints the header, every data item and 20 s of samples. Tests: `tests/test_mtconnect.py` (made-up agent XML).
- Not verified on a machine yet: which data items DMG MORI's agent offers (e.g. whether PartCount and the MAIN
  program are there) decides how good cycle detection is; without PartCount the engine falls back to
  Execution PROGRAM_COMPLETED / READY.
- Tool life (Dec 2026, first version from an Okuma tester's `/assets` screenshots, not yet confirmed on a machine):
  `read_tool_life()` GETs `/assets?type=CuttingTool&count=1000` (host root, no device prefix), `parse_cutting_tools`
  -> per tool number (ProgramToolNumber, else serialNumber; Okuma's toolId is the same for all tools) the
  ToolLife MINUTES/PART_COUNT with countDirection UP/DOWN, initial and limit; `tool_life_groups` -> single-tool
  groups `grp = -T` like Heidenhain. No assets / error -> retry after 10 min. Tests: `tests/test_mtconnect_tools.py`.

## 5c. Month / year views: daily summary

- Tables `daily_state` (machine, local day, state, seconds), `daily_prog` (machine, day, program, cycles /
  completed / aborted / parts) and `daily_done` (days summarised). **Derived data** - can always be dropped and
  rebuilt (`store.invalidate_daily(since)`; `merge_split_cycles`/`mark_partial_cycles` already call it).
- A background thread in `run.py` runs `store.refresh_daily()` at start and every 10 min: every complete local
  day (15 min after midnight) that isn't summarised yet. The first run after an update summarises all history.
- `store.daily(t0, t1)` / `store.summary(t0, t1)`: whole summarised days from the tables, the partial first day
  and today live from `state_segments`; days before the first recorded data are skipped. `/api/overview` uses
  `summary()` for every range (identical result to the old per-segment sum - tested), `/api/daily` feeds the
  per-day timeline. Results for periods > 2 days are cached 60 s in `web.cached()` (page polls every 3 s).
- **A cycle belongs to the day it ENDS** (`program_stats` now also selects by end time - counts add up per day).
- Dashboard period picker (`#per`, next to the quick buttons Today / 8 h / 24 h / 7 days): one "📅 Period"
  button with Rolling (last 7/30/90 days, 12 months - whole local days incl. today), Calendar (this/last week,
  month, quarter, year; weeks start Monday, ISO week numbers) and Custom (from-to, same date = one day).
  ◀ ▶ step by the size of the selected period (from "Today" by whole days). The period is in the URL
  (`?period=2026-10`, `2026-Q4`, `2026`, `week-2026-11-09`, `last-30d`, `2026-11-10`, `2026-11-01_2026-11-05`)
  so it can be bookmarked or used on a shop-floor screen; rolling periods keep rolling.
- Periods > 8 days draw one stacked
  bar per day (RUNNING at the bottom), cycle log limited to 300, data refresh every 5 min instead of 30 s.
- Demo (desktop): 1 year of 13 machines / 4.8 M segments took ~3 s per query without the summary (Pi ~15-25 s);
  with it, a year is ~0.03 s.

## 5d. Storage and when to add a time series database (decision, Nov 2026)

- Current data (state periods, cycles, alarms, transfers) is small and irregular: ~300-400 kB/day for 13
  machines, ~150 MB/year. SQLite fits it; a TSDB would not be meaningfully smaller (text-heavy, irregular rows)
  and TimescaleDB/PostgreSQL alone takes ~50 MB empty. Long periods are made fast by the daily summary (5c).
- **Add a TSDB once continuous numeric signals are logged** (feed rate, spindle speed, spindle load, overrides,
  axis loads, power) several times per second: SQLite needs ~30-50 bytes per value, a TSDB ~1-3 bytes, plus
  built-in downsampling, retention and time functions. Add it NEXT TO SQLite for those signals; keep SQLite as
  the default so the system stays install-free to try (`python run.py --demo`).
  - TimescaleDB (PostgreSQL extension): if you want one SQL database for everything long-term. Windows installer
    available for testing; tests would then need a PostgreSQL instance.
  - VictoriaMetrics: if you only want signals beside SQLite; light, single binary, also has 32-bit ARM builds.
  - The Pi runs **32-bit** Raspberry Pi OS because FANUC only ships a 32-bit ARM FOCAS library
    (`libfwlib32-linux-armv7`); the 64-bit FOCAS libraries are x86-64 only. Most TSDBs need 64-bit. A 64-bit route:
    64-bit Pi OS with the monitor in a 32-bit container, or an x86 mini PC (then `linux-x64` / `Fwlib64.dll` work).
- Compression in these databases is lossless; detail is only lost by choice (downsampling + retention).
  Compressed old data is slower/limited to UPDATE - mind history repairs.
- Planned next: storage watch - warn in the dashboard from ~80 % disk use, offer an export per month of the
  oldest detail (state periods first, cycles later - medians need them), then remove detail of days that are
  already in the daily summary (never automatic), VACUUM while there is still room. Count backups too.

## 5d1. SINUMERIK alarms: Server object vs Sinumerik object (Nov 2026)

- NHP5000 (m9): subscribing to alarm events on the standard Server object fails with BadAttributeIdInvalid
  (no EventNotifier there). The user knows the control does have alarms; SINUMERIK servers send their CNC
  alarm events (CncAlarmType) from the `Objects/Sinumerik` object. `alarm_source = "sinumerik"` (Settings:
  Alarm source) subscribes there instead. Not automatic on purpose: one user reported an older SINUMERIK OPC
  UA server shutting down when a client monitored that object for events - check first with
  `tools\probe_alarms_pi.bat <id>` (step 1 read-only: server version + EventNotifier of both objects; step 2 after
  confirmation: subscribe 60 s, ConditionRefresh, print events).
- **Verified 2026-11-16 on m9** (AccessMyMachine/OPC UA 02.02.00.02.003): Server object -> BadAttributeIdInvalid
  for every event type; Objects/Sinumerik works, no server problems. The server's own type is `CncAlarmType`
  (ns=2;i=1002). Subscribed with AlarmConditionType the events arrive but ActiveState/Retain/Message are
  EMPTY - so the driver subscribes with the server's own alarm type (`_own_alarm_type`). Fields: Message
  "700145 | [C, Door] ...", ActiveState/Id True->False and Retain True->False when it clears (the ActiveState
  TEXT stays "Active"!), NodeId = condition instance (same for come/go, the key), AlarmIdentifier = number,
  SourceName PLC, Severity 500. ConditionRefresh gives RefreshStart/End (2787/2788) from the Server.

## 5d3. Tool life: when it runs out (Nov 2026)

- `store.typical()` also returns `pitch_s`: plain median of the start-to-start gaps of the program's last 21
  part starts (None with < 3 gaps). It includes robot loading / time between parts. No break filter: the user
  rejected a "3x cycle + 10 min" cut-off because it fails for long cycles - the median handles breaks.
- Card (`toolEta`): only for tool life in parts. Producing (in a cycle, RUNNING or WAIT_ROBOT): clock time =
  now + rest of the current part (typical - elapsed) + (parts left - 1) x pitch. Otherwise "≈ X of production".
  Without pitch it falls back to the cycle time (tooltip says so). Parts left is taken to include the part now
  running (FANUC counts at the end of the part).

## 5d4. Tool life used up = waiting for operator; FANUC operator messages (Nov 2026)

- PUMA 2600MB (m6, 0i-TF Plus) stopped with **S-No.2170 TOOL LIFE COUNT END ALARM** - a PMC operator message
  (2000-2999), not a CNC alarm: statinfo alarm=0, so it showed "Stationary". `cnc_rdopmsg(-1)` answered 4
  (EW_ATTRIB) there. `FanucFocasDriver._read_opmsgs` now tries -1, then one type at a time (0-4), then
  `cnc_rdopmsg3` (-1, per type); the first way that works is remembered; EW_FUNC/EW_NOOPT everywhere switches
  it off. Not yet verified which way the 2600MB accepts - check with `tools\probe_pi.bat m6` (raw shows rdopmsg[way]).
- User's choice: no extra state. `MachineWorker.tool_life_wait`: standing still (IDLE) in AUTO, no open cycle,
  and `store.tool_status` says the program's tool life is 0 -> exec WAITING, reason operator,
  extra.waiting_for = "tool change - tool life used up" (card: "Waiting for operator: tool change ...").
  Checked every 15 s; while waiting, FANUC tool life groups are re-read every 60 s so a reset by the operator
  ends it (HEIDENHAIN: no extra tool table reads). MANUAL/MDI stays Stationary (operator is at the machine).

- HEIDENHAIN parts left (2026-11-16, user's rule): TIME2 = max. life at TOOL CALL (checked only there; a tool
  in the spindle keeps cutting past it), TIME1 = max. life (hard limit). Both are kept per tool in the tool
  entry (`_life_group`: tools[0].time1/time2; older rows only have life). Parts = min(ceil((TIME2 - c0)/u),
  floor((TIME1 - c0)/u)), c0 = CUR_TIME at the start of the part in progress, u = usual minutes per part - so
  like a FANUC counter the running part is included and the number drops at its end ("Out ≈" relies on that).
  `tool_left_expired` = TL, or CUR_TIME (live) >= TIME2 or >= TIME1; only then red / "waiting for operator".
  "0 parts" with time left (less than one part's worth) is orange. Assumes one TOOL CALL per part.
- Life time set back to 0 on the control (TIME1 = TIME2 = 0 = stop monitoring): the driver reports those tools
  via `tools_without_life()` (TNC: every tool of the freshly read table without a life time; iTNC: the asked
  tools whose TIME1/TIME2 read as 0); the collector stores an empty row (life 0 -> left None) for each one it
  still has as monitored, so the card/detail view drop it. Before 2026-11-16 such a tool kept its last value.

- HEIDENHAIN, tools swapped after the life ran out (2026-11-17): the tool.t read at the start of a part after a
  setup used to refresh only the driver's cache - the card kept "used up" for that whole first part. Now
  `_read_tool_table` flags `_life_fresh`; `MachineWorker.handle` takes `driver.fresh_tool_life()` once and
  stores it, dated at the part's start (when read within 30 s of it) so the part's running time is counted on top.
  No extra reads on the control.

## 5d2. Warm-up programs (Nov 2026)

- `warmup_programs = [regex, ...]` per machine (Settings: "Warm-up programs", plain names -> patterns like the
  wait rules). Running one in AUTO/UNKNOWN (main or current program) gives raw state `WARMUP` instead of
  RUNNING: no cycle is opened, a part-counter rise in it is ignored (no open cycle), and its time is not cycle
  run time or tool time. Own colour `--warmup` (#0fa5a0, checked against running/setup for colour-blind and
  normal vision). MDI/manual stays SETUP; pause/alarm during warm-up stay PAUSED/ALARM.

## 5d5. Open parts across a restart of the monitor (2026-11-17)
- Before: a deploy (systemd restart, ~30 s gap) marked every running part PARTIAL and LOST parts that were open
  at the stop (Python died on SIGTERM without saving anything).
- Now `run.py` turns SIGTERM into KeyboardInterrupt -> workers stopped and joined (15 s) -> `save_handover` writes
  `CycleEngine.export_open()` per machine to `data/handover.json` (not in demo mode). At start `load_handover`
  (file deleted after reading) -> `MachineWorker.take_over` -> `CycleEngine.take_over(h, max_wall_s)`;
  max_wall_s = 0.9 x usual start-to-start time (store.typical pitch_s), else 1.1 x typical cycle.
- Engine `_apply_handover` at the first ONLINE sample: continue the saved Cycle (same start, not partial, gap
  added to the saved state's bucket and to the tool if it is the same tool) only if gap <= 180 s, same main
  program running in AUTO, no part/end counter rose (and no pending counted part), and now - start <= max_wall_s.
  Else the saved part is closed PARTIAL, end = save time, reason MONITOR_RESTART, parts 1 (0 when a counter is
  known and did not rise). Gap > 180 s: dropped, as before.
- Settings page: `Runtime.reload` passes the stopped worker's open part to the new worker the same way.

## 5d6. Alarms that mean "waiting for operator" (2026-11-17)
- DVF Erowa (TNC 640): `PLC 215 Correct tool in spindle ?` - the program stays "running" while the control waits for
  the operator. Generic per-machine setting `operator_alarms` (list; settings page type "lines", one per line).
- `MachineWorker.alarm_wait` (live samples, after tool_life_wait): an open alarm (`_alarm_open`, refreshed every
  alarm_poll_s) whose "code text" matches an entry as whole words, any case -> sample WAITING / operator,
  `extra.waiting_for` = the message. The engine keeps the part open and counts the time as wait_s. Other alarms
  remain display only. Shop-specific choice lives in config, the mechanism is generic.

## 5d7. Default folder on the control + the server's program folder (2026-11-23)
- Per machine `transfer_folder` (Settings "Default folder on the control"): `TransferService.roots` puts it first
  with default + configured (an existing drive with that path moves to the front; otherwise a "Default folder"
  button, note = last folder name). Separator added by `_folder` (HEIDENHAIN "\\", others "/"). Without it the old
  behaviour: the selected program's folder gets the default mark where it is.
- Per machine `program_source` (e.g. `N:\\Programma's DVF5000-BMO`): `source_list` (read only, scandir, newest
  first, max 2000, no "..", hidden/~$ files skipped) and `start_send_source` (copy to transfer_tmp, then the normal
  `start_send` - PIN, protected, in use, exists/replace with backup). Web: GET /api/transfer/source, POST
  /api/transfer/send-source. UI: "From the server" box under the drop zone, Send → per file to the open folder.
- `local_path`: Windows as typed; Linux `[transfer] drives` map, else a drive letter -> /mnt/<letter>.
  `pi/mount_share.sh` (via tools\mount_share_pi.bat): cifs, ro, credentials in /etc/cnc-monitor/<letter>.cred (600),
  fstab with nofail,_netdev,x-systemd.automount. Not tested against the real share yet.

- iTNC 530 (VC-630, 2026-11-23): sending a program failed "control refused ... (104 T_BD_BAD_BLOCK)" - the control
  checks each line while receiving; the same file worked with TNCremo, CR LF files worked on the TNC 640s.
  pyLSV2 (checked in its source, 2026-10 master): receive_file turns the control's NUL line ends into CR LF, but
  send_file sends the file's bytes unchanged in fixed-size telegrams. So text programs are now sent in the
  control's own format: `HeidenhainFiles.text_for_tnc` writes every line ending with NUL (no CR/LF). A program
  fetched back shows the iTNC 530 rebuilds each line (keywords in its own language, its own spacing).
  A first attempt (LF only) was wrong. Verified 2026-11-23: sends fine to the VC-630 (iTNC 530) and a TNC 640.

## 5g. Completion counter seeded at cold start (2026-11-25, CLX m13)
- Engine: a program reset to idle closes the open cycle ABORTED if `has_completion_signal`, else COMPLETED
  (engine ~line 329). `has_completion_signal` is learned (set True on the first counter/marker edge) and
  remembered across restarts (store.register_machine). So the FIRST cycles of a brand-new counter machine,
  before its counter is first seen to tick, were classed COMPLETED on reset. On the CLX the first two short
  cycles (reset mid-program) became COMPLETED and skewed the median.
- Fix: a driver can declare `completion_counter = True` (DMG MDC does - PartCounter is the workpiece counter).
  collector seeds has_completion_signal from it (and from `completion_counter` in config) so resets are ABORTED
  from poll 1. Other drivers keep learning dynamically (a present-but-unused counter must not force aborts).
- History cleanup: `run.py --fix-reset-aborts <id>` (tools\fix_reset_aborts_pi.bat) reclassifies past COMPLETED/RESET
  cycles -> ABORTED (parts 0) for one machine. Used once on the CLX for the two cold-start cycles.

## 5m. Week record (2026-12-04)
- `store.week_record(now)`: running hours (state RUNNING only) of the current ISO week (Mon 00:00-Sun, local
  time) for all machines together and per machine, against the best earlier week. Uses `daily()` (summary +
  live), cached 60 s. A record needs at least 2 earlier weeks with data (`WEEK_MIN_HISTORY`); per machine
  also >= 1 h. In `/api/overview` as `week`.
- Dashboard: a tile in the shop row (always the current week, whatever period is selected) with a bar
  towards the record; on a record it turns gold with a trophy, and a 🏆 appears next to the name of every
  machine that beats its own record. Confetti once per screen per record week (localStorage key
  `weekRecord-<year>-<week>`) and again when the record falls while the page is open; none with
  prefers-reduced-motion. Note: adding machines raises the shop total, so records come easier after that.
- Tests: `tests/test_week_record.py`.

## 5n. Bambu Lab support (2026-12-06, verified on X1C)
- `machine_monitor/drivers/bambu_mqtt.py`, `control = "bambu"`: zero external dependencies — built-in minimal
  MQTT 3.1.1 over TLS client (`ssl` + `socket` + `struct`, port 8883, username `bblp`, password = `access_code`
  stored in `settings.SECRET` so it is never sent back to the browser). Read-only: subscribes to
  `device/<serial>/report` and sends a single read-only `pushall` sync request on connect. Works on an X1C with
  **LAN-Only mode OFF** (Bambu Cloud / Bambu Handy stay active).
- **Prepare / Warm-up separation**: added `ExecState.WARMUP` in `model.py` / `engine.py` (`classify`). `PREPARE`,
  `SLICING`, and any `RUNNING` state before layer 1 starts (`layer_num <= 0` with `total_layer_num > 0`, or a
  non-printing/non-pause `stg_cur` at `layer_num <= 0`) emit `ExecState.WARMUP` -> `MachineState.WARMUP` (no cycle
  opened, excluded from print cycle time; configurable with `prepare_stages = true`, default). Observed on real X1C
  firmware: startup heating uses newer stage IDs > 32 such as `stg_cur = 54` ("Waiting for heatbed temp") while
  `gcode_state = RUNNING` and `layer_num = 0 / total_layer_num > 0`, so gating on layer 0 rather than a fixed stage
  allowlist keeps all pre-layer-1 routines (including future stage IDs and brief `stg_cur = 0` gaps between steps)
  in `WARMUP`.
- **Cycles, tools & alarms**: `completion_counter = True`. `FINISH` -> `program_finished = True` (`COMPLETED`),
  `FAILED` -> `program_aborted = True` (`ABORTED`); brief terminal transitions are latched across polls so a fast
  `FINISH -> IDLE` is never missed, while staying in `FINISH` (observed on real X1C: sits at `gcode_state: FINISH,
  stg_cur: -1` after a print) only closes once via `CycleEngine` edge detection. Active AMS slot (`A1-1`..`A4-4`)
  or external spool (`EXT`) maps to `tool` / `tool_name` (`read_tool = true`, partial AMS deltas merged by unit/tray
  id). `hms` alerts (`HMS_XXXX-XXXX-XXXX-XXXX`) and `print_error` -> `read_alarms()` (display only), shown as the
  code with a generic text. The PR bundled `drivers/bambu_hms.json.gz` with Bambu's descriptions; removed before
  merging (Bambu's text - also in Bambu Studio's AGPL-3.0 repo `resources/hms` - can't go into this Apache-2.0
  repo). The loader still reads that file if present; a runtime download (`hms_<lang>_<model>.json` from Bambu
  Studio, cached in `data/`, code-only offline) is welcome as a follow-up. Hardware-fault pause stages (`stg_cur` in
  `FAULT_PAUSE_STAGES`) -> `ExecState.ALARM`.
- **Verified 2026-12-06 via live `--probe` on an X1C**: TLS/MQTT connect OK, `pushall` returned full report in
  < 1 s (`gcode_state: FINISH`, `stg_cur: -1`, `nozzle_temp`, `bed_temp`, `alarms: []`, `gcode_file` path
  `/data/Metadata/plate_1.gcode` cleaned by `display_name()`).
- **Dashboard**: enlarged card shows printer progress, layer count, ETA and temperatures when present; `toolLabel`
  omits the CNC `T` prefix for `bambu`.
- Tests: `tests/test_bambu.py` (codec, delta/AMS merge, prepare/running/pause/alarm mapping, `CycleEngine`
  integration, fake MQTT broker with QoS 0/1 & PUBACK, Settings secret masking, `--doctor`).

## 5o. Home Assistant MQTT Auto-Discovery (2026-12-13)
- **Zero-dependency Apache-2.0 stance**: implemented our own minimal MQTT 3.1.1 client in
  `machine_monitor/mqtt_client.py` using only Python stdlib (`socket`, `ssl`, `struct`) rather than adding
  `paho-mqtt` (avoids EPL/EDL licensing considerations and keeps zero extra `pip` packages in `requirements.txt`).
  Supports TCP and TLS (with optional `tls_insecure` for LAN self-signed certs), auth + LWT, human-readable
  `CONNACK` errors, QoS 0/1 `PUBLISH` (`PUBACK`), `SUBSCRIBE`/`SUBACK`, keepalive `PINGREQ`/`PINGRESP`, and
  clean `DISCONNECT`.
- **Strictly read-only boundary**: `HomeAssistantPublisher` (`machine_monitor/home_assistant.py`) only reads
  from `Store` (`machines()`, `summary()`, `alarms()`, `typical()`, `tool_status()`, `week_record()`) and never
  imports or talks to machine drivers or controls. Disabled in `--demo` mode (`ha_pub = None`).
- **Settings & security**: persisted atomically in `data/home_assistant.json` (`0600` on POSIX, never in
  `config.toml` or Git). Password is masked over the API (`password: ""`, `password_set: bool`, cleared via
  `clear_password: true`).
- **Discovery, topics & lifecycle**:
  - Shop hub device (`cnc_monitoring_shop`, 9 entities on `<base_topic>/shop/state`) + per-machine device
    (`cnc_monitoring_<id>`, `via_device: cnc_monitoring_shop`, 21 CNC entities + 5 Bambu-only entities when
    `control == "bambu"`, on `<base_topic>/machine/<id>/state`).
  - Availability / LWT on `<base_topic>/status` (`online`/`offline`, QoS 1 retained). Subscribes to
    `<discovery_prefix>/status` (QoS 0) so a Home Assistant restart (`online` birth message) triggers immediate
    full discovery + state republish.
  - 1 s change detection (state, program, alarm, active_alarm, parts_today, waiting) + periodic refresh every
    `publish_interval_s` (1–300 s, default 5 s); exponential backoff 2 s..60 s on broker errors.
  - Machine add/rename/disable/remove via `Runtime.reload()` calls `ha_pub.refresh_machines()`, reconciling
    discovery configs and clearing retained discovery/state topics (empty retained payload) for removed or
    disabled machines.
- **Web API & UI**: `web.py` exposes admin-protected `GET /api/home-assistant`,
  `POST /api/settings/home-assistant`, and `POST /api/settings/home-assistant-test` (`X-Admin-Token`).
  `run.py` starts/stops `HomeAssistantPublisher` alongside `Notifier`. Dashboard Settings (`static/index.html`)
  adds **⌂ Home Assistant (MQTT)** with live status badge/refresh, connection test, and Save.
- **Tests**: `tests/test_home_assistant.py` (wire codec, client errors, CNC/Bambu/Shop discovery & all 6 state
  categories, HA birth republish, machine add/rename/remove, clean offline stop, settings persistence, in-process
  fake TCP MQTT broker) and `tests/test_home_assistant_web.py` (web API, admin auth, `Runtime.reload()`,
  end-to-end integration).

## 5k. Haas support (2026-12-01, prepared - no Haas in the shop, not verified on a real machine)
- Two routes. NGC: built-in MTConnect agent on port 8082 -> since 2026-12-10 `haas_mtconnect.py` (see 5k2).
  Gives alarm texts. This is the first choice.
- New driver `drivers/haas_mdc.py`, `control = "haas"`: Machine Data Collection Q-commands over TCP, port =
  Setting 143 (Haas uses 5051 in its docs; 8082 and 9090-9999 are taken by the control). Per poll: ?Q500
  (PROGRAM, O01234, IDLE, PARTS, 380 - only STATUS, BUSY while a program runs: the program is then kept from the
  last answer), ?Q402 (M30 #1, 380 - also while running; falls back to PARTS of Q500 if unknown), ?Q104 (MODE,
  MEM), ?Q201 (USING TOOL, 4). One question, one answer; stale bytes are drained before each question so it
  never gets one answer behind. Commands end with "\n" (NGC, Haas manual); the classic control gets CR LF.
- Answers: ">" ... CR LF (NGC); classic control STX ... ETB CR LF ">". Unknown command -> "?, ?Qnnn". The
  classic control wants commands without "?": connect() tries "?Q100", then "Q100" (or set `q_prefix`).
- Status words IDLE, BUSY, FEED HOLD, ALARM ON (Haas manual + another open-source Haas connector, 2026-12-01).
  map_status: ALARM* -> ALARM, BUSY/RUN/CYCLE -> RUNNING, *HOLD*/*STOP* -> PAUSED, rest IDLE with the raw word in
  extra["status"]. Still check with --probe on a real machine (it logs 30 s of raw Q500 answers).
- Not used: a push "data stream" on port 9998 (send M_T_C_O_N_N_E_C_T_O_N, lines key|value|... ending in
  \n\x03\x02 with ActiveTool, ProgramName, SpindleActualRPM, alarm0 = alarm number) seen in that other connector;
  undocumented by Haas and unverified there too. It would give the program name while running and the alarm
  number. Try it only after a --probe on a real Haas. Spindle load = macro #1098 (Q600 1098) if ever wanted.
- completion_counter = True: the M30 counter (PARTS) decides completed vs aborted. No alarm texts (read_alarms
  None). Never sends E-commands (they write macro variables).
- Tests: tests/test_haas.py with a fake control (NGC and classic framing).

### 5k2. Haas tested on a real NGC (2026-12-10, VF-3SS, NGC 100.22, MTConnect agent 1.2)
An outside tester worked through docs/HAAS_TEST_PLAN.md at the control while `tools/haas_record.py` logged
both connections and fed each into a CycleEngine. The plan has every test and the raw findings; in short:
- **Setting 143 bugs fixed**: Q500 answers `STATUS BUSY` (one field, no comma) while running - it was read as
  no status = IDLE, so no cycle ever opened. Handle jog is `MDI_JOG` (was MDI). M00/M01/#3006 stay BUSY: now
  PAUSED when macro #3023 (present part timer) stands still for 2 s. A Reset with Single Block on leaves Q500
  on `SINGLE BLOCK STOP`: macro #3024 (last cycle time, changes at M30 and Reset) marks it as ended. Q500 names
  the selected program only for O-number file names; #4115 (last O) is the running program -> current_program.
- **Setting 143 limits** (no fix possible): no alarm number/text (all Q-commands and #1000-#9999 checked, also
  #3000/#3006 - write-only); one client at a time (two connections get each other's answers); after a network
  drop the control may stop answering until Setting 143 is set to 0 and back (connect() says so); asking for
  #5031-#5036 or most of #6000-#6249 makes the control close the connection.
- **MTConnect**: new `drivers/haas_mtconnect.py` (HaasMTConnectDriver, make_driver for haas + protocol
  mtconnect). The agent reports `STOPPED` after M30/Reset/E-stop/power-on (never READY) -> IDLE; no PartCount
  -> Message `M30Counter1`; no ToolNumber -> Message `Pocket` (one entry per tool, 0 = in the spindle); alarms
  as nested XML in Message `ActiveAlarms` (<Alarm alarmNumber>text) -> read_alarms; M00/M01 stay ACTIVE but
  `ThisCycle` (whole seconds) stops -> PAUSED after 2.5 s; `AddressCodes` field 15 = running O number.
  Recommended route on an NGC. Tests: tests/test_haas_mtconnect.py.
- Power-up homing: MTConnect reports ACTIVE in AUTOMATIC, with AddressCodes' O = O00000 and ThisCycle not
  counting -> reported as MANUAL (setup, no part) until ThisCycle counts. Setting 143 reports STARTUP_MODE
  (manual) during it. Q104 also has MEM_JOG / MDI_JOG (handle jog) -> MANUAL. Port 9998: open, silent until asked; not tried. Possible follow-ups: N number (#4114 /
  AddressCodes field 14) as current block for block wait rules; tool life from #5401-#5900 (Setting 143);
  a "waiting for operator" marker variable set by the NC program and read with Q600.

## 5j. External tool managers: Soflex on older Hermles (2026-11-30, report from another shop)
- An outside user (two older Hermles, extra tool magazine run by Soflex) got a critical communication error
  between machine and Soflex when the monitor read tool data; the whole magazine was lost and had to be
  reloaded (twice before they found the cause). Newer Hermles whose magazine the control manages: no problem.
- Likely cause (not proven): Soflex keeps the TNC tool table in sync from outside; our table reads (single
  fields via read_data_path on the iTNC 530, the whole tool.t on the TNC 640) collide with its writes.
- Advice: `read_tool = false` for such machines - then the HEIDENHAIN driver never touches the tool table
  (_itnc false and _tool_address None). Warning in docs/TECHNICAL.md (Tools) and in the setting's help (help_for heidenhain).
- To test in steps: 1) read_tool off - stable means the table reads were the cause; still failing means the
  second DNC connection itself. 2) Possible addition (not built): tool number from the PLC only, never the table.
- Their TNC 430s: no program status over LSV2; would need Hermle's own run markers (do not guess addresses).

## 5i. E-mail notifications, phase 1 (2026-11-27)
- `machine_monitor/notify.py` Notifier: thread every 15 s reads store._live (state, state_since) and open alarms
  (alarms.end_ts IS NULL) - never the machines. Triggers: new alarm (not older than alarm_max_age_min when first
  seen, so a restart does not re-mail; skip "M:" messages; skip door/guard open (notify.DOOR_RE, "skip_doors", default on); deny list, "<id>: text" = one machine; cooldown via the
  notifications table), WAIT_ROBOT / WAITING / OFFLINE longer than N min, once per episode (key = state_since).
  Only machines with a running worker (active=lambda: rt.workers) - switched-off machines are not mailed.
- 2026-12-08: an outside tester (Haas NGC) got the Setting 143 route connected with the port left empty; typing
  8082 (the MTConnect agent) failed. Since then one control type with a choice: `protocol = "mdc"` (default,
  HaasMdcDriver) or `"mtconnect"` (make_driver hands the MTConnect driver port 8082 when none is set). Settings
  field *Connection*; the connection test explains a port of the other route (`settings.haas_port_hint`).
- Mail: 365 direct send default (port 25, STARTTLS, no login, host from the sender's domain); user decided internal
  recipients only (2026-11-27). Settings in data/notify.json (0600), edited via GET /api/notify, POST
  /api/settings/notify(-test), admin token. Log table `notifications` (shown as "Last e-mails"). Not in demo mode.
- Working hours (built 2026-11-27): send_when always|outside|inside, work_days "0,1,2,3,4" (Mon=0), work_start/
  work_end HH:MM (end < start = night shift, the after-midnight part belongs to the day before). check() does
  nothing outside the window (nothing marked sent); alarm age counts from max(alarm start, window_start()) so an
  alarm left active when the window opens is mailed once; waits/offline are mailed if still going on.
- Plan, not built yet: phase 2 morning summary, "stopped in AUTO mid-part" trigger, a "don't e-mail
  this again" link in the e-mail; phase 3 shift/day summary e-mail.

## 5h. DMG MDC alarms (2026-11-27, CLX m13)
- The MDC Alarms folder (ns=1;s=Alarms.<area>_<number>-<Field>) holds EVERY condition the control has known,
  not only active ones: 39 entries, 3 ActiveState 'Active'. Each has NativeAlarmId, ActiveState, Retain, Time,
  ReceiveTime, Message, Severity (801 alarm / 401 'M:' message). NumberOfActiveAlarms counts alarms only (1).
  The first driver read all 39 as active, stamped with the poll time -> dozens of "simultaneous" alarms.
- read_alarms now: browse folder children (names) -> batch read -ActiveState -> for Active ones batch read
  -Message and -Time. code = number after '_' (51_700051 -> 700051). Returns "ts" = the alarm's own Time.
- collector.track_alarms opens a new alarm at its own "ts" when given (sane range); store.alarm_open continues
  an existing row with the same machine/code/text/start (+-1 s) instead of inserting a duplicate after a restart.
- `--clear-alarms <id>` / tools\clear_alarms_pi.bat (stops the service, clears, starts) wipes one machine's history.

## 5f. DMG MORI MDC OPC UA driver (2026-11-25, CLX 450TC m13)
- DMG machines with an IoTconnector/CELOS expose a Machine Data Connector OPC UA server, NOT native SINUMERIK.
  `--probe <ip> --control siemens` connected (4840, anonymous, unencrypted) but every /Channel/State path was
  BadNodeIdUnknown. Added `--browse <ip>` (SiemensOpcUaDriver.browse_dump) to dump the whole address space.
- Real nodes (browse of the CLX, MDC 2.22.4): flat `ns=2;s=PartCounter|PartCounterOverall|PartsDesired|
  NumberOfActiveAlarms|EmergencyStop|MachineSerialNumber|CurrentRunTime`; channel `ns=2;s=Channel_<n>-
  ExecutionState|ControllerMode|CurrentNcProgram|NumberOfActiveTool|ToolName|Feed/Rapid/MainSpindleOverride`.
  ExecutionState 1 Running/2 Interrupted/3 Idle/0 Undefined; ControllerMode 1 Automatic/2 MdaMdi/3 JogManual.
  Active alarms (count>0) under MessagesAndAlarms/Alarms/<number>/Message (+ /Time).
- `drivers/dmg_mdc.py` DmgMdcDriver subclasses SiemensOpcUaDriver (reuses connect/client), control "dmgmdc".
  read() maps the above; read_alarms() polls NumberOfActiveAlarms and browses the Alarms folder (MDC sends no
  A&C events). No commissioning of the IoTconnector needed - this is the route that avoids the CELOS MTConnect
  path. Not yet run live in the monitor; mapping tested against the real browse values.

## 5e. Settings page (Nov 2026)

- ⚙ Settings in the header: admin password (first visit sets it; `tools\reset_admin_pi.bat` /
  `run.py --set-admin-password` resets it and invalidates logins), then a machine list with add / edit / remove,
  wait rules, program transfer mode and a *Test connection* (connect + one read with the form's values, 25 s
  limit, one test at a time). API: `GET /api/admin`, `POST /api/admin/{setup,login,logout}`, `GET /api/settings`,
  `POST /api/settings/{machine,delete,test}` with header `X-Admin-Token`.
- **config.toml stays the only config** (user's choice). `config_edit` changes only the lines of the edited
  machine: values are replaced in place (comment and its column kept), new keys go after the machine's last
  key, wait rules are rewritten as `[[machine.wait]]` tables at the end of the block, a new machine is appended
  at the end of the file. Block boundaries: comment lines after the last blank line before the next header
  belong to what follows (section separators). After an edit the file is parsed again; if anything outside that
  machine changed, or the machine is not exactly as intended, nothing is written. Previous version ->
  `data/config_backup/` (last 20).
- Only `FIELDS` are edited; other keys (`nodes`, `cycle_signal`, `transfer_roots`, ...) are kept and listed as
  "also set in config.toml". A default that wasn't written is not added; a key that was written is updated even
  to its default. Switching the control type removes the old type's FIELDS keys. Secrets are never returned.
- Apply: `Runtime.reload()` compares old/new machine dicts and only stops/starts the changed machine's worker
  (its open cycle is lost, like a restart for that machine). Removed machine: `store.forget_machine` (row out of
  `machines`, history kept, comes back with the same id). Disabled: shown OFFLINE. `[defaults]`/`[server]`/
  `[transfer]` changes still need a restart.
- **Deploy and config.toml**: the Pi's copy can now change. `after_deploy.sh` compares it with
  `data/config.deployed.toml` (written at each deploy, and by the first dashboard save if missing): changed on
  the Pi -> kept; changed on both -> Pi kept, warning; `deploy.bat` then copies the Pi's config back to the PC
  (old PC copy -> `config.toml.before_deploy`). The first deploy of this version still runs the old
  after_deploy.sh (it runs the copy already on the Pi) - harmless, as nothing was changed in the dashboard yet.
- First start without config.toml creates a minimal one, so a new site can add everything in the browser.

## 6. Raspberry Pi (permanent installation)

- **Raspberry Pi 4, Raspberry Pi OS Lite (32-bit)** - in Raspberry Pi Imager under "Raspberry Pi OS (other)".
  32-bit is required because the FANUC Linux library only exists as `armv7` (32-bit). The Pi 4 runs a 64-bit
  kernel even on the 32-bit OS: `uname -m` says `aarch64`, check `dpkg --print-architecture` = `armhf`.
- Imager: hostname, user, SSH on (password is fine, `setup_pi.bat` installs a key), wired network, Pi
  Connect not needed. A USB SSD/HDD instead of an SD card is recommended (powered drive if it is a 2.5" HDD).
- Set the Pi's address in `pi/pi_settings.local.bat` (`set PI=user@ip`; not in Git - `pi_settings.bat` only holds a
  placeholder and calls the local file), then run `setup_pi.bat` once from the PC:
  SSH key, upload, optional copy of the PC's history database, apt packages (cryptography etc. from Debian -
  no compiling), venv with `--system-site-packages`, systemd **user** service (+ linger, starts on boot,
  restarts on crash), nightly DB backup 02:15 (14 days).
- Workflow afterwards: the Windows folder is the master copy. Edit there, then `deploy.bat` (packs code +
  `config.toml`, never `data/`, keeps the previous version, restarts, shows the log). `tools\rollback_pi.bat`,
  `tools\logs_pi.bat` (copies the log to `data\monitor_pi.log`), `tools\probe_pi.bat <id>`, `tools\backup_pi.bat`.
- A pip warning "pyopenssl requires cryptography<45" appeared during setup; OPC UA worked regardless.
- Dashboard on a shop-floor screen (e.g. a Chromebox): just open `http://<pi-ip>:8080` full screen.
  `?machine=<id>` opens a machine's detail view, `?q=<text>` a program search.

## 7. Version control

The project is published under the **Apache License 2.0** (`LICENSE`; until 2026-11-14 it was AGPL-3.0-or-later).
`NOTICE.md` covers the FANUC FOCAS2 library, third-party packages and trademarks. The dashboard footer links to
the source (`/api/about`, `SOURCE_URL` in `machine_monitor/__init__.py`, override with `[server] source_url`). `.gitignore` keeps out
everything site-specific or licensed: `config.toml`, `pi/pi_settings.local.bat`, `data/` (database, copied PLC
files - those belong to the machine builder), `backups/`, `certs/`, `*.pcapng` recordings, `FOCAS/*` (only
`FOCAS/README.txt` is tracked). `.gitattributes` forces LF for `*.sh`, `*.service`, `*.timer`, `*.py` (they run
on the Pi - CRLF would break bash) and CRLF for `*.bat`. New sites: `GETTING_STARTED.md`. Keep site details
(IP addresses, customer program names, real NC programs) out of code, tests and docs.

## 8. Working agreements that proved useful

- **Ask for (or read) the probe output / log instead of guessing** control variable paths. Controls differ
  per software version and builder.
- Verify with real data: copy `data/monitor.db` and query it; most bugs were found by looking at actual cycle
  rows (e.g. the 88 s + 4 s split).
- When editing files on someone's PC through tools, make the edit, *then* copy, *then* verify the copy -
  never in parallel (a copy that ran before the edit finished caused confusing "reverted" files).
- Dashboard design: state colours carry meaning and always come with a text label; the small bar on each
  card is a proportion of the period, not a timeline; avoid pies for close values (the donut in the detail
  view is deliberately paired with exact bars).

## 9. Open ideas (not built)

- Show alarms on the timeline / cards (now only in the detail view, by choice).
- Exclude setup cycles from statistics.
- Settings page in the dashboard (machines, wait rules) instead of editing `config.toml`.
- Shop-floor TV view (large tiles).

## 5l. M00/M01 = waiting for operator (2026-12-10, proposed by the Haas tester in PR #4)
- Per machine `m00_waiting` (default false). Drivers that can tell a programmed stop from a feed hold / NC stop set
  `Sample.m_stop` ("M00", "M01", "M00 / M01"): FANUC (PMC DM00/DM01, now read at run 1 STOP as well as run 3 STRT),
  MTConnect (PROGRAM_STOPPED / OPTIONAL_STOP), Haas MDC and Haas MTConnect (part timer standing still while active).
  `MachineWorker.m_stop_wait` turns PAUSED + m_stop into WAITING ("operator") when the option is on; the part stays
  open (same path as operator_alarms). SINUMERIK / HEIDENHAIN: no reliable M00 signal - option not offered.
- Tests: tests/test_m00_waiting.py.

