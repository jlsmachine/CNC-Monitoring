# User manual

What everything on the dashboard means, and how to use it – for operators, planners and anyone who looks at
the shop screen. Setting the system up is described in [How to set up](SETUP.md).

[← Back to the overview](../README.md) · [How to set up](SETUP.md) · [Technical reference](TECHNICAL.md)

**On this page**
- [The screen at a glance](#the-screen-at-a-glance)
- [The machine cards](#the-machine-cards)
- [What the colours mean](#what-the-colours-mean)
- [The shop row and the week record](#the-shop-row-and-the-week-record)
- [Needs attention](#needs-attention)
- [Choosing a period](#choosing-a-period)
- [The timeline](#the-timeline)
- [Cycle times per program](#cycle-times-per-program)
- [The cycle log](#the-cycle-log)
- [One machine in detail](#one-machine-in-detail)
- [Sending and fetching programs](#sending-and-fetching-programs)
- [Searching a part or program](#searching-a-part-or-program)
- [On a phone or tablet](#on-a-phone-or-tablet)
- [E-mail notifications](#e-mail-notifications)
- [Home Assistant](#home-assistant)
- [Waiting for a robot or an operator](#waiting-for-a-robot-or-an-operator)
- [Questions](#questions)

---

## The screen at a glance

<img src="images/dashboard.png" alt="The dashboard with all machines">

From top to bottom:

1. **The bar at the top** – the period (*Today*, *Last 2 h* … or **📅 Period**), one machine or all, the
   search box and **⚙ Settings**.
2. **The shop row** – totals for all machines in the chosen period, and the week record.
3. **The machine cards** – one per machine, live.
4. **The timeline** – when each machine ran or stood still, with every part.
5. **Cycle times per program** and the **trend** of one program.
6. **The cycle log** – every part, one per line.

The page updates itself: live values every few seconds, the rest every 30 seconds. Leave it open on a screen
all day.

## The machine cards

<img src="images/card-explained.png" alt="A machine card with numbered parts" width="433">

1. **Name** of the machine and its kind of control.
2. **Status**, live – also shown as the coloured line at the top of the card. See [the colours](#what-the-colours-mean).
3. **Program** running or selected on the control.
4. **What's happening now**: *Cycle 2:17* (how long the current part has been running), the sub-program it is in,
   or *Stationary for 0:39* (how long it has been standing still).
5. **Tool life** (when the control manages tool life): how many parts the tools of this program can still make,
   and when they run out at the current pace (*Out ≈ 17:45*). It turns orange when it's nearly used up.
6. **The chosen period**: how much of the time the machine was running, the parts made and the parts aborted.
7. **Time per status** in the chosen period as one bar: green running, orange paused, grey standing still, and so on.

**Click a card** to see that machine in detail; click it again to go back to all machines.

## What the colours mean

| | Status | Meaning |
|---|---|---|
| <img src="images/state-running.svg" width="16" alt=""> | **Running** | The program runs in automatic mode. This is the time that counts as *running*. |
| <img src="images/state-setup.svg" width="16" alt=""> | **Setup / MDI** | Hand mode or MDI: setting up, measuring, jogging. |
| <img src="images/state-warmup.svg" width="16" alt=""> | **Warm-up** | A warm-up program is running. It doesn't count as running time and makes no parts. |
| <img src="images/state-paused.svg" width="16" alt=""> | **Paused** | Inside a part, but stopped: feed hold, M0 / M1, an operator check. |
| <img src="images/state-waiting.svg" width="16" alt=""> | **Waiting for operator** | The machine waits for someone: a message that needs an answer, tool life used up, an M00/M01 stop (if switched on for that machine), … |
| <img src="images/state-robot.svg" width="16" alt=""> | **Waiting for robot** | The machine waits for the robot or loader. |
| <img src="images/state-idle.svg" width="16" alt=""> | **Stationary** | Switched on, but not running a program. |
| <img src="images/state-alarm.svg" width="16" alt=""> | **Alarm** | The control is in alarm. |
| <img src="images/state-offline.svg" width="16" alt=""> | **Offline** | Switched off or not reachable over the network. |

## The shop row and the week record

<img src="images/shop-row.png" alt="The shop row">

Totals for **all machines** in the chosen period: the share of the switched-on time they were running, the
running hours added up, the parts and how many are running right now.

The last tile is always **this week** (Monday 00:00 to now), whatever period you chose: the running hours of
all machines together, with a bar towards the best week so far. When the record falls, the tile turns gold
with a 🏆 and a little confetti rains over the screen – and every machine that beats its own best week gets a
🏆 next to its name.

<img src="images/week-record.png" alt="A new week record">

## Needs attention

<img src="images/needs-attention.png" alt="Needs attention and tool life coming up" width="700">

When there is room next to the cards, a tile shows:

- **Needs attention** – machines in alarm, paused, or waiting for an operator, the longest first.
  *✓ No machine needs an operator* when all is well.
- **Tool life coming up** – which machines run out of tool life next, with the clock time (when the machine
  keeps producing at its usual pace) or the production time left.

Click a line to go to that machine.

## Choosing a period

The quick buttons show **Today**, the **last 2 / 8 / 24 hours** or the **last 7 days**. **📅 Period** offers more:

<img src="images/period.png" alt="The period menu" width="600">

- **Rolling**: the last 7, 30 or 90 days, or 12 months (including today).
- **Calendar**: this or last week, month, quarter or year. Weeks run Monday to Sunday.
- **Custom**: any from–to date. The same date twice is one day.

**◀ ▶** step to the previous or next period of the same size: October → September, week 49 → week 48.
The period is part of the address in the browser, so you can bookmark it or send it to someone.

## The timeline

<img src="images/timeline.png" alt="The timeline">

Per machine, two bars:

- **Upper bar** – the status over time, in the [colours](#what-the-colours-mean) above.
- **Lower bar** – the parts: one block per part, **dark** = completed, **red** = aborted.

Move the mouse over the bars to see times, programs and states. For periods longer than about a week the
timeline shows one bar per day.

## Cycle times per program

<img src="images/cycle-times.png" alt="Cycle times per program and the trend">

**Left**: every program that ran in the period, per machine: how many parts were completed and aborted, the
**median** cycle time (the middle value – one strange part doesn't change it), the fastest, the slowest, and
the average running time per part.

**Right**: click a program to see the **trend** of every part: the bar is the cycle time, **blue** is the
time the machine was running and **orange** the time it was paused inside the part. The dashed line is the
median. Long orange pieces show where time is lost.

## The cycle log

<img src="images/cycle-log.png" alt="The cycle log">

Every part, newest first:

| Column | Meaning |
|---|---|
| **Cycle time** | From the start of the part to its end, including pauses. Time waiting for a robot or operator is *not* included. |
| **Running** | The time the program was actually running. |
| **Paused** | Feed hold, M0 / M1 and the like, inside the part. |
| **Waiting** | Waiting for the robot or an operator inside the part. |
| **Result** | ✓ **Completed**, ✕ **Aborted**, or **Partial** (the part was already running when the monitor started – it counts as a part, but not for cycle times). |
| **Ended by** | How the end was detected: *Part counter*, *Program finished*, *Program end (M30)*, *Reset*, *Cancelled* … |
| **Sub-programs** | The sub-programs and macros of this part, with their time. |

*(latched)* after a program name: the control doesn't report its main program, so the monitor kept the first
program it saw at the start of the part.

**Export CSV** downloads the list for Excel.

## One machine in detail

Click a card (or choose the machine in the list at the top). The card grows:

- **Cycle 7:47 of usually 15:14 · ready ≈ 15:26** – how far the current part is, compared with the median of
  the last 10 parts of this program, and when it will be done.
- The **mode** (AUTO, MDI, JOG), the sub-program it is in now and the tool in the spindle.

Below it, for the chosen period:

<img src="images/machine-detail.png" alt="The detail view of one machine">

- **Time per status** – the ring and the bars: where the time went.
- **Parts per program** – what was made.
- **Tools in this program** – per tool the running time per part, and the tool life the control reports.
- **Alarms & messages** – what's active on the control right now, and how often and how long each alarm
  occurred in the period. This is information only: alarms never change the counted times.

## Sending and fetching programs

Only on machines where it is switched on in Settings (it's **off** by default). When a machine is selected,
**Programs on (machine)** appears next to its card:

<img src="images/programs-transfer.png" alt="Programs on the control, and the program folder on the server">

- **Left: the control.** Choose a drive at the top (*CNC memory*, *Memory card*, …) and a folder.
  - **Fetch**: tick programs and click *↓ Fetch selected to PC* – they download to your computer.
  - **Send**: drag a file onto the drop area, or click *Choose file…*. It goes into the folder that is open.
- **Right: the program folder on your server** (if set up in Settings): the newest files first, with a filter.
  **Send →** puts a program on the control in one click.
- **History** shows everything that was sent or fetched, and when.

The monitor protects you: it won't touch a program that is protected on the control or that is selected or
running, it asks before replacing a program (and keeps a copy of the old one), and it can ask for a PIN before
sending.

## Searching a part or program

Type a part number or program name in the **search box** at the top and press Enter. It searches **all
history**, not just the chosen period. Part of a name is enough; `*` is a wildcard.

<img src="images/search.png" alt="Search results">

Per machine and program: when it was made first and last, how many, and the cycle times – the median of all
time and of the last 10. Click a row for every part and its trend. Handy for quoting: *how long did this part
take last time?*

## On a phone or tablet

Open the same address on your phone (on the shop Wi-Fi). The cards are stacked under each other, and
everything works the same.

<img src="images/phone.png" alt="The dashboard on a phone" width="420">

## E-mail notifications

When it's set up (**⚙ Settings → ✉ E-mail notifications**, see [How to set up](SETUP.md#10-e-mail-when-a-machine-needs-someone)),
the monitor sends **one e-mail when a problem starts** – not again while it lasts:

- **Every new alarm**, except door / guard open and the texts you put on the *Don't e-mail* list. The same alarm
  is mailed again only after a cooldown (30 minutes).
- **Waiting for the robot or an operator** longer than a set time (10 minutes).
- **Offline** longer than a set time (30 minutes).

**When** can be *always*, *only outside working hours* or *only during working hours*. A problem that is still
there when the window opens – a machine left in alarm at the end of the day – is mailed at that moment.

Every e-mail says which machine, the program, the tool, what is going on, the current state and since when,
and has a link to the machine on the dashboard. *Last e-mails* in the settings shows what was sent.

## Home Assistant

The monitor has built-in **Home Assistant MQTT Auto-Discovery**: every active machine and the shop totals appear
automatically as devices and entities in Home Assistant, so you can build dashboards, shop-floor status lights,
or mobile alerts without installing any custom integration or HACS add-on.

- **What you need**: an MQTT broker on your network (such as the Mosquitto add-on in Home Assistant) with Home
  Assistant's standard **MQTT** integration enabled.
- **Strictly read-only**: the monitor only publishes read-only sensors and binary sensors from its own database.
  Nothing is ever written to the CNC controls.

### Setting it up

1. Open **⚙ Settings** (top right) and click **⌂ Home Assistant (MQTT)**.
2. Tick **Home Assistant MQTT on**.
3. Enter the **Broker host** (e.g. `homeassistant.local` or the broker's IP address) and **Port** (`1883` for
   plain MQTT, `8883` for TLS). If your broker uses TLS, tick **Use TLS** (and **Allow self-signed TLS cert**
   if it uses a local self-signed certificate).
4. Enter **Username** and **Password** if your broker requires login.
5. *(Optional)* Under **Topics & Home Assistant devices**, adjust the **Base topic** (`cnc_monitoring`),
   **Discovery prefix** (`homeassistant`), **Publish interval (s)** (default `5`), **Shop device name**
   (`CNC Shop`), or **Dashboard URL** (adds a direct link to each machine's dashboard page on its Home Assistant
   device).
6. Click **Test connection** to verify login and connectivity, then click **Save**. The status bar at the top
   shows *Connected*, how many machines are published, and the last publish time.

### What appears in Home Assistant

Under **Settings → Devices & services → MQTT**, Home Assistant automatically creates:

- **One Shop hub device** (named *CNC Shop* by default) with shop-wide totals: total machines, running, waiting,
  in alarm, offline, total parts today, this week's running hours, the weekly record hours, and whether the
  weekly record has been beaten.
- **One device per active machine** (linked to the Shop hub) covering:
  - **Live status & cycle** – State, Mode, Program, Subprogram, Cycle Elapsed, Cycle Progress (%), Cycle ETA,
    Running, Online, and Waiting (with `waiting_for` attribute).
  - **Production & utilization (today)** – Parts Today, Completed Cycles Today, Aborted Cycles Today,
    Utilization Today (%), and Running Hours Today.
  - **Alarms** – Alarm (on/off), Active Alarms count, and Active Alarm text.
  - **Tools & tool life** – active Tool, Tool Life Left (parts, when managed by the control), and Tool Life
    Expired.
  - **Bambu Lab printer extras** *(only on Bambu Lab printers)* – Nozzle Temperature, Bed Temperature, Print
    Progress (%), Current Layer, and Total Layers.

Adding, renaming, disabling or removing a machine in **⚙ Settings** updates Home Assistant automatically. If
Home Assistant restarts, the monitor detects its birth message and republishes every device and state.

## Waiting for a robot or an operator

Some waiting looks like running to the control: a robot handshake macro, a robot loading program between
parts, or a message on the control that waits for an answer. You can tell the monitor about these per machine
in **⚙ Settings → Edit**:

- **Waiting for robot / operator** – a program name (for example `9021` or `LOAD_PRODUCT.H`). While it runs,
  the machine shows *Waiting for robot* or *Waiting for operator*, and that time is not counted as machining.
  *Pause*: the wait is inside the part. *End*: the part is done when the wait starts.
- **Alarms = waiting for operator** – a message number or text, for example `PLC 215`.
- **M00/M01 stop = waiting for operator** – for shops where an M00 means the operator has to do something (FANUC, MTConnect and Haas machines). A feed hold still shows as *Paused*.
- **Warm-up programs** – shown as *Warm-up*, no part, not counted as running time.

## Questions

**Why is the cycle time longer than the running time?**
The cycle time runs from the start to the end of a part, including pauses inside it (feed hold, M0 / M1, an
operator measuring). *Running* is only the time the program actually ran. The difference is in *Paused*.

**What is a *Partial* part?**
A part that was already running when the monitor started or lost the connection for a while. It counts as a
part, but its time isn't complete, so it's left out of the cycle times.

**Why does a machine show *Stationary* while it is switched on?**
*Stationary* means: on, but no program running in automatic mode. Running time only counts when a program
really runs.

**The part count differs from the control's counter.**
On FANUC the monitor follows the part counter of the control; it has to count on M30. Other controls count
when the program finishes. Aborted programs are not counted as parts. See the
[Technical reference](TECHNICAL.md#how-startend-is-detected-sub-programs-and-m-code-macros).

**Can the monitor damage something on the machine?**
It only reads. The one exception is sending programs, which you switch on per machine and which asks before
replacing anything.

**Light or dark?**
The dashboard follows the light / dark setting of your device.
