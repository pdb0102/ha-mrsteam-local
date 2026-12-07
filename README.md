# Mr. Steam (local) for Home Assistant

> **Unofficial project:** not made, endorsed, or supported by Mr. Steam or Gecko Alliance. Use it at your own risk (see the [Disclaimer](#disclaimer)).

A Home Assistant custom integration for Mr. Steam steam generators that have a
**SteamLinx** module. It talks to the module over your local network, with no cloud, no
account, and no extra Python packages.

## Disclaimer

- **This is an unofficial project.** It is not made, endorsed, or supported by Mr. Steam
  or Gecko Alliance. Product names (Mr. Steam, SteamLinx, TempoFlex, in.touch, and
  others) are trademarks of their respective owners, used here only to describe
  compatibility.
- **There is no warranty.** The software is provided as is, without warranty, under the
  MIT License (see `LICENSE`). Use it at your own risk. The authors are not liable for
  any damage or injury arising from its use.
- **A steam room can cause injury.** Follow the manufacturer's safety instructions. You
  are responsible for any automation or voice command that starts your steam shower.

## What it does

The SteamLinx module is a Gecko in.touch2 board inside the steam generator. It speaks
Gecko's in.touch2 protocol on UDP port 10022 on the local network, with no login. The
SteamLinx app uses the same protocol, but goes through Gecko's relay server.

This integration speaks that protocol directly. Home Assistant sees the steam session
(on or off, minutes left, phase, water, problems, and the room temperature ) as soon as
the module pushes a change.
It can stop a session, change a running session within limits you set, and, if you allow
it, start one.

## What it doesn't do

- It doesn't replace the wall control, and it doesn't police it. Sessions started at the
  wall control or in the app are shown as they are.
- It isn't for hot tubs. In.touch2 hot tubs speak the same protocol but use different
  byte layouts, and a community integration ("Gecko", available through HACS/Marketplace) already
  covers them. This integration turns a hot tub module away.
- It uses no code from that community library, which is GPL-licensed. It does use some
  of the byte meanings published there, as facts; the byte table below marks which.
- It isn't for Mr. Steam's newer **iSteamX** and **Bliss** controls. Those talk to Mr.
  Steam's cloud instead, and a separate community integration (domain `mrsteam`) covers
  them. This one is for **SteamLinx** modules (Gecko in.touch2) on the local network.

## Tested hardware

- **One reference unit.** It runs pack firmware "MrSteam 90 v11.0" with the structure
  files `MrSt_C03.xml` and `MrSt_S03.xml`, and it has a wireless TempoFlex control and
  AutoFlush. It has no aroma pump and no chroma light.
- **Two sources for byte meanings.** *seen* means we observed it on the reference unit;
  *G* means it comes from Gecko's own layout, as published in the community library.
  *read* means the byte was present in a real read.
- **Other firmware is untested.** A unit running "MrSteam 5 v20.3" misbehaves with the
  community integration (its issue #263: wrong status, writes that time out). We don't
  know whether this integration works on it. If your module names other structure
  files, the integration only reads, never writes, and shows a repair notice. In that
  case, please send a diagnostics dump (see below).

## Installation

**With HACS/Marketplace** (the Home Assistant Community Store): add this repository as a custom
repository (type "Integration"), install "Mr. Steam (local)", and restart Home Assistant.

**By hand:** copy `custom_components/mrsteam_local` to `/config/custom_components/` and
restart Home Assistant.

Tested on Home Assistant 2026.10.4 (the test suite) and 2026.11.3.

## Setup

Home Assistant finds the module on its own and lists it under "Discovered", because the
module's DHCP host name starts with `intouch2`. You can also add the integration yourself
and type in the module's address.

Either way, you then name the device. The module's own name is filled in for you (the
SteamLinx app may offer no way to change it). The name you choose becomes the device
name, and the entity IDs follow it.

Next, open the integration's options (Configure):

| Option | Default | Notes |
|---|---|---|
| Maximum session length (minutes) | 15 | Can't be above the unit's own maximum, and never above 60. |
| Maximum temperature | 43.3 °C (110 °F) | The unit's factory setting. Must be within the unit's own range, and never above 46.1 °C (115 °F). You enter it in °C with one decimal or in whole °F, depending on how your Home Assistant is set, and it is rounded to the nearest step the unit knows (a tenth of a °F). |
| Allow Home Assistant to start the steam shower | off | Off when you install the integration. |

The manual says: "Limit your use of steam to 10-15 minutes until you are certain of your
body's reaction." The default of 15 minutes is the upper end of that advice. Raise the
limits for yourself if you want to.

**Hard caps.** Above your limits, the code sets two caps of its own: **60 minutes and
46.1 °C (115 °F)**. At 120 °F the unit sounds a 90 dB alarm. No option goes above the
caps, whatever the unit reports about its own range; anyone who wants more has to change
the code. The integration checks the caps on the unit's raw value, after every conversion
and rounding. If the unit reports limits for itself that make no sense (0, 0xFFFF, or a
minimum above the maximum), the options page offers nothing, and the integration writes
no minutes and no temperature.

## Entities

For a device named "Steam Shower":

| Entity | What it does |
|---|---|
| `switch.steam_shower` | Turns the steam on and off. Turning it on works only if you've allowed Home Assistant to start the steam shower in the options. Turning it off always works. |
| `number.steam_shower_minutes` | Session minutes, from 2 up to your limit. |
| `number.steam_shower_target_temperature` | Target temperature, up to your limit. Depending on how your Home Assistant is set, it is in °C in 0.5 ° steps (a service call can set any value to one decimal) or in °F in 1 ° steps. |
| `sensor.steam_shower_minutes_left` | Counts down; 0 when the steam is off. |
| `sensor.steam_shower_phase` | `off`, `filling`, `heating`, `at_temperature`, or `drain_pending`. We haven't seen `at_temperature` (heater off while a session runs) yet. |
| `sensor.steam_shower_room_temperature` | The room temperature, from the sensor in the wall control. It might show "unknown"; see below. |
| `binary_sensor.steam_shower_water` | Water in the generator. |
| `binary_sensor.steam_shower_autoflush_pending` | On while the steam is off and the drain is still held shut. With AutoFlush, the drain opens exactly two hours after the steam goes off (measured on the reference unit), and the generator is empty about 20 seconds later. |
| `binary_sensor.steam_shower_problem` | On when any error flag is set; the attributes name the flags (power fail, Prr1-Prr4, H2O2, slave H2O2, key stuck, flash). |
| `switch.steam_shower_aroma`, `switch.steam_shower_chroma` | The aroma and chroma requests. Available only while the steam is on. Disabled when you install the integration. |
| `sensor.steam_shower_firmware` | For example, "MrSteam 90 v11.0". |

**Room temperature.** The temperature sensor is in the wall control, so the reading is
the temperature of the air around the control. On the TempoFlex, it only reports the
temperature while a session is running and someone has pressed a button on the control
during that session. The rest of the time, the sensor shows "unknown". Other controls might
always report the temperature. You will see "unknown" whenever the steam is off,
and also possibly during a session started from Home Assistant or the app, until
someone uses the control. As soon as the steam goes off, the sensor goes back to
"unknown".

The unit doesn't always clear its reading when a session ends (at least with the TempoFlex);
sometimes seems to hold on to the last one for days. So the integration only trusts a reading
once it has seen it change while the steam is on. If Home Assistant restarts in the middle
of a session, the sensor shows "unknown" until the reading next changes.

While the reading changes, the unit sends a new value every few seconds. Home Assistant
shows it in °C or °F, depending on how it's set. One odd case: a reading of exactly 77.0 °F
(25.0 °C) looks just like "no reading" to the integration, so it shows as "unknown" too. The
[byte table](#byte-table-mrst-structure-version-3) explains why.

**Minutes and temperature while the steam is off.** Every time the steam goes off, the
unit puts back its own defaults (20 minutes, 43.3 °C). So while the steam is off, the two
numbers hold the values for the next session. Home Assistant stores them and keeps them
across restarts. They start at your limit or the unit's default, whichever is lower.
While the steam is on, they show and change the unit's live values. You can raise or
lower a running session even if Home Assistant isn't allowed to start the steam (someone in
the shower may ask by voice), always within your limits.

**Starting from Home Assistant.** When you turn the switch on:

1. If Home Assistant isn't allowed to start the steam, the integration refuses and tells
   you where to change that.
2. If the module isn't connected, its byte layout is unknown, or an error flag is set,
   the integration refuses and gives the reason.
3. It writes "on", once, and confirms it.
4. It writes the minutes, then the temperature, and confirms each. Both are within your
   limits.
5. If any of these writes fails, or any error at all happens after "on", it writes "off"
   again and reports the failure. That includes "on" itself: if the unit doesn't show
   that it is on, the start has failed.

Between steps 3 and 4, the unit runs on its own defaults for about a second.

**Confirming a write.** A write counts as confirmed once the unit shows the new value,
through a push or a read-back, and only then. The unit's acknowledgment (`PACKS`)
confirms nothing: the module sends its answers to every connected client (the app, other
tools), so an acknowledgment may be an answer to someone else. For the same reason, the
integration accepts a read only when it is whole, with the length it asked for and, for
the status block, the block's fixed bytes (pack type and structure versions). A read
also never overrides a value that the unit pushed after the read was requested. Minutes,
temperature, aroma and chroma are sent up to three times while the unit doesn't show the
new value. "On" goes out only once, and "off" has its own rule (below).

**No fighting the wall control.** "On" is sent exactly once per start. If a push shows
that someone turned the steam off at the control during a start, Home Assistant stops
writing and says so. A read alone doesn't count as proof of that.

**While a start is running** (normally 1-3 seconds), an "off" waits for the start to end
and then goes out at once, a second "on" is ignored (logged, no error), and any other
command fails at once. A command sent while the module is unavailable also fails at
once. Nothing is queued or sent later. "Off" is the exception, because turning the steam
off is always safe: it goes out at once, even when Home Assistant believes the
connection is lost, and is sent again every second until the unit shows off, for at
most 8 seconds.

**Restart, reload, and removal.** If the integration is restarted, reloaded or unloaded while a steam session *started from Home Assistant* is still running, the steam session will be ended during shutdown. If the end of the steam session cannot be confirmed during shutdown and the integration comes back up within 30 seconds (after a reload, not a restart) and finds the session still running, it takes the session back as something it started. Turning the steam off at shutdown protects against automations that are interrupted and would otherwise never turn it off.

Sessions started at the wall control or in the app are left alone. A session that Home
Assistant started and someone has since continued at the control is turned off, though, because the integration won't be able to tell.

## The TempoFlex 10-minute rule

The TempoFlex manual (PUR100547, "Using SteamLinx with TempoFlex") says:

- A SteamLinx start only warms the room, for 10 minutes.
- Pressing any TempoFlex button except ON/OFF continues the session.
- If nobody touches the control, the generator turns off after 10 minutes. It then
  refuses remote starts for 30 minutes, unless someone starts it at the docked control.

Starts from this integration go through the same module, so the rule very likely applies
to them too. We haven't seen it happen yet. The integration shows the end after
10 minutes as an ordinary "off". If a start it made ended by itself after about
10 minutes, and the unit doesn't confirm a start in the next 30 minutes, the integration
reports that start as refused for this reason. It doesn't try again later. Other wall
controls may have no such rule.

So with a TempoFlex, a start from Home Assistant in effect means "warm up the steam
room": the person continues the session at the control.

## Safety

1. Starting from Home Assistant is opt-in.
2. Your limits are enforced in two places: the Home Assistant entities and the library's
   write allow-list. Above both are the hard caps in the code: 60 minutes and 115 °F
   (46.1 °C).
3. The integration only ever writes five addresses, each within a fixed range. It never
   writes on/off as 2 (diagnostic mode).
4. A start that can't be completed within the limits is turned off again.
5. No command is queued or sent later.
6. If the byte layout is unknown, the integration only reads.
7. If the connection drops during a session, the unit's own timer still ends the session.
8. With a TempoFlex, Mr. Steam itself ends an untouched remote start after 10 minutes.
   That is the manufacturer's safeguard, not this integration's; the integration keeps
   its own rules regardless.

Please also keep in mind:

- An automation can start a steam room that someone is in, or that nobody is watching.
- Anything on your local network can already run the module without a login. This
  integration doesn't change that.
- It is not made by Mr. Steam or Gecko Alliance.

## Byte table (MrSt structure version 3)

The status block starts at 0x0100 and is 82 bytes long; the config block starts at
0x0000 and is 18 bytes long. Temperatures are tenths of a °F above 32 (raw ÷ 18 = °C;
780 = 110 °F = 43.3 °C). The marks in the Source column are explained under
[Tested hardware](#tested-hardware).

| Address | Size | Meaning | Source | Used for | Written |
|---|---|---|---|---|---|
| 0x0100 | 1 | steam: 0 off, 1 on (2 = diagnostic mode) | G, seen | steam switch | 0 or 1 only, **never 2** |
| 0x0101 | 1 | pause | G | not in v1 | never |
| 0x0102 | 1 | aroma request | G, seen | aroma switch | 0 or 1 |
| 0x0103 | 1 | chroma (light) request. With a TempoFlex, the ChromaSteamX light hangs on the control's wireless receiver, and this byte did not move when the light button was pressed | G | chroma switch | 0 or 1 |
| 0x0105 | 2 | session minutes; the unit puts back 20 at every off. The wall control offers 2-60 in 2-minute steps; the unit also took 23 | G, seen | minutes | 2 to the minutes limit; **never above 60 (hard cap in code)** |
| 0x0107 | 1 | program: user, program 1, program 2 | G | not in v1 | never |
| 0x0108 | 2 | target temperature; the unit puts back 780 at every off | G, seen | target temperature | unit minimum to the temperature limit; **never above 830 = 115 °F = 46.1 °C (hard cap in code)** |
| 0x010C | 1 | clock, hour | seen | not used | never |
| 0x010D | 1 | flags: bit 4 water in the generator, bit 6 master | G, seen | water sensor | never |
| 0x010F | 1 | bit 3 heater state | G, seen | not used | never |
| 0x0110-0x0111 | 2 | error flags. 0x0110: bit 0 power fail, bit 1 Prr2, bit 2 Prr1, bit 3 H2O2, bit 4 slave H2O2, bit 5 key stuck, bit 6 flash, bit 7 Prr3; 0x0111: bit 0 Prr4 | G | problem sensor | never |
| 0x0112 | 1 | "jumpers"; meaning unknown | G | diagnostics only | never |
| 0x0113 | 2 | the unit's most minutes (60 on the reference unit) | G, read | caps the minutes limit | never |
| 0x0115 | 1 | keypad type | G | diagnostics only | never |
| 0x0116 | 2 | room temperature again: the reading at 0x0128, about 5 °F higher and rounded to a whole °F (on the reference unit, 520 when 0x0128 was 470, and 600 when it was 551). 500 (27.8 °C) once the unit has cleared the reading | G, seen | recognizing "no reading" | never |
| 0x0119-0x0124 | 12 | 0x0119-0x011A boot ID (word), 0x011B boot revision, 0x011C boot release; 0x011D pack type (13); 0x011F-0x0120 core ID (word; 90 here), 0x0121 core revision (11), 0x0122 core release (0): "MrSteam 90 v11.0"; 0x0123-0x0124 config and status library versions (3, 3) | G, read | firmware sensor | never |
| 0x0125 | 2 | minutes left | G, seen | minutes-left sensor | never |
| 0x0127 | 1 | outputs: bit 0 drain held shut, bit 1 aroma, bit 2 heater, bit 3 fill valve, bit 4 chroma | G, seen | phase and AutoFlush sensors | never |
| 0x0128 | 2 | room temperature, from the sensor in the wall control, in tenths of a °F above 32 like the target temperature (Gecko's layout calls it the "K1000 temperature"). Live only during a session in which someone has pressed a button on the control. After the session, the unit either clears it to 450 (25.0 °C) or keeps the last reading | G, seen | room temperature sensor | never |
| 0x0000-0x0011 | 18 | config: two stored programs, units, minimum (0x000B) and maximum (0x000D) temperature, valve types | G, read | min and max cap the temperature limit | **never; the config block is not written** |

The firmware sensor shows `MrSteam <core ID> v<core revision>.<core release>`. The
problem sensor names the error flags as listed above. It shows a bit that has no name by
its address and number (for example, "0x0111 bit 2"), and any bit that is set counts as
a problem.

The room temperature sensor shows 0x0128, but only while the steam is on, and only once
the value has changed during that session: the unit sometimes keeps a session's last
reading long after the steam has gone off. When the unit does clear the reading, it
holds 0x0128 at 450 and 0x0116 at 500, and the sensor shows "unknown" when it sees
exactly that pair. Either value on its own can be a real reading. The catch is that a
real reading of 77.0 °F (450) comes with 0x0116 at 500 as well, so that one reading
shows as "unknown" too. 0x0116 itself isn't shown, because it only repeats 0x0128 less
precisely.

**Not known yet** (the first real test will tell): whether the unit takes a target
temperature that isn't a whole °F. Most 0.5 °C steps aren't; 43.5 °C, for example, is
110.3 °F. If the unit doesn't take it, the read-back shows that, and Home Assistant
reports the change as not confirmed (a start then turns the steam off again).

## Other firmware? Please send a diagnostics dump

If your module names structure files other than `MrSt_C03.xml` and `MrSt_S03.xml`, or the
values look wrong, open the device in Home Assistant, click the three dots, choose
"Download diagnostics", and attach the file to an issue in this repository. The dump
holds the raw status and config blocks, the structure files, and the firmware bytes. The
module's MAC address and your host are removed.

### Without installing anything: `tools/dump.py`

If your unit behaves differently, or you want to know whether this integration will
understand it before you install it, `tools/dump.py` records what your module says. It is
a single file, needs only Python 3.8 or newer (on a Mac, Windows, Linux, or Home
Assistant's terminal add-on), and doesn't need this integration.

```sh
python3 dump.py                # finds the module on your network
python3 dump.py 192.0.2.50     # or give its address
```

**It only asks and listens.** It contains no code that writes to the module or the
generator, and it never sends update commands; a test in this repository checks that. It
greets the module, asks for its structure files, its version numbers, and its radio
channel (the same questions the SteamLinx app asks), and reads the status and config
blocks. Then it guides you through a few steps **at your steam shower's own control**:
turn it on, change the time, change the temperature, press the aroma and light buttons,
turn it off. Press Enter after each step, or type `s` to skip it. Do the steps only when
you are there and the room is safe to steam. The tool records every change the module
reports while you do them.

The result is one text file with a decoded summary, a comparison with the reference unit
(pack "MrSteam 90 v11.0"), and every raw message. **The tool replaces your module's MAC
address and name** (with `00:00:5e:00:53:01` and "Module"), so you can attach the file to
an issue as it is. Options: `--no-guide` to only listen, `--minutes N` to record longer,
`--scan` to also read the module's memory from 0x0000 to 0x03FF (read-only), and
`--keep-ids` to keep the real MAC and name.

**Close the SteamLinx app while recording.** The module sends its answers to every
connected client, and the answers carry no address, so two programs reading at the same
time can mix up each other's answers.

## For developers

- `custom_components/mrsteam_local/intouch2/` is a small library with no Home Assistant
  imports: `wire.py` (the message format), `layout.py` (the byte table and the write
  allow-list), and `client.py` (one UDP session).
- `tools/fake_module.py` is a stand-in module on 127.0.0.1, built from the protocol and
  the byte table. Every test runs against it; no test talks to a real module. Like the
  real module, it can send one client's read answers to every client.
- `tools/watch.py <host>` watches a real module, read-only. It has no write code.
- `tools/smoke_ha.py` runs one session in a bare Home Assistant core against the stand-in
  module.

To run the tests:

    uv venv --python 3.14 .venv
    uv pip install --python .venv/bin/python -r requirements_test.txt
    .venv/bin/python -m pytest -q
    .venv/bin/ruff check . && .venv/bin/ruff format --check .

## Acknowledgments

Most of the byte meanings marked *G* in the byte table come from the Mr. Steam layout
published in gazoodle's [geckolib](https://github.com/gazoodle/geckolib), which derives it
from Gecko's own `SpaPackStruct.xml`. Thank you! It let us put names to bytes we could
otherwise only watch change. This project shares no code with geckolib or its Home
Assistant integration, [gecko-home-assistant](https://github.com/gazoodle/gecko-home-assistant):
the messages themselves were decoded from the SteamLinx app's traffic and a real unit, and
the code was written without reference to theirs.

## License

MIT. See `LICENSE`.
