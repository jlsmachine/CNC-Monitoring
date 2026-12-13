<h1 align="center">CNC Machine Monitoring</h1>

<p align="center">
  <b>See what every CNC machine in your shop is doing – live, on any screen.</b><br>
  Running or standing still, which program, how many parts, how long a part takes and who needs to act.<br>
  Free and open source · runs on a Raspberry Pi or a Windows PC · no cloud, no subscription, no extra hardware on the machines.
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: Apache 2.0" src="https://img.shields.io/badge/license-Apache%202.0-blue"></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-3776ab">
  <img alt="Runs on Windows and Raspberry Pi" src="https://img.shields.io/badge/runs%20on-Windows%20%7C%20Raspberry%20Pi-555">
  <img alt="FANUC, SINUMERIK, HEIDENHAIN, Haas, MTConnect, DMG MORI, Bambu Lab" src="https://img.shields.io/badge/controls-FANUC%20%C2%B7%20SINUMERIK%20%C2%B7%20HEIDENHAIN%20%C2%B7%20Haas%20%C2%B7%20MTConnect%20%C2%B7%20DMG%20MORI%20%C2%B7%20Bambu%20Lab-0ca30c">
</p>

<p align="center">
  <a href="docs/SETUP.md"><b>How to set up</b></a> &nbsp;·&nbsp;
  <a href="docs/MANUAL.md"><b>User manual</b></a> &nbsp;·&nbsp;
  <a href="docs/TECHNICAL.md">Technical reference</a> &nbsp;·&nbsp;
  <a href="tools/README.md">Tools</a> &nbsp;·&nbsp;
  <a href="../../releases">Download</a>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/dashboard-dark.png">
  <img alt="The dashboard: a card per machine with its status, program, cycle time and parts" src="docs/images/dashboard.png">
</picture>

## What you get

<table>
<tr>
<td width="50%" valign="top">

**Every machine at a glance**<br>
One card per machine: running, paused, waiting or in alarm, the program, how far the current part is, tool
life left and today's numbers. Colours you can read from across the shop.

<img src="docs/images/card-explained.png" alt="A machine card with numbered parts" width="330">

</td>
<td width="50%" valign="top">

**Who needs to act – now and soon**<br>
A tile lists the machines that wait for an operator or a robot, or are in alarm, longest first – and which
machines run out of tool life next.

<img src="docs/images/needs-attention.png" alt="The needs attention tile next to the machine cards">

</td>
</tr>
<tr>
<td valign="top">

**The day on one timeline**<br>
When each machine ran, waited or stood still, with every part underneath it. Today, a week, a month or a
whole year.

<img src="docs/images/timeline.png" alt="Timeline of all machines">

</td>
<td valign="top">

**Cycle times per program**<br>
Median, fastest and slowest time per program, and a trend of every part: machining time in blue, pauses in
orange. Find any part number in the whole history with the search box.

<img src="docs/images/cycle-times.png" alt="Cycle times per program and a trend chart">

</td>
</tr>
<tr>
<td valign="top">

**Programs to and from the machine**<br>
Fetch programs from the control or send them with a click – from your PC or straight from the program folder
on your server. Off until you switch it on per machine, with a backup of every replaced program.

<img src="docs/images/programs-transfer.png" alt="Program transfer next to the machine card">

</td>
<td valign="top">

**On your phone, by e-mail and in Home Assistant**<br>
The same dashboard on a phone, nothing to install. E-mail notifications when a machine stops with an alarm, waits
too long or goes offline – and built-in [Home Assistant](docs/MANUAL.md#home-assistant) MQTT Auto-Discovery for
live shop and machine sensors.

<img src="docs/images/phone.png" alt="The dashboard on a phone" width="330">

</td>
</tr>
</table>

And a little fun for the shop screen: this week's running hours against the best week so far, with a 🏆 when
the record falls.

<img src="docs/images/week-record.png" alt="Week record tile">

## How it works

<img src="docs/images/how-it-works.svg" alt="Machines on the shop network, the monitor on a Raspberry Pi or PC, and the dashboard on a shop screen, PC, phone and e-mail">

The monitor asks each control every second what it is doing, over the network connection the control already
has. It **only reads** – nothing on the machine changes, unless you send a program yourself. The history
stays on your own Raspberry Pi or PC, and every browser in the building can show the dashboard.

## Which machines work

| Control | Connection | What the machine needs | |
|---|---|---|---|
| **FANUC** 0i, 16i, 18i, 30i, 31i | FOCAS2 over Ethernet | Ethernet with FOCAS2 (port 8193) | ✅ in daily use |
| **SIEMENS SINUMERIK** 840D sl, ONE, 828D | OPC UA | The OPC UA option and a user for it | ✅ in daily use |
| **HEIDENHAIN** TNC 530, 620, 640, TNC7 | LSV2 | The DNC option (#18) | ✅ in daily use |
| **DMG MORI** with IoTconnector / CELOS | MDC (OPC UA) | The Machine Data Connector | ✅ in daily use |
| **Haas** NGC and classic | MTConnect (NGC, recommended) or Machine Data Collection | MTConnect on, or Setting 143 | ✅ verified on a VF-3SS (NGC 100.22), both connections · Setting 143 gives no alarm texts |
| **MTConnect** (Okuma, Mazak, …) | MTConnect agent | An MTConnect agent | 🧪 experimental |
| **Bambu Lab** X1C, H2D, P1S/P1P, A1 | Local MQTT over TLS (port 8883) | IP, Serial Number & LAN Access Code *(read-only; works without LAN-Only mode)* | ✅ verified on X1C and H2D · 🧪 P1S/P1P, A1 untested |

Details per control: [Technical reference](docs/TECHNICAL.md#per-control).

## Try it in five minutes – no machines needed

1. Download the newest version from [Releases](../../releases) (*Source code (zip)*) and unzip it, for example to `C:\CNC-Monitoring`.
2. Double-click **`install.bat`**. It installs Python if needed, and everything the monitor uses.
3. Double-click **`demo.bat`**. The dashboard opens in your browser (http://localhost:8080) with simulated
   machines and two days of history. Close the black window to stop the demo.

Ready for your own machines? Follow **[How to set up](docs/SETUP.md)** – step by step, from checking your
machines to a screen in the shop.

## Documentation

| | |
|---|---|
| 🛠️ **[How to set up](docs/SETUP.md)** | Installing, adding machines, a shop screen, the Raspberry Pi, e-mail. |
| 📖 **[User manual](docs/MANUAL.md)** | What everything on the screen means, and how to use it. |
| 🧰 **[Tools](tools/README.md)** | The helper scripts: checking a machine, Pi maintenance, repairs. |
| ⚙️ **[Technical reference](docs/TECHNICAL.md)** | Per-control details, how parts are detected, the config file, storage, API. |
| 🤖 **[AGENTS.md](AGENTS.md)** · **[AI_HANDOVER.md](AI_HANDOVER.md)** | For AI assistants and developers: install rules, architecture, lessons learned. |
| 🔒 **[SECURITY.md](SECURITY.md)** | What the dashboard protects, and what not. |

## Safety first

> **Reading only.** The monitor only *reads* from the controls. The one exception is program transfer, which
> writes NC programs to the control and is **off** until you switch it on per machine. Test every new
> control with the machine idle and someone at it – a careless file request once crashed a FANUC 0i-D
> (see `AI_HANDOVER.md` 5b). You use this software at your own risk (see the license: no warranty).

> **Closed network.** Viewing the dashboard needs no login and nothing is encrypted (no HTTPS); only changing
> machines needs the admin password. Run it only on your shop network, never exposed to the internet. See
> [SECURITY.md](SECURITY.md).

## Questions, ideas, a new control?

Open an [issue](../../issues) – especially if you tried it on a control that isn't marked ✅ yet, or on a
Haas. Pull requests are welcome.

## License

Copyright (C) 2026 Laurens Wijnschenk

Licensed under the **Apache License, Version 2.0** (see `LICENSE`). You may use, change and share it, also
commercially and in closed products, as long as you keep the copyright and license notices and state which
files you changed. It is distributed on an "AS IS" BASIS, **WITHOUT WARRANTIES** OR CONDITIONS OF ANY KIND.

FANUC's FOCAS2 library is not covered by this license. Only FANUC's Linux library for the Raspberry Pi is
included (unchanged, FANUC allows it to be redistributed); the Windows libraries are not - see `NOTICE.md`,
which also lists the third-party packages and trademarks.

This project is not affiliated with, endorsed by or supported by FANUC, Siemens, HEIDENHAIN, DN Solutions, Bambu Lab,
the Open Home Foundation (Home Assistant) or any other machine, control or software vendor. Their names are only used
to describe compatibility.
