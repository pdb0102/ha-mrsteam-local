# Mr. Steam (local): design

This is the design of a Home Assistant custom integration for Mr. Steam steam generators that have a SteamLinx module. Section 11 records the decisions, and section 12 lists the open questions.

## 1. What it is and what it isn't
- It talks to the SteamLinx module on the local network, using Gecko's in.touch2 protocol on UDP port 10022. It needs no cloud, no account, and no outside Python packages. License: MIT.
- It was written for one owner's steam shower and is shared for other SteamLinx owners to use.
- It is not made by Mr. Steam or Gecko Alliance, and they do not support it.
- It doesn't replace the wall control, and it doesn't police it.
- It isn't for hot tubs. Their in.touch2 packs speak the same protocol but use different byte layouts, and a community integration already covers them.
- **Why a separate integration:** the community `gecko` integration serves Gecko's hot-tub packs and has basic Mr. Steam support. This integration was written to have a dedicated Mr. Steam steam shower integration. Its domain, `mrsteam_local`, clashes neither with Home Assistant's own cloud-based Gecko integration nor with the community `mrsteam` integration for Mr. Steam's iSteamX / Bliss controls, which go through Mr. Steam's cloud.

## 2. Tested hardware and sources
- **One reference unit:**
  - It runs pack firmware "MrSteam 90 v11.0", with the structure files `MrSt_C03.xml` and `MrSt_S03.xml`.
  - It has a wireless TempoFlex control and AutoFlush. It has no aroma pump and no chroma light.
- **Two sources for byte meanings.** Section 5 marks each byte with its source:
  - *seen*: we observed it on the reference unit;
  - *G*: it comes from Gecko's own layout, as published in the community library. We take facts from that library, not code.
- **Newer firmware is untested.** A unit running "MrSteam 5 v20.3" misbehaves with the community integration (its issue #263): the status is wrong and writes time out. We don't know whether our client works on it. The README asks owners of other firmware for a diagnostics dump.

## 3. Language and components
The integration is written in Python, because Home Assistant requires it. Everything lives in one repository:

| Part | Purpose |
|---|---|
| `custom_components/mrsteam_local/intouch2/` | **A standalone library with no Home Assistant imports.** `wire.py` is the message format only: it builds and parses messages and has no network code. `layout.py` holds the byte table of section 5 as data, along with the write allow-list. `client.py` is one asyncio UDP session with one module. |
| `custom_components/mrsteam_local/` | The Home Assistant part: config flow, options, coordinator, entities, diagnostics. |
| `tools/fake_module.py` | The stand-in module that every test runs against (section 10). |
| `tools/watch.py` | A read-only watcher for a real module. It has no write code. |
| `tools/smoke_ha.py` | Runs one session in a bare Home Assistant core against the fake. |
| `tests/` | Library tests and Home Assistant tests. |

The library sits inside the integration so it gets installed alongside the integration for easy debugging. It can still be imported and tested without Home Assistant.

## 4. How the client talks to the module
**The messages** (all established on the reference unit):
- **Discovery:** the client sends `<HELLO>1</HELLO>` to port 10022. The module answers `<HELLO>SPA<mac>|<name></HELLO>`.
- **Requests:** every request is wrapped as `<PACKT><SRCCN><client id></SRCCN><DESCN>SPA<mac></DESCN><DATAS>…</DATAS></PACKT>`. The client id is random for each start: "IOS" followed by a UUID (the form that worked).
- **Pings:** `APING`, which the module answers with `APING` plus one 00 byte. **The module ignores a client until it has answered that client's ping**, and it pushes changes only to clients that keep pinging.
- **Structure files:** `SFILE` → `FILES,<config file>,<status file>`.
- **Reads:** `STATU seq start(2) length(2)` → one or more `STATV` chunks (index, next, length, data). A chunk holds up to 39 bytes, so the 82-byte block arrives in three (39 + 39 + 4). "Next" is the index of the following chunk, or 0 on the last one. **Accept a read only when every chunk from 0 to the last has arrived; otherwise ask again.** A lost first chunk once made a naive reader place the other two at 0x0100. A real exchange, scrubbed, is in `tests/vectors/real-read-2026-12-02.txt`.
- **Pushes:** `STATP` carries a count, then address(2) plus two bytes for each change. The client acknowledges with `STATQ seq`.
- **Writes:** `SPACK seq 0D length 46 03 03 address(2) value`. The module answers `PACKS`, then pushes the change as a `STATP`.

**How a session runs:**
1. **Connect:** send HELLO, ping until answered (6 s limit), send SFILE, then read 0x0100 × 82 and 0x0000 × 18. Only then do the entities become available.
2. **Unknown structure files:** if the files are not `MrSt_C03.xml` and `MrSt_S03.xml`, the integration only reads. It never writes, and it raises a repair notice that asks for a diagnostics dump.
3. **Keep alive:** ping every 3 s.
4. **Resync:** read the 0x0100 block again every 5 minutes. If bytes have changed without a push, log it and count it. Other clients have reported pushes that stop without warning.
5. **Lost connection:** when no ping has been answered for 15 s, the entities become unavailable. The client reconnects after 5 s, then backs off to 60 s.
6. **Write:**
   1. Send.
   2. Wait up to 2 s for `PACKS`.
   3. Confirm the new value from the push, or by reading it back.
   4. Try up to 3 times, then report an error.
7. **No queued commands.** A command sent while the module is unavailable fails at once. A command is never sent later.
8. **Other clients:** the app and other tools may talk to the module at the same time (two of our own clients worked side by side on the reference unit). **Answers reach every connected client** (seen 2026-12-02): a client receives the `STATV` chunks of other clients' reads, and a `STATV` carries no address, so the client cannot tell which read a chunk answers. `PACKS` very likely reaches every client too. Therefore:
   - Accept an assembled read only when its length is the one asked for **and** its fixed bytes are right (status block: pack type 13 at 0x011D, structure versions 3 and 3 at 0x0123–0x0124).
   - **A read answer never overrides a value that a push reported after the read was requested.**
   - `PACKS` confirms nothing; only the unit showing the value does.
9. **Decisions rest on values from pushes.** We believe "someone else turned the steam off" from a push of 0x0100 = 0, not from a read alone. **A read that would change a byte we already know is believed only when the next read agrees** (unless a push of that byte settles it first). A read answer carries no sequence number, so a late answer to an older read can arrive as the answer to a newer one, and another client's chunk can be spliced in. The first read after a connect has nothing to compare against; there the fixed-byte check guards chunk 0, which holds on/off and the error flags.
10. **Reads get five tries.** Measured on the reference unit, 15 % of reads failed when we asked every 1.4 s, and about 1.6 % at one read every 10 s. Failures did not cluster: at most two came in a row.

## 5. Byte table (MrSt structure version 3)
The status block starts at 0x0100 and is 82 bytes long; the config block starts at 0x0000 and is 18 bytes long. Temperatures are tenths of a °F above 32 (raw ÷ 18 = °C above 0; 780 = 110 °F = 43.3 °C).

| Address | Size | Meaning | Source | Used for | Written |
|---|---|---|---|---|---|
| 0x0100 | 1 | steam: 0 off, 1 on (2 = diagnostic mode) | G, seen | steam switch | 0 or 1 only, **never 2** |
| 0x0101 | 1 | pause | G | not in v1 | never |
| 0x0102 | 1 | aroma request | G, seen | aroma switch | 0 or 1 |
| 0x0103 | 1 | chroma (light) request. With a TempoFlex, the ChromaSteamX light hangs on the control's wireless receiver, and this byte did not move when the light button was pressed | G | chroma switch | 0 or 1 |
| 0x0105 | 2 | session minutes; the unit puts back 20 at every off. The wall control offers 2–60 in 2-minute steps; the unit also took 23 from us | G, seen | minutes | 2 to the minutes ceiling; **never above 60 (hard cap in code)** |
| 0x0107 | 1 | program: user, program 1, program 2 | G | not in v1 | never |
| 0x0108 | 2 | target temperature; the unit puts back 780 at every off | G, seen | target temperature | unit minimum to the temperature ceiling; **never above 830 = 115 °F = 46.1 °C (hard cap in code)** |
| 0x010C | 1 | clock, hour | seen | not used | never |
| 0x010D | 1 | flags: bit 4 water in the generator, bit 6 master | G, seen | water sensor | never |
| 0x010F | 1 | bit 3 heater state | G, seen | not used | never |
| 0x0110–0x0111 | 2 | error flags. 0x0110: bit 0 power fail, bit 1 Prr2, bit 2 Prr1, bit 3 H2O2, bit 4 slave H2O2, bit 5 key stuck, bit 6 flash, bit 7 Prr3; 0x0111: bit 0 Prr4 | G | problem sensor | never |
| 0x0112 | 1 | "jumpers"; meaning unknown | G | diagnostics only | never |
| 0x0113 | 2 | the unit's most minutes (60 on the reference unit) | G, read | caps the minutes ceiling | never |
| 0x0115 | 1 | keypad type | G | diagnostics only | never |
| 0x0116 | 2 | room temperature again: the reading at 0x0128, about 5 °F higher and rounded to a whole °F. Seen as (0x0128, 0x0116): (470, 520), (486, 540), (523, 570), (551, 600), which fits 0x0116 = round((0x0128 + 50) / 10) × 10 (an observation on one unit, not a documented rule). 500 (27.8 °C) once the unit has cleared the reading | G, seen | recognizing "no reading" (section 6) | never |
| 0x0119–0x0124 | | 0x0119–0x011A boot ID (word), 0x011B boot revision, 0x011C boot release; 0x011D pack type (13); 0x011F–0x0120 **core ID (word; 90 here)**, 0x0121 core revision (11), 0x0122 core release (0): "MrSteam 90 v11.0"; 0x0123–0x0124 config and status library versions (3, 3) | G, read | firmware sensor | never |
| 0x0125 | 2 | minutes left | G, seen | minutes-left sensor | never |
| 0x0127 | 1 | outputs: bit 0 drain held shut, bit 1 aroma, bit 2 heater, bit 3 fill valve, bit 4 chroma | G, seen | phase and AutoFlush sensors | never |
| 0x0128 | 2 | room temperature, measured by the sensor in the wall control (on the reference unit, the TempoFlex), in tenths of a °F above 32 like the target temperature. Gecko's layout calls it the "K1000 temperature". Live only while a session runs and someone has pressed a button on the control during it; pushed every few seconds while it changes. After an off, the unit either clears it to 450 (25.0 °C) or keeps the last reading; it has done both (section 6) | G, seen | room temperature sensor | never |
| 0x0000–0x0011 | 18 | config: two stored programs, units, **minimum (0x000B) and maximum (0x000D) temperature**, valve types | G, read | min and max cap the temperature ceiling | **never; the config block is not written** |

**Hard caps, in code only**: **60 minutes and 115 °F (46.1 °C, raw 830)**. At 120 °F the unit sounds a 90 dB alarm. No setting can go above the caps, whatever the unit reports about itself; anyone who wants more has to change the code. The caps are checked on the raw value, after every conversion and rounding.

**The write allow-list lives in the library** (`layout.py`, enforced in `client.py`), apart from Home Assistant. It holds the five addresses and their value ranges from the table above. Nothing else is ever written.

## 6. In Home Assistant
**Device:** the config flow asks for the device's name and suggests the module's own name ("My Steamer" by default; the SteamLinx app may offer no way to change it). The name becomes the device name and the config entry title, and the entity ids follow it. The owner can rename the device later in Home Assistant as usual. The manufacturer is "Mr. Steam"; the model and software version come from the pack bytes. The entity ids below are for the name "Steam Shower".

| Entity | What it does | At install |
|---|---|---|
| `switch.steam_shower` | Turns the steam on and off. On works only when the "may start" setting is on (section 7). Off always works. | enabled |
| `number.steam_shower_minutes` | Session minutes, from 2 to the minutes ceiling, in 1-minute steps | enabled |
| `number.steam_shower_target_temperature` | Temperature device class. Its native unit follows Home Assistant's unit system, so nothing is converted twice: **°C in 0.5 ° steps** (raw = round(°C × 18); a service call may set any value to one decimal), or °F in 1 ° steps (raw = (°F − 32) × 10). Values are rounded to the nearest; the hard cap is checked on the raw value. | enabled |
| `sensor.steam_shower_minutes_left` | Counts down; 0 when off | enabled |
| `sensor.steam_shower_phase` | `off`, `filling`, `heating`, `at_temperature`, `drain_pending`. Not yet seen: `at_temperature` (heater off while running). | enabled |
| `sensor.steam_shower_room_temperature` | The wall control's room temperature (0x0128). Temperature device class, state class measurement, native unit °F (raw ÷ 10 + 32), one decimal; Home Assistant converts it for metric users. Unknown while the steam is off, and during a session until the reading has changed (below). | enabled |
| `binary_sensor.steam_shower_water` | Water in the generator | enabled |
| `binary_sensor.steam_shower_autoflush_pending` | On while the steam is off and the drain is still held shut. With AutoFlush, the drain opens **exactly two hours after off** (measured on the reference unit), and the generator is empty about 20 s later. | enabled |
| `binary_sensor.steam_shower_problem` | On when any error flag is set; an attribute names which | enabled |
| `switch.steam_shower_aroma`, `switch.steam_shower_chroma` | The requests for an aroma pump and a chroma light. Available only while the steam is on, as on the wall control. | **disabled** |
| `sensor.steam_shower_firmware` | For example, "MrSteam 90 v11.0" (diagnostic) | enabled |

Not in v1: pause, stored programs, and the clock. The byte table keeps all three, so adding them later is a small job.

**Room temperature.** The temperature sensor is in the wall control, and the unit reports its reading in two places: 0x0128 in tenths of a °F above 32, like the target temperature, and 0x0116, the same reading about 5 °F higher and rounded to a whole °F. The entity shows 0x0128; 0x0116 is used only to recognize "no reading". What we saw on the reference unit:
- The unit has a reading only while a session is running **and** someone has pressed a button on the control during that session (any button) - this behavior might be specific to the wireless TempoFlex, a wired control might always report; untested. A session started from Home Assistant stayed without a reading for all of its 6 minutes. In another session, the reading appeared at the first press of the temperature button.
- What happens at off varies. After one session, both words went back to their placeholders about a second after the off. After the next, the unit kept the last reading (487 at 0x0128, 540 at 0x0116), and still held it four days later. We don't know what decides it.
- When the unit does clear the reading, both words hold fixed placeholders: 450 at 0x0128 (25.0 °C) and 500 at 0x0116 (27.8 °C). (The same values were observed by another Mr. Steam user in a bug report on the Gecko integration).

So the two words can't tell a live reading from one left over from an earlier session, and the sensor goes by the session instead: **it shows a reading only while the steam is on, and only once the reading has changed during that session.** The client keeps track (`Status.room_temperature` is `None` the rest of the time):
- While the steam is off, or the module isn't answering, there is no reading, and the client remembers what the words hold.
- While the steam is on, the reading counts from the first time it differs from what was remembered, and keeps counting until the steam goes off or the module is lost. A reading that arrives in the same push as the start counts at once.
- The placeholder pair is never a reading: the sensor is unknown whenever 0x0128 is 450 **and** 0x0116 is 500, and before both are known. Either value alone is no sign, because either can be part of a real reading. A real reading of exactly 77.0 °F (450) would come with 0x0116 = 500 too, so it shows as unknown for as long as the reading stays there.
- When Home Assistant starts or reconnects in the middle of a session, it can't know whether the reading it finds is live, so the sensor stays unknown until the reading next changes.

The price is small: a live reading that happens to equal the leftover one stays unknown until it moves by a tenth of a degree. In practice, the sensor is unknown whenever the steam is off, and during any session in which nobody has touched the control yet. That includes every session started from Home Assistant, until someone presses a button.

**Minutes and temperature while off.** The unit resets both to its own defaults every time the steam goes off (20 min, 43.3 °C), and writes while off are untested. So while the steam is off, the two numbers hold the values for the next session in Home Assistant, kept across restarts. They start at the ceiling or the unit's default, whichever is lower. While the steam is on, the numbers show and change the unit's live values. **Raising or lowering a running session's minutes or temperature is allowed whether or not "may start" is on** (someone in the shower may ask by voice), always within the ceilings. "May start" governs only turning the steam on.

**A start from Home Assistant** (switch on):
1. If "may start" is off: refuse, and say where to turn it on.
2. If the module is not connected, its structure files are unknown, or an error flag is set: refuse, and say why.
3. Write on. Confirm it.
4. Write the minutes, then the temperature. Confirm each. Both are within the ceilings.
5. If any write in steps 3–4 fails, or **any error of any kind** happens after step 3: write off (again, if needed), and report the failure.

Between steps 3 and 4, the unit runs on its own defaults for about a second.

**Around the start sequence**:
- **No fighting the wall.** A write counts as confirmed once the unit shows the target value after the write was sent (through a push or a read-back). `On` is not sent again once the unit has shown to be on. If someone else turns the steam off during the sequence, the sequence stops writing and reports it.
- **"Off" during the sequence waits for the sequence to end** (normally 1–3 s), then goes out at once. The generator itself can be stopped at any time, including while it fills and heats; only our own few writes are not interrupted.
- **A second "on" while a sequence runs is ignored**: it is logged, not queued, and no error is shown.
- **Restart, reload, or unload:** if the integration is restarted, reloaded or unloaded while a steam session *started from Home Assistant* is still running, the steam session will be ended during shutdown. If the end of the steam session cannot be confirmed during shutdown and the integration comes back up within 30 seconds (after a reload, not a restart) and finds the session still running, it takes the session back as something it started. Turning the steam off at shutdown protects against automations that are interrupted and would otherwise never turn it off.
- **"Ours" is forgotten whenever the unit is seen off, and when in doubt the session is not ours**: after a disconnect, or after a failed start whose off was not confirmed, a session found running is left alone. An HA-started session is bounded anyway, by the unit's own timer and, with a TempoFlex, by its 10-minute rule.
- **"Ours" is decided when shutdown begins**, and nothing that happens during the shutdown itself changes it (losing the connection meanwhile does not clear it).
- **"On" is sent exactly once per start.** If it is not confirmed, the start has failed and gets an off.
- **An off is always safe to send.** It goes out even when the client believes the connection is lost, and it is re-sent until the unit shows off, within a bound. **It is sent first and waited on afterward:** a pending read never delays its repeats. At shutdown the off goes first, and the whole close stays under 15 s (Home Assistant allows 20).

**The TempoFlex's own rule for remote starts** (TempoFlex manual PUR100547, "Using SteamLinx with TempoFlex"):
- A SteamLinx start only warms the room, for 10 minutes.
- Pressing any TempoFlex button except ON/OFF continues the session.
- If nobody touches the control, the generator turns off after 10 minutes. It then refuses remote starts for 30 minutes, unless someone starts it at the docked control.

Our local starts go through the same module, so the rule very likely applies to them too. We have not seen it yet. The integration:
- shows the end after 10 minutes as an ordinary off;
- treats a start that is not confirmed during the 30 minutes as refused, and says why ("the steam shower refuses remote starts for 30 minutes after an untouched warm-up");
- does not try again.

We still have to find out whether any byte marks "warming up, not yet continued at the control", or the 30 minutes (section 12). Other wall controls may have no such rule.

**Sessions started at the wall control or by the app** are shown as they are, even when they are above Home Assistant's ceilings. Home Assistant can lower the minutes or temperature, or stop the session. It never raises them past its ceilings.

**For voice assistants and automations:** set the two numbers, then call `switch.turn_on`; `switch.turn_off` stops the session. The sensors give the minutes left and the phase. With a TempoFlex, a start from an assistant or automation in effect means "warm up the steam room": the person continues the session at the control.

## 7. Settings
The config flow asks for the host. The options page holds:
- **Maximum session length (minutes):** 15 by default. It cannot be set above the unit's own maximum (0x0113).
- **Maximum temperature:** 43.3 °C (110 °F) by default, shown in the owner's unit (°C with one decimal). It cannot go above the hard cap (46.1 °C, 115 °F) or the unit's maximum, or below the unit's minimum (config block).
- **"Allow Home Assistant to start the steam shower":** off at install. The page quotes the manual: "Limit your use of steam to 10-15 minutes until you are certain of your body's reaction."

Why these defaults: 15 minutes is the upper end of the manual's advice, and 43.3 °C (110 °F) is the unit's own factory setting. Owners can raise them for themselves.

## 8. Safety summary
1. Starting from Home Assistant is opt-in.
2. The ceilings are enforced in two places: the Home Assistant entities and the library's allow-list. Above both are the hard caps in code: 60 minutes and 115 °F (46.1 °C).
3. Only five addresses are ever written, each within a fixed range. On/off is never written as 2 (diagnostic mode).
4. A start that cannot be completed within the ceilings is turned off again.
5. No command is queued or sent later.
6. If the byte layout is unknown, the integration only reads.
7. If the connection drops during a session, the unit's own timer still ends the session.
8. With a TempoFlex, Mr. Steam itself ends an untouched remote start after 10 minutes. That is the manufacturer's safeguard, not ours; the integration keeps its own rules regardless.
9. The README carries the manual's warnings and these plain notes:
   - an automation can start a steam room that someone is in, or that nobody is watching;
   - anything on the local network can already run the module without a login, and this integration does not change that;
   - it is not made by Mr. Steam or Gecko.

## 9. Discovery and identity
- **DHCP discovery:** the manifest matches the module's DHCP host name, `intouch2*`, so Home Assistant offers the setup on its own. The flow then sends HELLO and SFILE. It turns away a module whose pack is not MrSt (a hot tub) and points the owner to the hot-tub integration.
- **Manual setup:** the owner types in the host.
- **Both paths** end on the same form, which asks for the name (with the module's name filled in); then the integration is added. The ceilings and "may start" are on the options page afterward.
- **Unique id:** the module's MAC, from the HELLO answer.

## 10. Testing
- **The stand-in module** (`tools/fake_module.py`, UDP on loopback) is built from the protocol in sections 4 and 5 and nothing else. Its identity is made up: a MAC from the documentation range `00:00:5E:00:53:xx` and the name "Test Steamer". It provides:
  - **Protocol:** the ping gate, FILES, chunked STATV, STATP with STATQ, SPACK with PACKS.
  - **A session timeline, which can run faster than real time:** filling for about 55 s, refill blips every 25–30 s, a minute countdown, the reset to defaults at off, and the drain held shut and then released after a delay.
  - **Wall-control events:** start, stop, and the aroma and chroma buttons.
  - **The room temperature:** the placeholders by default; a reading (set by the test, with 0x0116 derived from it by the formula in section 5) once a button is pressed at the control during a session; after an off, the placeholders again about a second later, or (as an option) the last reading kept, as the reference unit has also done.
  - **The TempoFlex rule:** an untouched remote start ends after 10 minutes, and remote starts are then refused for 30 minutes.
  - **Faults:** loss (including one lost chunk of a read), delay, pushes that stop silently, unknown structure files, writes that get no answer, and a module restart that forgets its clients.
- **Library tests:**
  - wire-format vectors taken from the real captures, with the MAC replaced;
  - the client's behavior against the fake.
- **Home Assistant tests** use `pytest-homeassistant-custom-component`, a test-only dependency in a `.venv`. They cover:
  - the config flow, the options and the ceilings, and the entities;
  - every path of the start sequence, including failures;
  - "no queued commands".
- **`tools/smoke_ha.py`** runs one session in a bare Home Assistant core of the version in use (2026.11.3), against the fake.
- **Review:** everything that can start steam (the switch, the start sequence, the allow-list) had three independent reviews. Their findings are now tests: `tests/test_session_rules.py`, `tests/test_second_review.py`, `tests/test_third_review.py`, and their Home Assistant counterparts.

## 11. Decisions (2026-12-02)
1. **Name:**
   - The domain is `mrsteam_local` and the title is "Mr. Steam (local)".
   - Why: `gecko` clashes with HA's own integration, and a plain `mrsteam` could clash with an official one later.
2. **Minutes and temperature while off:** the numbers hold the next session's values in Home Assistant (section 6).
   - The alternative needs one harmless test (no steam): does the unit keep values written while it is off? If it does, the numbers could write to the unit directly.
   - Holding them in Home Assistant works either way.
3. **Default ceilings:** 15 minutes and 43.3 °C. Owners set their own on the options page.
4. **Aroma and chroma:** available only while the steam is on, as on the wall control.
5. **The `at_temperature` phase:** offered now, although we have not seen it yet.
6. **Sessions started at the wall control:** shown, not policed.
7. **The name:** asked for at setup, with the module's name as the default.

## 12. Open questions
- **Settled 2026-12-02:** the TempoFlex's light button is its CHROMA button. The ChromaSteamX light hangs on the control's receiver, and the presses never reached the generator (0x0103 stayed 0). The flower button (AROMA, 0x0102) does reach it, even on a unit without an aroma pump. So during a session it is a usable button inside the shower.
- How the TempoFlex's 10-minute rule shows in the bytes, and whether it applies to local starts (section 6).
- Whether the unit accepts a target temperature that is not a whole °F (a raw value that is not a multiple of 10; the app and the wall only send whole °F). The read-back after each write shows it. If the unit does not, write the nearest whole °F.
- Whether a minutes write during a session restarts the countdown or only changes the session length (the 2026-12-01 numbers suggest minutes left = new length − time run).
- **Settled 2026-12-02:** the room temperature is in the module's memory. It comes from the sensor in the wall control and is at 0x0128 (tenths of a °F) and, rounded and about 5 °F higher, at 0x0116. The unit reports it only while a session runs and someone has pressed a button on the control during it; once it clears the reading, both hold placeholders (450 and 500). See section 6.
- What makes the unit clear the room temperature after an off, or keep the last reading instead. It has done each once (2026-12-02). The sensor doesn't depend on the answer (section 6).
- **Settled 2026-12-02:** AutoFlush opens the drain exactly two hours after off; the generator is empty about 20 s later.
