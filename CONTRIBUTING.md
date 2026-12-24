# Contributing to Phone for AI / SIMVoiceBridge

This project grew out of one person's need: an AI assistant that answers
real phone calls on a real SIM card, on hardware you can hold in one
hand. It works — daily — but it is held together by hard-won workarounds,
and several problems below are genuinely unsolved. Smart heads welcome.

## Ground rules

- **Privacy first.** The bridge sits on a live phone line. Never commit
  real phone numbers, call recordings, SMS content, or scenario files
  with personal data. The example files show the expected shapes.
- **One modem, one machine.** Most contributors will not have a
  SIM7600G-H on their desk. Changes that can be exercised without the
  modem (parsers, state machines, config handling) should ship with a
  small offline test or a recorded-fixture walkthrough.
- **War stories are documentation.** If you fix something in the audio
  path, add the *why* to the README war stories. The next person will
  meet the same gremlin.

## Open problems (help wanted)

1. **Voice-session idle death.** The desktop app's voice session ends
   after ~5–6 minutes of silence, and injected noise does not reset the
   timer — it appears to count *speech-like* activity. Ideas: detect the
   death and restart the session mid-call behind a recorded "one moment"
   prompt played straight into the modem PCM; or find a legitimate
   keep-alive signal.
2. **Forwarded-call caller ID.** When the owner's number forwards a call
   to the bridge, it is unknown which number the modem presents — the
   original caller's or the forwarding number. This decides whether a
   stranger could be greeted as the owner. Needs a detection strategy
   that does not rely on voice recognition (deliberately out of scope).
3. **Concatenated and UCS2 SMS.** Incoming SMS reading works for simple
   GSM 7-bit messages. Multi-part messages, UCS2 (Cyrillic!) and long
   sender IDs need a robust reassembly path.
4. **Half-duplex audio races.** After a modem reset the USB audio port
   can wedge or race the AT port. The current prophylaxis (reset after
   every call) costs ~30 s of downtime. A cleaner port lifecycle would
   remove it.
5. **Other modems and platforms.** Quectel EC25 / SIMCom A76xx support,
   and a Linux port of the bridge (the AT layer is portable; the audio
   plumbing and UI automation are the Windows-bound parts).

## How to contribute

- Open an issue first for anything in the audio path — timing bugs are
  Heisenbugs and a short discussion saves days.
- Pull requests: keep them small, describe the hardware you tested on
  (or say "parser-only, tested offline"), and update the README war
  stories when behaviour changes.
- No question is too basic in Discussions — the intended audience is
  people giving their own AI a phone number for the first time.
