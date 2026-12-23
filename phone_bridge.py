"""
Phone for AI / SIMVoiceBridge — SIM7600G-H USB modem <-> Windows audio (VB-CABLE / Stereo Mix).

Roles:
  * Watches the AT port for incoming calls (RING + CLIP).
  * Any number is answered after a ring window (default 15 s: time to see
    who is calling, start the voice session in the desktop app and let the
    carrier media path warm up). How a call is handled depends on the
    number — see the caller scenarios file (CALLER_SCENARIOS.example.md):
    the configured trusted number is the owner himself; anything else is
    an external caller (greeting, take a message, disclose nothing).
  * If a call's audio path proves unhealthy (CPCMREG never confirmed or
    repeated uplink write timeouts), the modem is reset (AT+CFUN=1,1)
    after the call so the next one starts from a clean state. The modem
    is also reset prophylactically after EVERY call: its audio interface
    wedges progressively over successive calls (see README, "War stories").
  * During a call, PCM audio (16 kHz / 16-bit mono) is bridged:
      caller -> modem -> PCM port -> [this bridge] -> CABLE Input (voice session mic)
      session voice -> speakers -> Stereo Mix capture -> [bridge] -> PCM port -> caller
  * Control channel: cmd.json in this folder ({"action":"dial","number":"+1..."},
    {"action":"hangup"}, {"action":"sms","number":"+1...","text":"..."}).
  * Everything is appended to phone_log.txt; current state in status.json.

Configuration: copy config.example.json to config.json next to this file
and edit (trusted_number, at_port, pcm_port, answer_delay_s). Without a
config.json the defaults below apply.

Run:  pythonw phone_bridge.py   (from this folder)
"""

import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import wave
from datetime import datetime

import numpy as np
import serial
import sounddevice as sd

BASE = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(BASE, "phone_log.txt")
STATUS_PATH = os.path.join(BASE, "status.json")
CMD_PATH = os.path.join(BASE, "cmd.json")
SMS_INBOX_PATH = os.path.join(BASE, "sms_inbox.jsonl")

CONFIG_PATH = os.path.join(BASE, "config.json")


def _load_config():
    try:
        with open(CONFIG_PATH, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}


CONFIG = _load_config()

AT_PORT = CONFIG.get("at_port", "COM5")
PCM_PORT = CONFIG.get("pcm_port", "COM4")
PCM_BAUD = 460800
TRUSTED = CONFIG.get("trusted_number", "+10000000000")
ANSWER_DELAY_S = float(CONFIG.get("answer_delay_s", 15.0))  # ring this long before answering

PCM_RATE = 16000          # modem PCM rate (CPCMFRM=1)
HOST_RATE = 48000         # VB-CABLE / WASAPI rate
FRAME_MS = 20
PCM_FRAME = PCM_RATE * FRAME_MS // 1000      # 320 samples = 640 bytes
HOST_FRAME = HOST_RATE * FRAME_MS // 1000    # 960 samples

state_lock = threading.Lock()
state = {
    "state": "boot",
    "caller": None,
    "call_started": None,
    "last_event": None,
}


def log(msg):
    line = f"[{datetime.now().isoformat(timespec='seconds')}] {msg}"
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    print(line, flush=True)


def set_state(**kw):
    with state_lock:
        state.update(kw)
        state["last_event"] = datetime.now().isoformat(timespec="seconds")
        try:
            with open(STATUS_PATH, "w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False, indent=1)
        except OSError:
            pass


# ---------------------------------------------------------------- audio utils

def find_device(substring, kind):
    """kind: 'out' or 'in'. Returns WASAPI device index whose name contains substring."""
    for i, d in enumerate(sd.query_devices()):
        if substring.lower() not in d["name"].lower():
            continue
        api = sd.query_hostapis(d["hostapi"])["name"]
        if "WASAPI" not in api:
            continue
        if kind == "out" and d["max_output_channels"] > 0:
            return i
        if kind == "in" and d["max_input_channels"] > 0:
            return i
    return None


def stereo_mix_device():
    """The Realtek 'Stereo Mix' recording endpoint captures everything played
    to the physical speakers — that is the session-voice return path."""
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] == 0:
            continue
        api = sd.query_hostapis(d["hostapi"])["name"]
        if "WASAPI" not in api:
            continue
        low = d["name"].lower()
        if "стерео" in low or "stereo" in low:
            return i
    return None


def upsample_16k_to_48k(mono_f32):
    if len(mono_f32) == 0:
        return np.zeros(0, dtype=np.float32)
    x_old = np.arange(len(mono_f32))
    x_new = np.linspace(0, len(mono_f32) - 1, len(mono_f32) * 3)
    return np.interp(x_new, x_old, mono_f32).astype(np.float32)


def downsample_48k_to_16k(mono_f32):
    n = (len(mono_f32) // 3) * 3
    if n == 0:
        return np.zeros(0, dtype=np.float32)
    return mono_f32[:n].reshape(-1, 3).mean(axis=1).astype(np.float32)


GATE_RMS = 0.01        # threshold on filtered audio (real silence floor
                       # measured <=0.002; do NOT raise - quiet speech must open)
GATE_HANGOVER = 100    # ~2 s tail after speech (1 s still clicked at
                       # sentence boundaries in live tests)


class HighPass16k:
    """Two cascaded one-pole high-pass stages (~200 Hz at 16 kHz).

    Diagnosis: the Stereo Mix return path carries strong low-frequency
    rumble (energy at 8-34 Hz, RMS ~0.03, peak ~0.08) even when the
    session is silent. A naive gate (raw RMS, threshold 0.01) reads that
    rumble as speech, flaps open/closed mid-phrase and chops the session
    voice into pops. Filtering before the gate drops the rumble by
    >30 dB while the telephone band (300+ Hz) passes untouched.
    """

    def __init__(self, fc=200.0, rate=16000):
        dt = 1.0 / rate
        rc = 1.0 / (2.0 * np.pi * fc)
        self.alpha = rc / (rc + dt)
        self.x1 = 0.0
        self.y1 = 0.0
        self.x2 = 0.0
        self.y2 = 0.0

    def process(self, x):
        y = np.empty_like(x)
        a = self.alpha
        x1, y1, x2, y2 = self.x1, self.y1, self.x2, self.y2
        for i, v in enumerate(x):
            o1 = a * (y1 + v - x1)
            x1, y1 = v, o1
            o2 = a * (y2 + o1 - x2)
            x2, y2 = o1, o2
            y[i] = o2
        self.x1, self.y1, self.x2, self.y2 = x1, y1, x2, y2
        return y


# ---------------------------------------------------------------- call session

class CallSession:
    def __init__(self, at):
        self.at = at
        self.stop_evt = threading.Event()
        self.threads = []
        self.up_timeouts = 0
        self.pcm_bytes_count = 0
        self.up_frames_count = 0
        self.started_at = time.time()

    def at_cmd(self, cmd, wait=0.7):
        self.at.write((cmd + "\r").encode())
        time.sleep(wait)
        try:
            resp = self.at.read_all().decode(errors="ignore")
        except serial.SerialException:
            resp = ""
        return resp

    def run_audio(self):
        try:
            self._run_audio()
        except Exception:  # noqa: BLE001
            import traceback
            log("AUDIO THREAD CRASH:\n" + traceback.format_exc())

    def _run_audio(self):
        cable_out = find_device("CABLE Input", "out")
        mix_dev = stereo_mix_device()
        if cable_out is None or mix_dev is None:
            log(f"AUDIO DEVICES MISSING cable_out={cable_out} stereo_mix={mix_dev}")
            return
        log(f"audio: downlink -> device {cable_out} (CABLE Input); "
            f"uplink <- device {mix_dev} ({sd.query_devices(mix_dev)['name']})")

        pcm = serial.Serial(PCM_PORT, PCM_BAUD, timeout=0.05, write_timeout=1)
        down_q = queue.Queue(maxsize=500)

        wav_path = os.path.join(BASE, "last_call_downlink.wav")
        wav_file = wave.open(wav_path, "wb")
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(PCM_RATE)

        up_wav_path = os.path.join(BASE, "last_call_uplink.wav")
        up_wav_file = wave.open(up_wav_path, "wb")
        up_wav_file.setnchannels(1)
        up_wav_file.setsampwidth(2)
        up_wav_file.setframerate(PCM_RATE)

        out_stream = sd.OutputStream(device=cable_out, samplerate=HOST_RATE,
                                     channels=2, dtype="float32", blocksize=HOST_FRAME)
        in_stream = sd.InputStream(device=mix_dev, samplerate=HOST_RATE,
                                   channels=2, dtype="float32", blocksize=HOST_FRAME)
        out_stream.start()
        in_stream.start()
        log("audio streams started OK")
        pcm_bytes = [0]
        up_frames = [0]

        def pcm_reader():
            buf = b""
            while not self.stop_evt.is_set():
                try:
                    data = pcm.read(4096)
                except serial.SerialException:
                    break
                if data:
                    pcm_bytes[0] += len(data)
                    self.pcm_bytes_count += len(data)
                    buf += data
                    while len(buf) >= PCM_FRAME * 2:
                        frame, buf = buf[:PCM_FRAME * 2], buf[PCM_FRAME * 2:]
                        try:
                            wav_file.writeframes(frame)
                        except Exception:  # noqa: BLE001
                            pass
                        try:
                            down_q.put_nowait(frame)
                        except queue.Full:
                            pass
                else:
                    time.sleep(0.005)

        def downlink_player():
            # small pre-buffer (5 frames = 100 ms), then play in 100 ms blocks
            while not self.stop_evt.is_set():
                try:
                    first = down_q.get(timeout=0.1)
                except queue.Empty:
                    continue
                block = [first]
                while len(block) < 5:
                    try:
                        block.append(down_q.get_nowait())
                    except queue.Empty:
                        break
                pcm16 = b"".join(block)
                mono = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32) / 32768.0
                up = upsample_16k_to_48k(mono)
                stereo = np.column_stack([up, up])
                try:
                    out_stream.write(stereo)
                except Exception as e:  # noqa: BLE001
                    log(f"downlink write error: {e}")
                    break

        def _write_up(frame_bytes):
            try:
                pcm.write(frame_bytes)
                up_frames[0] += 1
                self.up_frames_count += 1
                try:
                    up_wav_file.writeframes(frame_bytes)
                except Exception:  # noqa: BLE001
                    pass
                return True
            except serial.SerialTimeoutException:
                self.up_timeouts += 1
                log("uplink write timeout (modem not draining) - dropping frame")
            except serial.SerialException:
                pass
            return False

        def uplink_sender():
            # Voice-activity gated, single thread (capture + write).
            # Diagnosis from live testing: this USB audio port behaves
            # half-duplex in practice - whichever direction streams at full
            # rate first starves the other. Writing continuously (even
            # silence) starved the downlink to 0 bytes on some calls, and
            # in other calls the downlink stream starved the writes
            # instead. A phone conversation is naturally half-duplex: only
            # write while the session is actually speaking (RMS gate +
            # hangover), keep the port idle while the caller talks.
            carry = np.zeros(0, dtype=np.float32)
            hangover = 0
            prebuf = []
            gate_open = False
            hp = HighPass16k()  # strip Stereo Mix LF rumble pre-gate
            # Downlink priority: this port races at connect - whoever streams
            # first starves the other (in one test the session's greeting
            # opened the gate instantly and the caller's voice got 0 bytes).
            # Wait until the modem->PC stream is proven alive (~2 s of PCM)
            # or 8 s pass, before the first uplink write.
            t_gate = time.time()
            while not self.stop_evt.is_set():
                if self.pcm_bytes_count >= 65536 or time.time() - t_gate > 8:
                    break
                time.sleep(0.05)
            while not self.stop_evt.is_set():
                try:
                    data, _ = in_stream.read(HOST_FRAME)
                except Exception as e:  # noqa: BLE001
                    log(f"uplink read error: {e}")
                    break
                mono = data[:, 0].astype(np.float32)
                down = downsample_48k_to_16k(mono)
                carry = np.concatenate([carry, down])
                while len(carry) >= PCM_FRAME:
                    frame, carry = carry[:PCM_FRAME], carry[PCM_FRAME:]
                    frame = hp.process(frame)
                    rms = float(np.sqrt(np.mean(frame ** 2))) if len(frame) else 0.0
                    if rms > GATE_RMS:
                        hangover = GATE_HANGOVER
                    frame_bytes = (np.clip(frame, -1, 1) * 32767).astype(np.int16).tobytes()
                    if hangover > 0:
                        if not gate_open:
                            gate_open = True
                            log(f"uplink gate OPEN (rms={rms:.3f})")
                        hangover -= 1
                        for b in prebuf:
                            _write_up(b)
                        prebuf = []
                        _write_up(frame_bytes)
                    else:
                        if gate_open:
                            gate_open = False
                            log("uplink gate CLOSED")
                        prebuf.append(frame_bytes)
                        if len(prebuf) > 3:
                            prebuf.pop(0)

        for fn in (pcm_reader, downlink_player, uplink_sender):
            t = threading.Thread(target=fn, daemon=True)
            t.start()
            self.threads.append(t)

        while not self.stop_evt.is_set():
            time.sleep(0.2)

        try:
            out_stream.stop(); out_stream.close()
            in_stream.stop(); in_stream.close()
        except Exception:  # noqa: BLE001
            pass
        log(f"audio stats: pcm bytes received={pcm_bytes[0]}, uplink frames sent={up_frames[0]}")
        try:
            wav_file.close()
            log(f"downlink recorded -> {wav_path}")
        except Exception:  # noqa: BLE001
            pass
        try:
            up_wav_file.close()
            log(f"uplink recorded -> {up_wav_path}")
        except Exception:  # noqa: BLE001
            pass
        try:
            pcm.close()
        except Exception:  # noqa: BLE001
            pass

    def start(self):
        t = threading.Thread(target=self.run_audio, daemon=True)
        t.start()
        self.threads.append(t)

    def stop(self):
        self.stop_evt.set()


# ---------------------------------------------------------------- AT watcher

class Phone:
    def __init__(self):
        self.at = None
        self.session = None
        self.ringing_from = None
        self.ring_since = None
        self.last_ring = 0.0
        self.cpcmreg_ok = False
        self.pending_recovery = False
        self.recover_until = 0.0
        self.pending_sms_read = None

    def open_at(self):
        while True:
            try:
                self.at = serial.Serial(AT_PORT, 115200, timeout=0.2)
                self._at_cmd(b"AT\r")
                self._at_cmd(b"AT+CLIP=1\r")
                self.ensure_pcm16k()
                log("AT port open, CLIP on, CPCMFRM=1")
                return
            except serial.SerialException as e:
                log(f"AT open failed: {e}; retry in 5 s")
                time.sleep(5)

    def _at_cmd(self, cmd, wait=1.2):
        """Send a command, collect the reply for up to `wait` s."""
        self.at.reset_input_buffer()
        self.at.write(cmd)
        buf = b""
        t0 = time.time()
        while time.time() - t0 < wait:
            chunk = self.at.read(256)
            if chunk:
                buf += chunk
                if b"OK" in buf or b"ERROR" in buf:
                    break
        return buf.decode(errors="replace")

    def ensure_pcm16k(self):
        """Set CPCMFRM=1 (16 kHz PCM) and READ IT BACK until confirmed.

        After a CFUN reset the modem accepts AT commands before its
        audio stack is ready and can silently drop CPCMFRM — a call then
        ran in 8 kHz mode: the caller's voice arrived at half rate
        (speech recognition hallucinated) and the session voice played
        back slowed, "from a barrel". A fire-and-forget set is not
        enough; verify by query.
        """
        resp = ""
        for _attempt in range(6):
            self._at_cmd(b"AT+CPCMFRM=1\r")
            resp = self._at_cmd(b"AT+CPCMFRM?\r")
            if "+CPCMFRM: 1" in resp:
                return True
            time.sleep(1.0)
        log(f"WARNING: CPCMFRM readback unconfirmed; last reply: {resp!r}")
        return False

    def end_call(self, why):
        if self.session:
            try:
                self.at.write(b"AT+CPCMREG=0\r")
                time.sleep(0.4)
            except serial.SerialException:
                pass
            dur = time.time() - self.session.started_at
            unhealthy = ((not self.cpcmreg_ok)
                         or self.session.up_timeouts >= 10
                         or (dur >= 20 and self.session.pcm_bytes_count == 0)
                         or (dur >= 8 and self.session.pcm_bytes_count == 0
                             and self.session.up_frames_count == 0))
            if unhealthy:
                log(f"audio path unhealthy this call (cpcmreg_ok={self.cpcmreg_ok}, "
                    f"uplink_timeouts={self.session.up_timeouts}, "
                    f"pcm_bytes={self.session.pcm_bytes_count}, dur={dur:.0f} s) "
                    f"- modem reset scheduled")
                self.pending_recovery = True
            elif self.session is not None:
                # Prophylaxis: the modem audio interface wedges
                # progressively over successive calls (in testing a
                # downlink died ~5 s into an otherwise healthy call).
                # Every call placed right after a CFUN reset was clean -
                # so reset after EVERY call; ~30 s of unavailability is
                # the cheap price.
                log("prophylactic modem reset after call")
                self.pending_recovery = True
            self.session.stop()
            self.session = None
        try:
            self.at.write(b"ATH\r")
        except serial.SerialException:
            pass
        log(f"call ended: {why}")
        set_state(state="idle", caller=None, call_started=None)
        self.ringing_from = None
        self.ring_since = None
        self.cpcmreg_ok = False

    def cpcmreg_on(self, where):
        """Send AT+CPCMREG=1 and wait properly for the modem's OK (up to ~3 s,
        2 attempts). The modem echoes instantly but answers late; a short
        fixed sleep reads only the echo and the activation never lands."""
        for attempt in range(2):
            try:
                self.at.write(b"AT+CPCMREG=1\r")
            except serial.SerialException as e:
                log(f"CPCMREG=1 write failed ({where}): {e}")
                return False
            resp = ""
            t_end = time.time() + 1.5
            while time.time() < t_end:
                try:
                    chunk = self.at.read(256)
                except serial.SerialException:
                    break
                if chunk:
                    resp += chunk.decode(errors="ignore")
                    if "OK" in resp or "ERROR" in resp:
                        break
                else:
                    time.sleep(0.03)
            log(f"CPCMREG=1 ({where}, attempt {attempt + 1}): {resp.strip()!r}")
            if "OK" in resp:
                return True
            if "VOICE CALL: END" in resp or "NO CARRIER" in resp:
                return False
        return False

    def begin_call_audio(self):
        self.ensure_pcm16k()
        self.cpcmreg_ok = self.cpcmreg_on("at BEGIN")
        if not self.cpcmreg_ok:
            log("CPCMREG not confirmed - audio may not flow")
        self.session = CallSession(self.at)
        self.session.start()
        log("audio bridge started")

    def handle_line(self, line):
        line = line.strip()
        if not line:
            return
        if line == "RING":
            now = time.time()
            if self.ring_since is None:
                self.ring_since = now
                self.start_session_async()
            self.last_ring = now
            log(f"RING (from {self.ringing_from})")
            set_state(state="ringing", caller=self.ringing_from)
            return
        m = re.search(r'\+CLIP:\s*"([^"]+)"', line)
        if m:
            self.ringing_from = m.group(1)
            log(f"CLIP: {self.ringing_from}")
            set_state(state="ringing", caller=self.ringing_from)
            # No instant answer: maybe_answer() picks up after ANSWER_DELAY_S.
            return
        if "VOICE CALL: BEGIN" in line:
            log("VOICE CALL: BEGIN")
            set_state(state="in_call", call_started=datetime.now().isoformat(timespec="seconds"))
            if not self.session:
                self.begin_call_audio()
            return
        if "VOICE CALL: END" in line or line == "NO CARRIER":
            if self.session or state.get("state") == "in_call":
                self.end_call(line)
            elif self.ringing_from:
                log(f"ringing stopped ({line}) from {self.ringing_from}")
                set_state(state="idle", caller=None)
                self.ringing_from = None
                self.ring_since = None
            return
        if "+CMTI" in line:
            log(f"incoming SMS stored: {line}")
            m = re.search(r'\+CMTI:\s*"\w+",\s*(\d+)', line)
            if m:
                # The AT reader thread itself fetches the text (it is the
                # only port reader - no race), see _service_sms_read().
                self.pending_sms_read = int(m.group(1))
            return
        if line.startswith("+CMT") or line.startswith("+CEREG") or line.startswith("SMS DONE"):
            log(f"URC: {line}")

    def dial(self, number):
        if self.session:
            log("dial requested but call in progress")
            return
        log(f"dialing {number}")
        set_state(state="dialing", caller=number)
        self.ringing_from = number
        try:
            self.at.write(f"ATD{number};\r".encode())
        except serial.SerialException as e:
            log(f"dial failed: {e}")
            set_state(state="idle", caller=None)

    def send_sms(self, number, text):
        try:
            self.at.write(b"AT+CMGF=1\r")
            time.sleep(0.6)
            self.at.read_all()
            self.at.write(f'AT+CMGS="{number}"\r'.encode())
            time.sleep(0.8)
            self.at.read_all()
            self.at.write(text.encode("utf-8", errors="ignore"))
            time.sleep(0.3)
            self.at.write(bytes([26]))
            time.sleep(3)
            resp = self.at.read_all().decode(errors="ignore")
            log(f"SMS to {number}: {'OK' if 'OK' in resp else resp.strip()}")
        except serial.SerialException as e:
            log(f"SMS failed: {e}")

    def cmd_loop(self):
        while True:
            time.sleep(1.0)
            try:
                if not os.path.exists(CMD_PATH):
                    continue
                with open(CMD_PATH, encoding="utf-8-sig") as f:
                    cmd = json.load(f)
                os.remove(CMD_PATH)
            except (OSError, json.JSONDecodeError):
                continue
            action = cmd.get("action")
            log(f"CMD: {cmd}")
            if action == "dial":
                self.dial(cmd.get("number", ""))
            elif action == "hangup":
                self.end_call("hangup by command")
            elif action == "sms":
                self.send_sms(cmd.get("number", ""), cmd.get("text", ""))
            elif action == "speak":
                text = cmd.get("text", "")
                ps1 = os.path.join(BASE, "speak.ps1")
                try:
                    subprocess.Popen(
                        ["powershell", "-ExecutionPolicy", "Bypass", "-File", ps1, text],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    )
                    log(f"speak queued: {text[:60]}")
                except OSError as e:
                    log(f"speak failed: {e}")

    def start_session_async(self):
        """Raise the app voice session during the ring window.

        The session idle-dies after ~5-6 min of silence and noise does not
        hold it (measured in testing), so it is started on demand: the
        helper clicks the Call button in the desktop app. Fired once per
        ring episode, on the first RING.
        """
        helper = os.path.join(BASE, "start_session.py")
        try:
            subprocess.Popen(
                [sys.executable, helper],
                cwd=BASE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            log("session start requested (start_session.py)")
        except OSError as e:
            log(f"session start failed: {e}")

    def maybe_answer(self):
        """Pick up any call once it has rung ANSWER_DELAY_S (auto-answer
        ANY number after the delay; the window lets the caller ID settle,
        gives the voice session time to be up, and lets the carrier media
        path warm up before CPCMREG. How the call is handled depends on
        the number - see the caller scenarios file: trusted number = the
        owner himself, anything else = external caller scenario)."""
        if self.session or self.ring_since is None:
            return
        now = time.time()
        if now - self.last_ring > 12:
            log("ringing stopped silently - clearing ring state")
            self.ringing_from = None
            self.ring_since = None
            set_state(state="idle", caller=None)
            return
        if now < self.recover_until:
            return
        if now - self.ring_since >= ANSWER_DELAY_S:
            kind = "trusted" if self.ringing_from == TRUSTED else "external"
            log(f"{kind} caller rang {now - self.ring_since:.0f} s -> answering")
            self.ring_since = None
            try:
                self.at.write(b"ATA\r")
            except serial.SerialException:
                pass

    def maybe_recover(self):
        """After an unhealthy call, reset the modem so the next call starts
        clean (proven in testing: a wedged audio path survives calls but
        AT+CFUN=1,1 revives it - the baseline tone test passes again)."""
        if not self.pending_recovery or self.session:
            return
        if time.time() < self.recover_until:
            return
        self.pending_recovery = False
        self.recover_until = time.time() + 35
        log("resetting modem (AT+CFUN=1,1); answering paused ~35 s")
        try:
            self.at.write(b"AT+CFUN=1,1\r")
        except serial.SerialException as e:
            log(f"CFUN write failed: {e}")

    def run(self):
        self.open_at()
        set_state(state="idle")
        threading.Thread(target=self.cmd_loop, daemon=True).start()
        buf = b""
        while True:
            try:
                data = self.at.read(256)
            except serial.SerialException as e:
                log(f"AT read failed: {e}; reopening")
                try:
                    self.at.close()
                except Exception:  # noqa: BLE001
                    pass
                self.open_at()
                continue
            if data:
                buf += data
                while b"\n" in buf:
                    raw, buf = buf.split(b"\n", 1)
                    self.handle_line(raw.decode(errors="ignore"))
            self.maybe_answer()
            self.maybe_recover()
            self._service_sms_read()

    def _service_sms_read(self):
        """Fetch a freshly stored SMS (set by the +CMTI branch).

        Before this existed, arrivals were only logged - the text sat
        unread in SIM storage until a test SMS from the owner proved
        the gap. Runs in the AT reader thread, the only port reader,
        so the CMGR exchange cannot race another reader. Skipped
        during a call.
        """
        if self.pending_sms_read is None or self.session:
            return
        idx, self.pending_sms_read = self.pending_sms_read, None
        try:
            self.at.write(b"AT+CMGF=1\r")
            time.sleep(0.3)
            self.at.read_all()
            self.at.write(f"AT+CMGR={idx}\r".encode())
            buf = b""
            t0 = time.time()
            while time.time() - t0 < 2.5:
                chunk = self.at.read(1024)
                if chunk:
                    buf += chunk
                    if b"\r\nOK\r\n" in buf or b"ERROR" in buf:
                        break
            text = buf.decode(errors="ignore")
            m = re.search(r'\+CMGR:\s*"[^"]*","([^"]*)","[^"]*","([^"]*)"\s*\r?\n(.*?)\r?\nOK', text, re.S)
            if not m:
                log(f"SMS read idx {idx}: unparsed reply {text[:120]!r}")
                return
            sender, sms_time, body = m.group(1), m.group(2), m.group(3).strip()
            entry = {
                "received_local": datetime.now().isoformat(timespec="seconds"),
                "index": idx, "sender": sender, "sms_time": sms_time,
                "text": body,
            }
            with open(SMS_INBOX_PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            log(f"SMS from {sender}: {body[:80]}")
        except serial.SerialException as e:
            log(f"SMS read idx {idx} failed: {e}")


if __name__ == "__main__":
    log("=== Phone for AI / SIMVoiceBridge starting ===")
    Phone().run()
