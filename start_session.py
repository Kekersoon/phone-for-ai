"""Raise the desktop app's voice session in the phone chat (start_session.py).

Fired by phone_bridge.py on the first RING of an incoming call: the voice
session idle-dies after ~5-6 min of silence and cannot be kept alive with
noise (measured in testing), so it is started on demand during the ring
window, before the bridge answers.

Steps: find the desktop app window (process name in APP_PROCESS below),
restore it to the known geometry, bring it to front, click the phone
chat's entry in its sidebar, then click the "Call" button. If a session
is already live the Call button is absent and the second click lands on
the call card's empty header area - harmless (verified in testing).

Coordinates are absolute for the recorded window geometry
(368,117)-(1552,912) at 1920x1080; the window is re-normalized to that
rect first, so the clicks stay valid if the window was moved.

ADAPT TO YOUR SETUP: APP_PROCESS, WIN_RECT, CLICK_CHAT and CLICK_CALL are
layout-specific. Record your own app window geometry and button
positions and adjust the constants below.
"""

import ctypes
import os
import time
from ctypes import wintypes

BASE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(BASE, "session_start_log.txt")

# --- ADAPT TO YOUR SETUP -------------------------------------------------
APP_PROCESS = "muse.root.exe"      # desktop app process name (lowercase)
WIN_RECT = (368, 117, 1184, 795)   # app window: left, top, width, height
CLICK_CHAT = (574, 371)            # sidebar entry of the phone chat
CLICK_CALL = (1478, 177)           # the app's "Call" button
# -------------------------------------------------------------------------

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32


def log(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%dT%H:%M:%S')}] {msg}\n")
    except OSError:
        pass


def process_name(pid):
    h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
        return ""
    finally:
        kernel32.CloseHandle(h)


def find_muse_window():
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def enum_cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if process_name(pid.value).lower() == APP_PROCESS:
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(enum_cb, 0)
    return found[0] if found else None


def click(x, y):
    user32.SetCursorPos(x, y)
    time.sleep(0.12)
    user32.mouse_event(0x0002, 0, 0, 0, 0)  # LEFTDOWN
    time.sleep(0.06)
    user32.mouse_event(0x0004, 0, 0, 0, 0)  # LEFTUP


def main():
    hwnd = find_muse_window()
    if not hwnd:
        log("Muse app window not found - cannot start session")
        return
    left, top, width, height = WIN_RECT
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    if (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top) != WIN_RECT:
        user32.SetWindowPos(hwnd, 0, left, top, width, height, 0x0004)  # SWP_NOZORDER
        log(f"window re-normalized to {WIN_RECT}")
        time.sleep(0.4)
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.5)
    click(*CLICK_CHAT)
    log("clicked synth-chat sidebar entry")
    time.sleep(0.9)
    click(*CLICK_CALL)
    log("clicked Call button - session start requested")
    confirm_dialog_if_present(left, top, width, height)


# The app SOMETIMES answers the Call click with a modal ("Start audio
# call? The app will use your microphone" -> [Start call] [Cancel]); on
# other runs the session starts directly. UI Automation is blind inside
# this app (only window chrome is exposed - verified in testing), so the
# dialog is detected by pixels: its Cancel button is a filled black
# rounded rect and the card is white. Positions are fractions of the
# window rect - ADAPT TO YOUR SETUP if your layout differs.
DLG_START = (0.296, 0.546)    # "Start call" button centre
DLG_CANCEL = (0.389, 0.546)   # "Cancel" button centre (filled black)
DLG_CARD = (0.400, 0.440)     # dialog card body (white)


def _patch_mean(img, cx, cy, r=4):
    px = img.load()
    vals = []
    for yy in range(cy - r, cy + r + 1):
        for xx in range(cx - r, cx + r + 1):
            vals.append(sum(px[xx, yy][:3]) / 3.0)
    return sum(vals) / len(vals)


def confirm_dialog_if_present(left, top, width, height):
    try:
        from PIL import ImageGrab
    except ImportError:
        log("PIL missing - dialog check skipped")
        return
    time.sleep(1.8)
    try:
        img = ImageGrab.grab(bbox=(left, top, left + width, top + height))
    except Exception as e:  # noqa: BLE001
        log(f"dialog check grab failed: {e}")
        return
    cx = int(DLG_CANCEL[0] * width)
    cy = int(DLG_CANCEL[1] * height)
    kx = int(DLG_CARD[0] * width)
    ky = int(DLG_CARD[1] * height)
    dark = _patch_mean(img, cx, cy)
    bright = _patch_mean(img, kx, ky)
    if dark < 45 and bright > 235:
        sx = left + int(DLG_START[0] * width)
        sy = top + int(DLG_START[1] * height)
        click(sx, sy)
        log(f"confirm dialog detected (cancel patch {dark:.0f}, card patch "
            f"{bright:.0f}) - clicked Start call at {sx},{sy}")
    else:
        log(f"no confirm dialog (cancel patch {dark:.0f}, card patch "
            f"{bright:.0f}) - session direct start")


if __name__ == "__main__":
    main()
