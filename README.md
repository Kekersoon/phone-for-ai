# Phone for AI / SIMVoiceBridge — a SIM7600G-H modem as a voice front-end for a desktop AI voice session

## What it is

Give a desktop AI assistant its own phone number. A Windows PC, a
SIM7600G-H USB dongle and any SIM card are all it takes:

- The bridge watches the modem's AT port for incoming calls and answers
  **any** number after a 15-second ring window.
- During that window, a voice session in the Muse desktop app is
  auto-started by UI automation (a helper clicks the app's Call button —
  see `start_session.py`).
- Two-way PCM audio (16 kHz, mono) is bridged between the modem's USB
  audio port and the app: the caller's voice is played into a VB-CABLE
  input that the app uses as its microphone, and the app's voice —
  played to the speakers — is captured via Stereo Mix and sent back to
  the caller, through a voice-activity gate.
- Caller handling follows a scenario file
  (`CALLER_SCENARIOS.example.md`): one trusted number is the owner
  himself; every other caller gets a polite message-taking greeter in
  English and **zero** personal data.
- Outgoing calls and SMS are available through a tiny control channel:
  drop a `cmd.json` next to the script
  (`{"action":"dial","number":"+1..."}`, `{"action":"hangup"}`,
  `{"action":"sms","number":"+1...","text":"..."}`).
- Incoming SMS are actually *read*, not just logged: on arrival the
  bridge fetches the text from SIM storage and appends it as a JSON
  line to `sms_inbox.jsonl` next to the script, where any watcher (a
  cron job, a dashboard, the assistant itself) can pick it up and
  deliver it to the owner.

## Architecture

```
                        ┌──────────────────────── Windows PC ────────────────────────┐
                        │                                                            │
  caller ⇄ cellular ⇄ SIM7600G-H ── AT commands (COM5) ──► phone_bridge.py            │
                        │        └── PCM audio (COM4, 16 kHz mono) ──┐               │
                        │                                            │               │
                        │   downlink: modem PCM ─► resample 48 kHz ─► VB-CABLE Input │
                        │                                            (= app mic)     │
                        │                                            ▼               │
                        │                                     Muse desktop app     │
                        │                                     (voice session)      │
                        │                                            │ voice out     │
                        │                                            ▼               │
                        │   uplink: speakers ─► Stereo Mix capture ─► high-pass      │
                        │         filter ─► VAD gate (RMS + hangover) ─► downsample  │
                        │         16 kHz ─► modem PCM ─► caller                      │
                        │                                                            │
                        │   on first RING: phone_bridge.py ─► start_session.py      │
                        │   (clicks the app's Call button, pixel-verifies the        │
                        │    mic-confirmation modal if it appears)                   │
                        └────────────────────────────────────────────────────────────┘
```

## Requirements

**Hardware**

- SIM7600G-H USB dongle (the Waveshare-style 4G dongle works) + any
  active SIM.
- A Windows PC that stays on, with the dongle plugged directly into a
  USB port (not a hub).

**Driver — read this first**

- You need the **classic SIMCom USB driver package** for the SIM7600
  family (the one that enumerates a Modem port, an AT port, an Audio/PCM
  port, an NMEA port and a Diagnostics port).
- The vendor's *current* driver pack is built for 5G modules
  (SIM8200-class) and does **not** work for this dongle — it installs
  without errors and gives you nothing usable. Find the classic package
  (community mirrors of the SIMCom "4G modem" Windows 10 driver are
  commonly used); expect port numbers like COM5 (AT) / COM4 (Audio) —
  yours may differ, set them in `config.json`.

**Software**

- Python 3.12 with `pyserial`, `sounddevice`, `numpy`, `pillow`.
- [VB-CABLE](https://vb-audio.com/Cable/) (free virtual audio cable).
- The Muse desktop app, with a dedicated chat for the phone line, and
  its microphone set to **CABLE Output**.
- A "Stereo Mix" recording endpoint on your sound card (Realtek usually
  has one; it may be disabled — see `scripts/enable_stereomix.ps1`).
- **USB selective suspend must be OFF** (see War story 8).

## Setup

1. **Driver & ports.** Install the classic SIMCom driver, plug in the
   dongle, and note the AT and Audio port numbers in Device Manager.
2. **VB-CABLE.** Install it and reboot. You should get *CABLE Input*
   (playback) and *CABLE Output* (recording) endpoints at 48 kHz.
3. **Stereo Mix.** Make sure a Stereo Mix recording endpoint exists and
   is enabled. If it exists but is disabled at the registry level, adapt
   and run `scripts/enable_stereomix.ps1` elevated (the endpoint GUID in
   it is machine-specific — read the comment inside), then reboot.
   Set your default playback to the real speakers and, in the Muse app,
   the microphone to **CABLE Output**.
4. **USB power.** Disable USB selective suspend for the active power
   plan (Power Options, or `powercfg` — the USB settings subtree), AC
   and DC.
5. **Config.** Copy `config.example.json` to `config.json` and set your
   trusted number and ports:
   ```json
   { "trusted_number": "+10000000000", "at_port": "COM5", "pcm_port": "COM4", "answer_delay_s": 15 }
   ```
6. **Scenarios.** Copy `CALLER_SCENARIOS.example.md` to your own
   scenarios file, fill in the placeholders, and give it to your
   assistant — it is the script the voice session follows per caller.
7. **Adapt `start_session.py`.** The process name, window geometry and
   click coordinates at the top of the file are layout-specific:
   position your app window, measure the sidebar chat entry and the Call
   button, and adjust `APP_PROCESS`, `WIN_RECT`, `CLICK_CHAT`,
   `CLICK_CALL` (and the dialog fractions `DLG_*` if your layout
   differs).
8. **Run.** `pythonw phone_bridge.py` from the repo folder. Watch
   `phone_log.txt` and `status.json`.
9. **Optional autostart.** Run `scripts/register_autostart.ps1` to
   register a Task Scheduler logon task that starts the bridge and
   restarts it on failure.
10. **Manual modem reset** (if the audio path ever wedges while the
    bridge is down): `scripts/modem_cfun_reset.ps1`.

## War stories

Every item below cost real debugging time on a live line. They are the
actual value of this repo.

**1. CPCMREG answers late.** The command that switches on the modem's
USB audio (`AT+CPCMREG=1`) is echoed back instantly, but the `OK` can
arrive up to ~3 seconds later. A fixed 600 ms read captures only the echo
and the activation never lands — the call connects with no audio at all.
Poll the reply until `OK`/`ERROR` actually shows up. And pre-arming
CPCMREG *before* answering returns `ERROR`: it can only be issued during
a call.

**2. The USB PCM port is effectively half-duplex at connect.** Whichever
direction streams at full rate first starves the other. If the session's
greeting floods the uplink the moment the call connects, the caller's
voice gets literally zero bytes for the whole call. Fix: a
downlink-priority gate — the uplink thread waits until ~2 s of downlink
PCM (64 KB) has actually been received (or 8 s pass) before its first
write. More generally: never write silence into this port; gate the
uplink on voice activity and keep the port idle while the caller talks.

**3. Stereo Mix hums, and a naive VAD believes it.** The Stereo Mix
return path carries an inaudible low-frequency rumble (energy at
8–34 Hz, RMS ~0.03, peaks ~0.08) even in total silence. A voice-activity
gate on the raw signal reads the rumble as speech, flaps open/closed
mid-phrase, and chops the session's voice into pops. Fix: two cascaded
one-pole high-pass stages (~200 Hz) *before* the gate — the rumble drops
>30 dB, the telephone band passes untouched — a gate threshold of 0.01
on the filtered signal, and a ~2 s hangover so the gate doesn't click
shut in the pauses between sentences.

**4. The modem's audio interface wedges — progressively, then silently.**
Across successive calls the audio path degrades: first a call loses its
downlink mid-conversation, later calls start with zero bytes in one or
both directions — while AT commands keep answering normally, so nothing
looks broken. `AT+CFUN=1,1` (full modem reboot, ~30 s to re-register)
revives it completely. The bridge therefore resets the modem
prophylactically after **every** call, and also whenever a finished
call's stats show a dead path (CPCMREG unconfirmed, repeated write
timeouts, zero bytes). ~30 s of line unavailability after each call is
the cheap price.

**5. CPCMFRM can be silently dropped right after a reboot.** The 16 kHz
PCM format is set with `AT+CPCMFRM=1`, but issued too early after a
reset — before the modem's audio stack is ready — the command is
accepted and ignored. The call then runs at 8 kHz: the caller's voice
arrives at half rate (speech recognition hallucinates wildly from the
time-stretched garbage), and the session's voice plays back slowed and
muffled, "from a barrel". Fix: never fire-and-forget — set CPCMFRM and
**read it back** (`AT+CPCMFRM?`) until the modem confirms `1`, both at
startup and again at the start of every call.

**6. The voice session will not stay alive — and noise doesn't help.**
The desktop app's voice session terminates itself after ~5–6 minutes of
silence. Feeding it low-level band noise does not reset the timer (it
appears to count speech activity, not sound), so a permanent keep-alive
is a dead end. Fix: don't keep it alive at all — start it *on demand*.
The 15-second ring window is exactly enough: on the first `RING` the
bridge fires `start_session.py`, which raises the app window and clicks
Call; by the time the bridge answers, the session is up.

**7. The app sometimes asks first — and UI Automation can't see it.**
Sometimes the Call click is answered by a modal: "Start audio call? The
app will use your microphone" — [Start call] [Cancel]. It appears
inconsistently, and UI Automation is blind inside this app (only the
window chrome is exposed), so there is no element to invoke. Fix:
pixel-verified clicking. The dialog is recognized by two patch checks
that must *both* match — the dialog card is white and its Cancel button
is a filled black rounded rect — and only then is the Start button
clicked. When there is no dialog, nothing extra is clicked.

**8. Windows can put the dongle to sleep mid-call.** USB selective
suspend is allowed to power down the modem's USB device; the audio path
dies in ways that look exactly like the modem wedge. Disable selective
suspend for the active power plan (both AC and DC) before blaming the
modem.

**9. An SMS arrival is not an SMS read.** At first the bridge treated
`+CMTI` as a log line — "incoming SMS stored" — and moved on. The text
itself stayed in SIM storage, unread, and nothing anywhere noticed. It
took a deliberate test message from the owner ("just a test to see
whether you'd notice :)") to expose the hole: the line had a fully
working *voice* path and a write-only *text* path. Fix: the AT reader
thread itself (the only port reader, so the exchange can't race)
services the arrival — `AT+CMGR` the stored index, parse
sender/time/body, append a JSON line to `sms_inbox.jsonl`. A watcher
outside the bridge delivers new entries to the owner.

## Limitations

- **Single line.** One call at a time; a `dial` command during a live
  call is refused, and there is no conference/hold juggling.
- **Windows-only**, and tied to one desktop app's UI layout — the
  coordinates in `start_session.py` are yours to adapt.
- The modem audio wedge (War story 4) is worked around with resets, not
  root-caused. If you find the real cause, please share it.
- Call audio quality is telephone-grade by design: 16 kHz mono PCM.

## Contributing

Ideas and optimizations are very welcome — cleaner session-start
mechanisms, a root cause for the modem wedge, better gating, ports to
other modems. Open an issue or a PR.

## Built by

Built in one long morning by a human and his AI assistant, pairing over
a Tailscale mesh.
