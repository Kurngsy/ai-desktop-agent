import argparse
import base64
import ctypes
from ctypes import wintypes
import io
import json
import os
import sys
import time


HERE = os.path.dirname(os.path.abspath(__file__))
LIBS = os.path.normpath(os.path.join(HERE, "..", "libs"))
if LIBS not in sys.path:
    sys.path.insert(0, LIBS)
sys.dont_write_bytecode = True

import numpy as np
from PIL import Image


user32 = ctypes.windll.user32
ULONG_PTR = ctypes.c_size_t


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
user32.GetCursorPos.restype = wintypes.BOOL
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.SetCursorPos.restype = wintypes.BOOL


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class INPUT_UNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", INPUT_UNION)]


INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_UNICODE = 0x0004

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000

BUTTON_FLAGS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}

VK = {
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "shift": 0x10,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "menu": 0x12,
    "pause": 0x13,
    "capslock": 0x14,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "printscreen": 0x2C,
    "insert": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    "win": 0x5B,
    "windows": 0x5B,
    "cmd": 0x5B,
    "lwin": 0x5B,
    "rwin": 0x5C,
    "apps": 0x5D,
    "sleep": 0x5F,
    "num0": 0x60,
    "num1": 0x61,
    "num2": 0x62,
    "num3": 0x63,
    "num4": 0x64,
    "num5": 0x65,
    "num6": 0x66,
    "num7": 0x67,
    "num8": 0x68,
    "num9": 0x69,
    "multiply": 0x6A,
    "add": 0x6B,
    "subtract": 0x6D,
    "decimal": 0x6E,
    "divide": 0x6F,
    "numlock": 0x90,
    "scrolllock": 0x91,
    "lshift": 0xA0,
    "rshift": 0xA1,
    "lctrl": 0xA2,
    "rctrl": 0xA3,
    "lalt": 0xA4,
    "ralt": 0xA5,
}
for _i in range(1, 25):
    VK["f%d" % _i] = 0x6F + _i

EXTENDED_KEYS = {
    0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,
    0x2C, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D, 0x6F, 0x90,
    0xA3, 0xA5,
}


def cursor_position():
    point = POINT()
    if not user32.GetCursorPos(ctypes.byref(point)):
        raise OSError("GetCursorPos failed")
    return point.x, point.y


def mouse_event(flags, data=0, dx=0, dy=0):
    user32.mouse_event(
        ctypes.c_uint(flags),
        ctypes.c_uint(dx & 0xFFFFFFFF),
        ctypes.c_uint(dy & 0xFFFFFFFF),
        ctypes.c_uint(data & 0xFFFFFFFF),
        ctypes.c_void_p(0),
    )


def move_pointer_absolute(x, y):
    """Send a real absolute mouse-move event so drag motion reaches the target."""
    x = int(round(float(x)))
    y = int(round(float(y)))
    left = int(user32.GetSystemMetrics(76))
    top = int(user32.GetSystemMetrics(77))
    width = max(1, int(user32.GetSystemMetrics(78)))
    height = max(1, int(user32.GetSystemMetrics(79)))
    normalized_x = 0 if width == 1 else int(round((x - left) * 65535.0 / float(width - 1)))
    normalized_y = 0 if height == 1 else int(round((y - top) * 65535.0 / float(height - 1)))
    mouse_event(
        MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
        dx=max(0, min(65535, normalized_x)),
        dy=max(0, min(65535, normalized_y)),
    )
    if cursor_position() != (x, y):
        if not user32.SetCursorPos(x, y):
            raise OSError("SetCursorPos failed after absolute pointer move")


def move_cursor(x, y, duration=0.0, steps=None):
    x = int(round(x))
    y = int(round(y))
    if duration <= 0:
        if not user32.SetCursorPos(x, y):
            raise OSError("SetCursorPos failed")
        return
    sx, sy = cursor_position()
    if steps is None:
        steps = max(2, int(round(duration * 60)))
    for index in range(1, steps + 1):
        t = index / float(steps)
        eased = t * t * (3.0 - 2.0 * t)
        px = int(round(sx + (x - sx) * eased))
        py = int(round(sy + (y - sy) * eased))
        if not user32.SetCursorPos(px, py):
            raise OSError("SetCursorPos failed during movement")
        time.sleep(duration / float(steps))


def mouse_button(button, count=1, interval=0.08):
    down, up = BUTTON_FLAGS[button]
    for index in range(count):
        mouse_event(down)
        time.sleep(0.045)
        mouse_event(up)
        if index + 1 < count:
            time.sleep(interval)


def scroll_mouse(steps, horizontal=False):
    flag = MOUSEEVENTF_HWHEEL if horizontal else MOUSEEVENTF_WHEEL
    delta = int(steps * 120)
    # Split large values so one event stays within the signed wheel delta range.
    remaining = delta
    while remaining:
        chunk = max(-1200, min(1200, remaining))
        mouse_event(flag, chunk)
        remaining -= chunk
        time.sleep(0.03)


def resolve_vk(name):
    token = name.strip().lower()
    if not token:
        raise ValueError("Empty key name")
    if token in VK:
        return VK[token]
    if len(token) == 1:
        code = ord(token.upper())
        if 0x30 <= code <= 0x5A:
            return code
    if len(name) == 1:
        result = user32.VkKeyScanW(ord(name))
        if result != -1:
            return result & 0xFF
    raise ValueError("Unknown key: %s" % name)


def key_down(vk):
    scan = user32.MapVirtualKeyW(vk, 0)
    flags = KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_KEYS else 0
    user32.keybd_event(vk, scan, flags, 0)


def key_up(vk):
    scan = user32.MapVirtualKeyW(vk, 0)
    flags = KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_KEYS else 0)
    user32.keybd_event(vk, scan, flags, 0)


def press_combo(combo):
    tokens = [part.strip() for part in combo.split("+")]
    if not tokens or any(not part for part in tokens):
        raise ValueError("Invalid key combination: %s" % combo)
    keys = [resolve_vk(part) for part in tokens]
    pressed = []
    try:
        for vk in keys:
            key_down(vk)
            pressed.append(vk)
            time.sleep(0.025)
        time.sleep(0.04)
    finally:
        for vk in reversed(pressed):
            key_up(vk)
            time.sleep(0.018)


def type_text(text):
    # SendInput uses UTF-16 code units, so astral characters are split correctly.
    for character in text:
        if character == "\n":
            press_combo("enter")
            continue
        if character == "\t":
            press_combo("tab")
            continue
        raw = character.encode("utf-16-le")
        units = [int.from_bytes(raw[i:i + 2], "little") for i in range(0, len(raw), 2)]
        events = (INPUT * (len(units) * 2))()
        for index, unit in enumerate(units):
            events[2 * index].type = INPUT_KEYBOARD
            events[2 * index].ki = KEYBDINPUT(0, unit, KEYEVENTF_UNICODE, 0, 0)
            events[2 * index + 1].type = INPUT_KEYBOARD
            events[2 * index + 1].ki = KEYBDINPUT(
                0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0
            )
        sent = user32.SendInput(len(events), events, ctypes.sizeof(INPUT))
        if sent != len(events):
            raise OSError("SendInput sent %d of %d keyboard events" % (sent, len(events)))
        time.sleep(0.012)


def screen_info(include_cursor=True):
    result = {
        "primary_screen": {
            "width": int(user32.GetSystemMetrics(0)),
            "height": int(user32.GetSystemMetrics(1)),
        },
        "virtual_screen": {
            "x": int(user32.GetSystemMetrics(76)),
            "y": int(user32.GetSystemMetrics(77)),
            "width": int(user32.GetSystemMetrics(78)),
            "height": int(user32.GetSystemMetrics(79)),
        },
    }
    if include_cursor:
        result["cursor"] = dict(zip(("x", "y"), cursor_position()))
    return result


def make_camera(output_index=0):
    import bettercam

    camera = bettercam.create(output_idx=int(output_index), output_color="RGB")
    if camera is None:
        raise RuntimeError("No DXGI desktop output available at index %s" % output_index)
    return camera


def release_camera(camera):
    """Release a BetterCam/DXGI camera without masking shutdown errors."""
    if camera is None:
        return
    release = getattr(camera, "release", None)
    if callable(release):
        release()


def dxgi_info(camera):
    import bettercam

    lines = [line.strip() for line in bettercam.output_info().splitlines() if line.strip()]
    return {
        "output_index": 0,
        "width": int(camera.width),
        "height": int(camera.height),
        "devices_and_outputs": lines,
    }


def grab_dxgi_frame(camera, last_frame=None, timeout=2.5):
    deadline = time.monotonic() + timeout
    zero_frame = None
    while time.monotonic() < deadline:
        frame = camera.grab()
        if frame is not None and frame.ndim == 3 and frame.shape[2] == 3:
            # Checking a coarse sample first preserves exact all-zero detection
            # while avoiding an 11 MB scan on every normal desktop frame. If the
            # sample is zero we still verify the complete frame before retrying.
            if int(frame[::32, ::32].max()) != 0 or int(frame.max()) != 0:
                return frame
            zero_frame = frame
        time.sleep(0.015)
    if last_frame is not None:
        return last_frame
    if zero_frame is not None:
        return zero_frame
    raise RuntimeError("DXGI returned no desktop frame before timeout")


def encode_frame(frame, region=None, max_width=960, quality=58, fmt="JPEG"):
    fmt = str(fmt).upper()
    if fmt not in ("JPEG", "PNG"):
        raise ValueError("format must be JPEG or PNG")
    quality = int(quality)
    if quality < 1 or quality > 100:
        raise ValueError("quality must be between 1 and 100")
    max_width = int(max_width)
    if max_width < 0 or max_width > 8192:
        raise ValueError("max_width must be between 0 and 8192")
    if region is not None:
        x, y, width, height = region
        if x < 0 or y < 0 or width <= 0 or height <= 0:
            raise ValueError("region must be x,y,width,height with non-negative origin and positive size")
        frame = frame[y:y + height, x:x + width]
        if frame.size == 0:
            raise ValueError("region lies outside the captured desktop frame")
    image = Image.fromarray(frame, mode="RGB")
    source_width, source_height = image.size
    if max_width and max_width > 0 and image.width > max_width:
        height = max(1, int(round(image.height * max_width / float(image.width))))
        resampling = getattr(Image, "Resampling", Image).BILINEAR
        image = image.resize((max_width, height), resampling)
    buffer = io.BytesIO()
    if fmt == "PNG":
        image.save(buffer, format="PNG", optimize=False, compress_level=3)
        mime = "image/png"
    else:
        # Huffman optimization delays every vision round-trip for a negligible
        # size gain on UI screenshots. Keep quality control and skip it.
        image.save(buffer, format="JPEG", quality=quality, optimize=False)
        mime = "image/jpeg"
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    result = {
        "image": "data:%s;base64,%s" % (mime, encoded),
        "source_width": source_width,
        "source_height": source_height,
        "image_width": image.width,
        "image_height": image.height,
        "file_written": False,
    }
    return result


def operation_position():
    x, y = cursor_position()
    return {"ok": True, "x": x, "y": y}


def operation_move(x, y, duration=0.0):
    move_cursor(x, y, duration=duration)
    x, y = cursor_position()
    return {"ok": True, "x": x, "y": y, "moved": True}


def operation_click(x=None, y=None, button="left", count=1, duration=0.0, interval=0.08):
    if x is not None and y is not None:
        move_cursor(x, y, duration=duration)
    mouse_button(button, count=int(count), interval=float(interval))
    x, y = cursor_position()
    return {"ok": True, "x": x, "y": y, "clicked": button, "count": int(count)}


def operation_drag(x1, y1, x2, y2, duration=0.6, button="left"):
    down, up = BUTTON_FLAGS[button]
    move_cursor(x1, y1, duration=0)
    mouse_event(down)
    time.sleep(0.08)
    try:
        move_cursor(x2, y2, duration=duration)
        time.sleep(0.04)
    finally:
        mouse_event(up)
    x, y = cursor_position()
    return {"ok": True, "x": x, "y": y, "dragged": True, "button": button}


def operation_scroll(steps, x=None, y=None, duration=0.0, horizontal=False):
    if x is not None and y is not None:
        move_cursor(x, y, duration=duration)
    scroll_mouse(steps, horizontal=horizontal)
    x, y = cursor_position()
    return {"ok": True, "x": x, "y": y, "scroll_steps": int(steps), "horizontal": bool(horizontal)}


def emit(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def command_observe(args):
    camera = make_camera(args.output_index)
    started = time.perf_counter()
    frame = grab_dxgi_frame(camera, timeout=args.timeout)
    grabbed = time.perf_counter()
    region = None
    if args.region:
        region = tuple(int(value) for value in args.region.split(","))
    encoded = encode_frame(
        frame, region=region, max_width=args.max_width,
        quality=args.quality, fmt=args.format,
    )
    if args.debug:
        sys.stderr.write(
            "dxgi source=%dx%d image=%dx%d file_written=false capture_ms=%.1f total_ms=%.1f\n"
            % (
                frame.shape[1], frame.shape[0],
                encoded["image_width"], encoded["image_height"],
                (grabbed - started) * 1000.0,
                (time.perf_counter() - started) * 1000.0,
            )
        )
    sys.stdout.write(encoded["image"])
    sys.stdout.flush()


def command_info(args):
    info = {"ok": True}
    info.update(screen_info())
    camera = make_camera(args.output_index)
    info["dxgi"] = dxgi_info(camera)
    emit(info)


def command_position(args):
    emit(operation_position())


def command_move(args):
    emit(operation_move(args.x, args.y, duration=args.duration))


def command_click(args):
    emit(operation_click(
        x=args.x, y=args.y, button=args.button,
        count=args.count, duration=args.duration, interval=args.interval,
    ))


def command_drag(args):
    emit(operation_drag(
        args.x1, args.y1, args.x2, args.y2,
        duration=args.duration, button=args.button,
    ))


def command_scroll(args):
    emit(operation_scroll(
        args.steps, x=args.x, y=args.y,
        duration=args.duration, horizontal=args.horizontal,
    ))


def command_key(args):
    press_combo(args.combo)
    emit({"ok": True, "key_combo": args.combo})


def command_type(args):
    type_text(args.text)
    emit({"ok": True, "typed_chars": len(args.text)})


def command_benchmark(args):
    camera = make_camera(args.output_index)
    frame = grab_dxgi_frame(camera, timeout=args.timeout)
    count = 0
    moved = 0
    sx, sy = cursor_position()
    start = time.perf_counter()
    deadline = start + args.duration
    try:
        while time.perf_counter() < deadline:
            moved += 1
            user32.SetCursorPos(sx + (moved % 2), sy)
            candidate = camera.grab()
            if candidate is not None:
                frame = candidate
                count += 1
            time.sleep(0.002)
    finally:
        user32.SetCursorPos(sx, sy)
    elapsed = time.perf_counter() - start
    emit({
        "ok": True,
        "frames": count,
        "seconds": round(elapsed, 3),
        "fps": round(count / elapsed, 1) if elapsed else 0,
        "source_shape": list(frame.shape),
        "file_written": False,
    })


def build_parser():
    parser = argparse.ArgumentParser(
        description="In-memory DXGI desktop observation and real Win32 mouse/keyboard control"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    observe = sub.add_parser("observe", help="capture a composited frame through DXGI and print a data URL")
    observe.add_argument("--region", help="x,y,width,height in physical screen pixels")
    observe.add_argument("--max-width", type=int, default=960)
    observe.add_argument("--quality", type=int, default=58)
    observe.add_argument("--format", choices=["JPEG", "PNG"], default="JPEG")
    observe.add_argument("--timeout", type=float, default=2.5)
    observe.add_argument("--output-index", type=int, default=0)
    observe.add_argument("--debug", action="store_true")
    observe.set_defaults(func=command_observe)

    info = sub.add_parser("info", help="show screen geometry, cursor, and DXGI output information")
    info.add_argument("--output-index", type=int, default=0)
    info.set_defaults(func=command_info)

    position = sub.add_parser("position", help="read current cursor position")
    position.set_defaults(func=command_position)

    move = sub.add_parser("move", help="move the cursor, optionally along a smooth 60Hz path")
    move.add_argument("--x", type=int, required=True)
    move.add_argument("--y", type=int, required=True)
    move.add_argument("--duration", type=float, default=0.0)
    move.set_defaults(func=command_move)

    click = sub.add_parser("click", help="move and click with a real mouse button event")
    click.add_argument("--x", type=int)
    click.add_argument("--y", type=int)
    click.add_argument("--button", choices=["left", "right", "middle"], default="left")
    click.add_argument("--count", type=int, default=1)
    click.add_argument("--interval", type=float, default=0.08)
    click.add_argument("--duration", type=float, default=0.0)
    click.set_defaults(func=command_click)

    drag = sub.add_parser("drag", help="press a mouse button, move smoothly, and release")
    drag.add_argument("--x1", type=int, required=True)
    drag.add_argument("--y1", type=int, required=True)
    drag.add_argument("--x2", type=int, required=True)
    drag.add_argument("--y2", type=int, required=True)
    drag.add_argument("--duration", type=float, default=0.6)
    drag.add_argument("--button", choices=["left", "right", "middle"], default="left")
    drag.set_defaults(func=command_drag)

    scroll = sub.add_parser("scroll", help="scroll the mouse wheel")
    scroll.add_argument("--steps", type=int, required=True)
    scroll.add_argument("--x", type=int)
    scroll.add_argument("--y", type=int)
    scroll.add_argument("--duration", type=float, default=0.0)
    scroll.add_argument("--horizontal", action="store_true")
    scroll.set_defaults(func=command_scroll)

    key = sub.add_parser("key", help="press a key or combo such as win, enter, or ctrl+l")
    key.add_argument("--combo", required=True)
    key.set_defaults(func=command_key)

    text = sub.add_parser("type", help="type literal Unicode text")
    text.add_argument("--text", required=True)
    text.set_defaults(func=command_type)

    serve = sub.add_parser("serve", help="persistent newline-delimited JSON session over stdin/stdout")
    serve.set_defaults(func=None)

    bench = sub.add_parser("benchmark", help="measure in-memory DXGI frame acquisition")
    bench.add_argument("--duration", type=float, default=1.0)
    bench.add_argument("--timeout", type=float, default=2.5)
    bench.add_argument("--output-index", type=int, default=0)
    bench.set_defaults(func=command_benchmark)
    return parser


def main():
    args = build_parser().parse_args()
    try:
        args.func(args)
    except Exception as error:
        sys.stderr.write("%s: %s\n" % (type(error).__name__, error))
        raise SystemExit(1)


BASE = sys.modules[__name__]
import re
import threading
user32 = BASE.user32
kernel32 = ctypes.windll.kernel32

ULONG_PTR = ctypes.c_size_t
LRESULT = ctypes.c_ssize_t
HWND = wintypes.HWND

GW_OWNER = 4
GWL_STYLE = -16
GWL_EXSTYLE = -20
WS_DLGFRAME = 0x00400000
WS_EX_DLGMODALFRAME = 0x00000001
WM_GETTEXTLENGTH = 0x000E
WM_GETTEXT = 0x000D
SMTO_ABORTIFHUNG = 0x0002
ENABLE_ECHO_INPUT = 0x0004

POPUP_CLASS_HINTS = (
    "#32770", "taskdialog", "dialog", "messagebox", "alert", "popup",
    "notification", "prompt",
)
POPUP_TITLE_HINTS = (
    "alert", "warning", "error", "confirm", "replace", "overwrite",
    "unsaved", "save as", "delete", "install", "update", "restart",
    "prompt", "dialog",
    "提示", "警告", "错误", "确认", "是否", "保存", "不保存", "另存为",
    "打开", "删除", "覆盖", "替换", "安装", "更新", "重启", "登录",
)


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


ENUMWINDOWSPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, HWND, wintypes.LPARAM)

user32.IsWindowVisible.argtypes = [HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.IsWindow.argtypes = [HWND]
user32.IsWindow.restype = wintypes.BOOL
user32.IsIconic.argtypes = [HWND]
user32.IsIconic.restype = wintypes.BOOL
user32.GetWindowRect.argtypes = [HWND, ctypes.POINTER(RECT)]
user32.GetWindowRect.restype = wintypes.BOOL
user32.GetWindow.argtypes = [HWND, wintypes.UINT]
user32.GetWindow.restype = HWND
user32.GetForegroundWindow.restype = HWND
user32.GetWindowLongW.argtypes = [HWND, ctypes.c_int]
user32.GetWindowLongW.restype = wintypes.LONG
user32.GetWindowThreadProcessId.argtypes = [HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetWindowTextW.argtypes = [HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetWindowTextLengthW.argtypes = [HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetClassNameW.argtypes = [HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.SendMessageTimeoutW.argtypes = [
    HWND, wintypes.UINT, wintypes.WPARAM, ctypes.c_void_p,
    wintypes.UINT, wintypes.UINT, ctypes.POINTER(ULONG_PTR),
]
user32.SendMessageTimeoutW.restype = LRESULT
user32.EnumWindows.argtypes = [ENUMWINDOWSPROC, wintypes.LPARAM]
user32.EnumWindows.restype = wintypes.BOOL
user32.EnumChildWindows.argtypes = [HWND, ENUMWINDOWSPROC, wintypes.LPARAM]
user32.EnumChildWindows.restype = wintypes.BOOL


def _class_name(hwnd):
    buffer = ctypes.create_unicode_buffer(512)
    length = user32.GetClassNameW(hwnd, buffer, len(buffer))
    return buffer.value[:max(0, length)]


def _send_message_text(hwnd):
    result = ULONG_PTR()
    if not user32.SendMessageTimeoutW(
        hwnd, WM_GETTEXTLENGTH, 0, None,
        SMTO_ABORTIFHUNG, 80, ctypes.byref(result),
    ):
        return ""
    length = int(result.value)
    if length <= 0 or length > 8192:
        return ""
    buffer = ctypes.create_unicode_buffer(length + 2)
    ok = user32.SendMessageTimeoutW(
        hwnd, WM_GETTEXT, length + 1, ctypes.cast(buffer, ctypes.c_void_p),
        SMTO_ABORTIFHUNG, 80, ctypes.byref(result),
    )
    return buffer.value if ok else ""


def window_title(hwnd):
    length = int(user32.GetWindowTextLengthW(hwnd))
    if length > 0:
        buffer = ctypes.create_unicode_buffer(length + 2)
        user32.GetWindowTextW(hwnd, buffer, len(buffer))
        if buffer.value:
            return buffer.value
    return _send_message_text(hwnd)


def window_rect(hwnd):
    rect = RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    return [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)]


def _enum_buttons(hwnd):
    buttons = []

    @ENUMWINDOWSPROC
    def callback(child, _lparam):
        try:
            if not user32.IsWindowVisible(child):
                return True
            if _class_name(child).strip().lower() != "button":
                return True
            title = window_title(child)
            rect = window_rect(child)
            if not rect:
                return True
            buttons.append({
                "text": title,
                "hwnd": int(child),
                "rect": rect,
                "center": [int((rect[0] + rect[2]) / 2), int((rect[1] + rect[3]) / 2)],
            })
        except Exception:
            pass
        return True

    user32.EnumChildWindows(hwnd, callback, 0)
    return buttons


def describe_window(hwnd):
    title = window_title(hwnd)
    class_name = _class_name(hwnd)
    rect = window_rect(hwnd) or [0, 0, 0, 0]
    style = int(user32.GetWindowLongW(hwnd, GWL_STYLE)) & 0xFFFFFFFF
    ex_style = int(user32.GetWindowLongW(hwnd, GWL_EXSTYLE)) & 0xFFFFFFFF
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    owner = int(user32.GetWindow(hwnd, GW_OWNER) or 0)
    cls_lower = class_name.lower()
    title_lower = title.lower()
    screen_w = max(1, int(user32.GetSystemMetrics(0)))
    screen_h = max(1, int(user32.GetSystemMetrics(1)))
    width = max(0, rect[2] - rect[0])
    height = max(0, rect[3] - rect[1])
    class_hit = any(hint in cls_lower for hint in POPUP_CLASS_HINTS)
    title_hit = any(hint in title_lower for hint in POPUP_TITLE_HINTS)
    modal_style = bool(style & WS_DLGFRAME) or bool(ex_style & WS_EX_DLGMODALFRAME)
    compact = width < screen_w * 0.85 and height < screen_h * 0.90
    popup_like = bool(class_hit or owner or (title_hit and (modal_style or compact)))
    info = {
        "hwnd": int(hwnd),
        "hwnd_hex": "0x%X" % int(hwnd),
        "title": title,
        "class_name": class_name,
        "pid": int(pid.value),
        "owner": owner,
        "rect": rect,
        "size": [width, height],
        "foreground": int(user32.GetForegroundWindow() or 0) == int(hwnd),
        "modal_style": modal_style,
        "popup_like": popup_like,
    }
    if popup_like:
        info["buttons"] = _enum_buttons(hwnd)
    return info


def visible_top_windows(include_minimized=False):
    handles = []

    @ENUMWINDOWSPROC
    def callback(hwnd, _lparam):
        try:
            if user32.IsWindowVisible(hwnd) and (
                bool(include_minimized) or not user32.IsIconic(hwnd)
            ):
                rect = window_rect(hwnd)
                if rect and rect[2] > rect[0] and rect[3] > rect[1]:
                    handles.append(int(hwnd))
        except Exception:
            pass
        return True

    user32.EnumWindows(callback, 0)
    return handles


class UIAInspector:
    """Find WinUI/XAML content dialogs that share their app's top-level HWND."""

    WINDOW_CONTROL_TYPE = 50032
    BUTTON_CONTROL_TYPE = 50000
    GENERIC_POPUP_NAMES = {"", "弹出窗口", "popular", "popup", "对话框", "dialog"}
    CONTROL_TYPE_NAMES = {
        50000: "Button", 50001: "Calendar", 50002: "CheckBox", 50003: "ComboBox",
        50004: "Edit", 50005: "Hyperlink", 50006: "Image", 50007: "ListItem",
        50008: "List", 50009: "Menu", 50010: "MenuBar", 50011: "MenuItem",
        50012: "ProgressBar", 50013: "RadioButton", 50014: "ScrollBar", 50015: "Slider",
        50016: "Spinner", 50017: "StatusBar", 50018: "Tab", 50019: "TabItem",
        50020: "Text", 50021: "ToolBar", 50022: "ToolTip", 50023: "Tree",
        50024: "TreeItem", 50025: "Custom", 50026: "Group", 50027: "Thumb",
        50028: "DataGrid", 50029: "DataItem", 50030: "Document", 50031: "SplitButton",
        50032: "Window", 50033: "Pane", 50034: "Header", 50035: "HeaderItem",
        50036: "Table", 50037: "TitleBar", 50038: "Separator", 50039: "SemanticZoom",
        50040: "AppBar",
    }
    INTERACTIVE_CONTROL_TYPES = {
        50000, 50002, 50003, 50004, 50005, 50007, 50009, 50011, 50013,
        50015, 50016, 50019, 50024, 50029, 50031, 50033,
    }

    def __init__(self):
        # comtypes is bundled with desktop-control. Import lazily so users who
        # only need the ordinary Win32 operations pay no COM startup cost.
        import comtypes
        import comtypes.client
        try:
            comtypes.CoInitialize()
        except OSError:
            pass
        self.client = comtypes.client
        self.module = self.client.GetModule("UIAutomationCore.dll")
        self.uia = self.client.CreateObject(self.module.CUIAutomation)
        self.true_condition = self.uia.CreateTrueCondition()

    @staticmethod
    def _safe_current(element, name, default=None):
        try:
            value = getattr(element, name)
            return default if value is None else value
        except Exception:
            return default

    @classmethod
    def _element_record(cls, element, source_index, target_rect):
        rect = element.CurrentBoundingRectangle
        x1, y1, x2, y2 = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
        if x2 <= x1 or y2 <= y1:
            return None
        if target_rect is not None:
            tx1, ty1, tx2, ty2 = target_rect
            if x2 <= tx1 or x1 >= tx2 or y2 <= ty1 or y1 >= ty2:
                return None
        control_type = int(cls._safe_current(element, "CurrentControlType", 0) or 0)
        name = str(cls._safe_current(element, "CurrentName", "") or "")
        automation_id = str(cls._safe_current(element, "CurrentAutomationId", "") or "")
        class_name = str(cls._safe_current(element, "CurrentClassName", "") or "")
        if len(class_name) > 160:
            class_name = class_name[:157] + "..."
        enabled = bool(cls._safe_current(element, "CurrentIsEnabled", True))
        focusable = bool(cls._safe_current(element, "CurrentIsKeyboardFocusable", False))
        focused = bool(cls._safe_current(element, "CurrentHasKeyboardFocus", False))
        offscreen = bool(cls._safe_current(element, "CurrentIsOffscreen", False))
        is_password = bool(cls._safe_current(element, "CurrentIsPassword", False))
        accelerator = str(cls._safe_current(element, "CurrentAcceleratorKey", "") or "")
        access_key = str(cls._safe_current(element, "CurrentAccessKey", "") or "")
        role = cls.CONTROL_TYPE_NAMES.get(control_type, "ControlType_%d" % control_type)
        record = {
            "element_id": "e%d" % source_index,
            "source_index": source_index,
            "name": name,
            "role": role,
            "control_type": control_type,
            "automation_id": automation_id,
            "class_name": class_name,
            "rect": [x1, y1, x2, y2],
            "center": [int((x1 + x2) / 2), int((y1 + y2) / 2)],
            "coordinate_space": "screen_px",
            "interactive": control_type in cls.INTERACTIVE_CONTROL_TYPES,
            "enabled": enabled,
            "focusable": focusable,
            "focused": focused,
            "offscreen": offscreen,
            "accelerator_key": accelerator,
            "access_key": access_key,
        }
        # UIA ValueValuePropertyId=30045. Expose editable text (not password
        # fields) so callers can inspect composer drafts and editable values.
        if not is_password and control_type in (50004, 50030):
            getter = getattr(element, "GetCurrentPropertyValue", None)
            if callable(getter):
                try:
                    raw_value = getter(30045)
                except Exception:
                    raw_value = None
                if isinstance(raw_value, str):
                    value = raw_value.replace("\r\n", "\n").replace("\r", "\n")
                    if len(value) > 2000:
                        value = value[:1997] + "..."
                        record["value_truncated"] = True
                    record["value"] = value
        return record

    def elements_for_hwnd(self, hwnd, max_elements=200, interactive_only=False,
                          include_offscreen=False, query=None):
        """Return a bounded, best-effort UIA projection for one top-level window.

        Element ids are only valid for this single response. The projection is
        deliberately flat: LLM callers need actionable name/role/rect tuples,
        not a large object graph. Callers should re-read after the UI changes.
        """
        root_hwnd = self._root_hwnd(hwnd)
        target_rect = window_rect(root_hwnd)
        root = self.uia.ElementFromHandle(root_hwnd)
        elements = root.FindAll(4, self.true_condition)  # Descendants
        total = int(elements.Length)
        limit = max(1, min(1000, int(max_elements)))
        needle = str(query or "").strip().casefold()
        returned = []
        matched = 0
        truncated = False
        for index in range(total):
            try:
                item = self._element_record(elements.GetElement(index), index, target_rect)
            except Exception:
                continue
            if item is None:
                continue
            if not include_offscreen and item["offscreen"]:
                continue
            if interactive_only:
                # Web/Electron containers often report anonymous Panes as
                # keyboard-focusable. They add noise without being actionable.
                if not item["interactive"]:
                    continue
                if item["role"] == "Pane" and not (item["name"] or item["automation_id"]):
                    continue
            if needle:
                haystack = "\n".join((
                    item["name"], item["automation_id"], item["class_name"], item["role"],
                    item.get("value", ""),
                )).casefold()
                if needle not in haystack:
                    continue
            matched += 1
            if len(returned) < limit:
                returned.append(item)
            else:
                truncated = True
        return {
            "elements": returned,
            "returned_count": len(returned),
            "matched_count": matched,
            "descendant_count": total,
            "truncated": truncated,
        }

    def editable_projection_for_hwnd(self, hwnd):
        """Return visible non-password Edit/Document values for draft monitoring."""
        root_hwnd = self._root_hwnd(hwnd)
        target_rect = window_rect(root_hwnd)
        root = self.uia.ElementFromHandle(root_hwnd)
        elements = root.FindAll(4, self.true_condition)  # Descendants
        editable = []
        for index in range(int(elements.Length)):
            try:
                element = elements.GetElement(index)
                control_type = int(element.CurrentControlType)
            except Exception:
                continue
            if control_type not in (50004, 50030):
                continue
            try:
                item = self._element_record(element, index, target_rect)
            except Exception:
                continue
            if item is None or item.get("offscreen") or "value" not in item:
                continue
            editable.append(item)
        return editable

    @staticmethod
    def _root_hwnd(hwnd):
        try:
            user32.GetAncestor.argtypes = [HWND, wintypes.UINT]
            user32.GetAncestor.restype = HWND
            root = user32.GetAncestor(hwnd, 2)  # GA_ROOT
            return int(root or hwnd)
        except Exception:
            return int(hwnd)

    def dialogs_for_hwnd(self, hwnd):
        hwnd = self._root_hwnd(hwnd)
        try:
            root = self.uia.ElementFromHandle(hwnd)
            elements = root.FindAll(4, self.true_condition)  # Descendants
        except Exception:
            return []
        popup_roots = []
        buttons = []
        for index in range(elements.Length):
            try:
                element = elements.GetElement(index)
                offscreen = bool(element.CurrentIsOffscreen)
                if offscreen:
                    continue
                control_type = int(element.CurrentControlType)
                class_name = element.CurrentClassName or ""
                name = element.CurrentName or ""
                if control_type == self.WINDOW_CONTROL_TYPE:
                    class_lower = class_name.lower()
                    if "popup" in class_lower or "dialog" in class_lower:
                        popup_roots.append((name, class_name, element))
                elif control_type == self.BUTTON_CONTROL_TYPE:
                    try:
                        if not bool(element.CurrentIsEnabled):
                            continue
                    except Exception:
                        pass
                    rect = element.CurrentBoundingRectangle
                    x1, y1, x2, y2 = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
                    if x2 > x1 and y2 > y1:
                        buttons.append({
                            "text": name,
                            "automation_id": element.CurrentAutomationId or "",
                            "center": [int((x1 + x2) / 2), int((y1 + y2) / 2)],
                            "rect": [x1, y1, x2, y2],
                            "uia": True,
                        })
            except Exception:
                continue
        if not popup_roots:
            return []

        # WinUI exposes both an outer "弹出窗口" and a named inner Popup at
        # the same rectangle. Group them and prefer the meaningful name.
        groups = {}
        for name, class_name, element in popup_roots:
            rect = element.CurrentBoundingRectangle
            rect_tuple = (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
            groups.setdefault(rect_tuple, []).append((name, class_name))
        base = describe_window(hwnd)
        dialogs = []
        for rect_tuple, names in groups.items():
            meaningful = [name for name, _cls in names if name and name not in self.GENERIC_POPUP_NAMES]
            title = meaningful[-1] if meaningful else (names[0][0] if names else "")
            class_name = "Popup" if any("popup" in c.lower() for _n, c in names) else names[0][1]
            button_texts = [item.get("text", "") for item in buttons]
            signature = "|%s|%s|%s|%s" % (
                hwnd, rect_tuple, title, "\x1f".join(button_texts),
            )
            item = dict(base)
            item.update({
                "title": title,
                "class_name": class_name,
                "rect": list(rect_tuple),
                "size": [rect_tuple[2] - rect_tuple[0], rect_tuple[3] - rect_tuple[1]],
                "popup_like": True,
                "uia_popup": True,
                "signature": signature,
                "buttons": list(buttons),
            })
            dialogs.append(item)
        return dialogs

    def visible_dialogs(self):
        foreground = int(user32.GetForegroundWindow() or 0)
        if not foreground:
            return []
        return self.dialogs_for_hwnd(foreground)

    def wait_gone(self, hwnd, signature, timeout=1.5):
        deadline = time.perf_counter() + max(0.0, timeout)
        while time.perf_counter() < deadline:
            signatures = {item.get("signature") for item in self.dialogs_for_hwnd(hwnd)}
            if signature not in signatures:
                return True
            time.sleep(0.02)
        signatures = {item.get("signature") for item in self.dialogs_for_hwnd(hwnd)}
        return signature not in signatures


def scan_new_popups(baseline, active_seen, uia_inspector=None):
    current = visible_top_windows()
    current_set = set(current)
    for stale in list(active_seen):
        if isinstance(stale, int) and stale not in current_set:
            active_seen.discard(stale)
    found = []
    for hwnd in current:
        if hwnd in baseline or hwnd in active_seen:
            continue
        info = describe_window(hwnd)
        active_seen.add(hwnd)
        if info["popup_like"]:
            found.append(info)
    if uia_inspector is not None:
        current_uia = uia_inspector.visible_dialogs()
        current_keys = set("uia:" + item["signature"] for item in current_uia)
        for stale in list(active_seen):
            if isinstance(stale, str) and stale.startswith("uia:") and stale not in current_keys:
                active_seen.discard(stale)
        first_scan = "uia_initialized" not in active_seen
        for item in current_uia:
            key = "uia:" + item["signature"]
            if key in active_seen:
                continue
            active_seen.add(key)
            if not first_scan:
                found.append(item)
        active_seen.add("uia_initialized")
    return found


def wait_window_gone(hwnd, timeout=1.5):
    deadline = time.perf_counter() + max(0.0, timeout)
    while time.perf_counter() < deadline:
        if not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd):
            return True
        time.sleep(0.01)
    return not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd)


def parse_region(value):
    if value is None:
        return None
    if isinstance(value, str):
        return tuple(int(part) for part in value.split(","))
    if isinstance(value, (list, tuple)):
        return tuple(int(part) for part in value)
    raise ValueError("region must be x,y,width,height")


class OutputWriter:
    def __init__(self):
        self.lock = threading.Lock()
        self.message_seq = 0

    def _payload_records(self, payload):
        """Return records short enough for an 80-column ConPTY.

        Long JSON objects are base64-framed as x/n, x/c/d..., x/z records.
        Clients reassemble them before parsing the original JSON object. This
        avoids ConPTY inserting wraps and cursor-position escapes into NDJSON.
        """
        raw = json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
        if len(raw) <= 70:
            return [raw + "\n"]
        self.message_seq += 1
        message_id = self.message_seq
        encoded = base64.b64encode(raw.encode("ascii")).decode("ascii")
        chunk_size = 48
        count = (len(encoded) + chunk_size - 1) // chunk_size
        records = ["{\"x\":%d,\"n\":%d}\n" % (message_id, count)]
        for index in range(count):
            part = encoded[index * chunk_size:(index + 1) * chunk_size]
            records.append(
                "{\"x\":%d,\"c\":%d,\"d\":\"%s\"}\n"
                % (message_id, index, part)
            )
        records.append("{\"x\":%d,\"z\":1}\n" % message_id)
        return records

    def emit(self, payload):
        with self.lock:
            sys.stdout.write("".join(self._payload_records(payload)))
            sys.stdout.flush()

    def emit_image(self, encoded, request_id, legacy=False, meta=None):
        meta = dict(meta or {})
        data = encoded["image"].split(",", 1)[1]
        chunk_size = 48
        chunk_count = (len(data) + chunk_size - 1) // chunk_size
        header = {
            "id": request_id,
            "ok": 1,
            "f": "p" if encoded["image"].startswith("data:image/png") else "j",
            "n": chunk_count,
            "w": encoded["image_width"],
            "h": encoded["image_height"],
            "sw": encoded["source_width"],
            "sh": encoded["source_height"],
        }
        if not legacy:
            header["evt"] = "frame"
            header.update(meta)
        records = []
        with self.lock:
            records.extend(self._payload_records(header))
        lines = []
        frame_seq = meta.get("seq") if not legacy else None
        for index in range(chunk_count):
            record = {
                "id": request_id,
                "c": index,
                "d": data[index * chunk_size:(index + 1) * chunk_size],
            }
            if frame_seq is not None:
                record["seq"] = frame_seq
            lines.extend(self._payload_records(record))
        done = {"id": request_id, "done": 1, "file_written": False}
        if frame_seq is not None:
            done["seq"] = frame_seq
            done["evt"] = "frame_done"
        with self.lock:
            lines.extend(self._payload_records(done))
            payload = "".join(records + lines)
            sys.stdout.write(payload)
            sys.stdout.flush()


class DesktopControlServer:
    def __init__(self):
        self.out = OutputWriter()
        self.camera = None
        self.camera_output_index = 0
        self.last_frame = None
        self.camera_lock = threading.RLock()
        # Job IDs are allocated while the same lock is held to replace a job.
        # Keep this re-entrant so start_type_async/start_watch cannot deadlock.
        self.state_lock = threading.RLock()
        self.type_thread = None
        self.type_state = None
        self.watch_thread = None
        self.watch_state = None
        self.next_job_id = 1

    def capture_raw_frame(self, timeout=2.5, output_index=0):
        replaced = None
        with self.camera_lock:
            if self.camera is None or int(output_index) != self.camera_output_index:
                replaced = self.camera
                self.camera = BASE.make_camera(int(output_index))
                self.camera_output_index = int(output_index)
                self.last_frame = None
            frame = BASE.grab_dxgi_frame(self.camera, last_frame=self.last_frame, timeout=float(timeout))
            self.last_frame = frame
            # BetterCam may reuse its staging texture on the next grab. Keep a
            # cheap RAM copy so an action can run before encoding/transmission.
            copied = frame.copy()
        if replaced is not None:
            try:
                BASE.release_camera(replaced)
            except Exception:
                pass
        return copied

    def capture_encoded(self, region=None, max_width=960, quality=58, fmt="JPEG", timeout=2.5, output_index=0):
        frame = self.capture_raw_frame(timeout=timeout, output_index=output_index)
        return BASE.encode_frame(
            frame, region=parse_region(region), max_width=int(max_width),
            quality=int(quality), fmt=fmt,
        )

    def _request_id(self):
        with self.state_lock:
            value = self.next_job_id
            self.next_job_id += 1
            return value

    def _emit_popup_frame(self, request_id, encoded, seq, source, job_id, popup):
        self.out.emit_image(encoded, request_id, legacy=False, meta={
            "seq": seq,
            "source": source,
            "job_id": job_id,
            "popup": popup,
            "captured_before_action": True,
        })

    def _scan_popups_for_state(self, state):
        inspector = state.get("uia_inspector")
        use_inspector = None
        if inspector is not None:
            now = time.perf_counter()
            interval = float(state.get("uia_poll", 0.05))
            if now - float(state.get("last_uia_scan", 0.0)) >= interval:
                state["last_uia_scan"] = now
                use_inspector = inspector
        return scan_new_popups(state["baseline"], state["active_seen"], use_inspector)

    def _resolve_popup(self, request_id, source, job_id, popups, policy, capture_spec, seq, uia_inspector=None):
        detected_at = time.perf_counter()
        clean_pops = []
        for popup in popups:
            public = dict(popup)
            public.pop("hwnd", None)
            clean_pops.append(public)
        event = {
            "evt": "popup",
            "id": request_id,
            "source": source,
            "job_id": job_id,
            "popup": clean_pops[0] if clean_pops else None,
            "popups": clean_pops,
            "detected_unix_ms": int(time.time() * 1000),
        }
        self.out.emit(event)

        capture_base_frame = None
        capture_snapshot_spec = None
        if capture_spec:
            try:
                capture_snapshot_spec = dict(capture_spec)
                capture_base_frame = self.capture_raw_frame(
                    timeout=capture_spec.get("timeout", 2.5),
                    output_index=capture_spec.get("output_index", 0),
                )
            except Exception as error:
                self.out.emit({
                    "evt": "popup_capture_error", "id": request_id,
                    "source": source, "job_id": job_id,
                    "error": "%s: %s" % (type(error).__name__, error),
                })

        policy = policy or {}
        action_result = None
        if policy and popups:
            delay_ms = max(0.0, float(policy.get("delay_ms", 0)))
            if delay_ms:
                time.sleep(delay_ms / 1000.0)
            primary = popups[0]
            button_pattern = policy.get("button_regex")
            button = None
            if button_pattern:
                regex = re.compile(button_pattern, re.IGNORECASE)
                for candidate in primary.get("buttons", []):
                    if regex.search(candidate.get("text", "")):
                        button = candidate
                        break
            if button is not None:
                cx, cy = button["center"]
                BASE.move_cursor(cx, cy, duration=0.0)
                BASE.mouse_button("left", count=1)
                action_method = "click_button"
                action_label = button.get("text", "")
            elif policy.get("key"):
                BASE.press_combo(str(policy["key"]))
                action_method = "key"
                action_label = str(policy["key"])
            else:
                action_method = None
                action_label = None
            if action_method:
                action_ms = (time.perf_counter() - detected_at) * 1000.0
                timeout_ms = max(0.0, float(policy.get("wait_until_gone_ms", 1500)))
                if primary.get("uia_popup") and uia_inspector is not None:
                    closed = uia_inspector.wait_gone(
                        int(primary["hwnd"]), primary.get("signature", ""),
                        timeout_ms / 1000.0,
                    )
                else:
                    closed = wait_window_gone(int(primary["hwnd"]), timeout_ms / 1000.0)
                action_result = {
                    "method": action_method,
                    "label": action_label,
                    "action_latency_ms": round(action_ms, 2),
                    "dialog_closed": bool(closed),
                }
                self.out.emit({
                    "evt": "popup_handled",
                    "id": request_id,
                    "source": source,
                    "job_id": job_id,
                    "result": action_result,
                })
        if capture_base_frame is not None and capture_snapshot_spec is not None:
            try:
                encoded = BASE.encode_frame(
                    capture_base_frame,
                    region=parse_region(capture_snapshot_spec.get("region")),
                    max_width=int(capture_snapshot_spec.get("max_width", 640)),
                    quality=int(capture_snapshot_spec.get("quality", 48)),
                    fmt=capture_snapshot_spec.get("format", "JPEG"),
                )
                self._emit_popup_frame(
                    request_id, encoded, seq, source, job_id,
                    clean_pops[0] if clean_pops else None,
                )
                seq += 1
            except Exception as error:
                self.out.emit({
                    "evt": "popup_capture_error", "id": request_id,
                    "source": source, "job_id": job_id,
                    "error": "%s: %s" % (type(error).__name__, error),
                })
        resume = bool(policy.get("resume", False)) and bool(action_result and action_result["dialog_closed"])
        return resume, action_result, seq

    def start_type_async(self, request, request_id):
        text = request.get("text")
        if not isinstance(text, str) or not text:
            raise ValueError("type_async requires non-empty string text")
        with self.state_lock:
            if self.type_thread is not None and self.type_thread.is_alive():
                raise RuntimeError("a type_async job is already active")
            job_id = "type-%d" % self._request_id()
            baseline = set(visible_top_windows()) if request.get("stop_on_popup", True) else set()
            capture_spec = None
            if int(request.get("capture_every", 0)) > 0:
                capture_spec = {
                    "region": request.get("region") or request.get("capture_region"),
                    "max_width": int(request.get("max_width", 640)),
                    "quality": int(request.get("quality", 48)),
                    "fmt": request.get("format", "JPEG"),
                    "timeout": float(request.get("timeout", 2.5)),
                    "output_index": int(request.get("output_index", 0)),
                }
            popup_capture = None
            if request.get("capture_on_popup", True):
                popup_capture = dict(capture_spec or {
                    "region": request.get("popup_region") or request.get("region") or request.get("capture_region"),
                    "max_width": int(request.get("max_width", 640)),
                    "quality": int(request.get("quality", 48)),
                    "fmt": request.get("format", "JPEG"),
                    "timeout": float(request.get("timeout", 2.5)),
                    "output_index": int(request.get("output_index", 0)),
                })
                if request.get("popup_region") and capture_spec:
                    popup_capture["region"] = request.get("popup_region")
            self.type_state = {
                "text": text,
                "typed": 0,
                "total": len(text),
                "cancel": threading.Event(),
                "done": threading.Event(),
                "job_id": job_id,
                "interval": max(0.0, float(request.get("interval", 0.03))),
                "poll": max(0.005, float(request.get("popup_poll", 0.02))),
                "progress_every": max(1, int(request.get("progress_every", 5))),
                "capture_every": max(0, int(request.get("capture_every", 0))),
                "capture_spec": capture_spec,
                "popup_capture": popup_capture,
                "stop_on_popup": bool(request.get("stop_on_popup", True)),
                "baseline": baseline,
                "active_seen": set(),
                "policy": request.get("popup_policy") or {},
                "uia_poll": max(0.02, float(request.get("uia_poll", 0.05))),
                "uia_inspector": None,
                "last_uia_scan": 0.0,
                "seq": 0,
                "interrupted": False,
                "reason": None,
            }
            thread = threading.Thread(
                target=self._type_worker,
                args=(request_id, self.type_state),
                name=job_id,
                daemon=True,
            )
            self.type_thread = thread
            thread.start()
        return {"ok": True, "accepted": True, "job_id": job_id, "total_chars": len(text)}

    def _type_worker(self, request_id, state):
        text = state["text"]
        typed = 0
        seq = 0
        reason = "completed"
        interrupted = False
        if state["stop_on_popup"]:
            try:
                state["uia_inspector"] = UIAInspector()
            except Exception as error:
                self.out.emit({
                    "evt": "uia_unavailable", "id": request_id,
                    "job_id": state["job_id"],
                    "error": "%s: %s" % (type(error).__name__, error),
                })
        try:
            for index, character in enumerate(text):
                if state["cancel"].is_set():
                    reason = "cancelled"
                    interrupted = True
                    break
                if state["stop_on_popup"]:
                    popups = self._scan_popups_for_state(state)
                    if popups:
                        resume, _result, seq = self._resolve_popup(
                            request_id, "type", state["job_id"], popups,
                            state["policy"], state["popup_capture"], seq,
                            state.get("uia_inspector"),
                        )
                        if resume:
                            continue
                        reason = "popup_handled" if state["policy"] else "popup"
                        interrupted = True
                        break

                BASE.type_text(character)
                typed += 1
                state["typed"] = typed

                if typed == len(text) or typed % state["progress_every"] == 0:
                    self.out.emit({
                        "evt": "type_progress",
                        "id": request_id,
                        "job_id": state["job_id"],
                        "typed_chars": typed,
                        "total_chars": state["total"],
                        "progress": round(typed / float(state["total"]), 4),
                    })
                if state["capture_spec"] and state["capture_every"] and typed % state["capture_every"] == 0:
                    encoded = self.capture_encoded(**state["capture_spec"])
                    self.out.emit_image(encoded, request_id, legacy=False, meta={
                        "seq": seq,
                        "source": "type",
                        "job_id": state["job_id"],
                        "typed_chars": typed,
                        "total_chars": state["total"],
                    })
                    seq += 1

                remaining = state["interval"]
                while remaining > 0 and index + 1 < len(text):
                    if state["cancel"].is_set():
                        break
                    chunk = min(state["poll"], remaining)
                    time.sleep(chunk)
                    remaining -= chunk
                    if state["stop_on_popup"]:
                        popups = self._scan_popups_for_state(state)
                        if popups:
                            resume, _result, seq = self._resolve_popup(
                                request_id, "type", state["job_id"], popups,
                                state["policy"], state["popup_capture"], seq,
                                state.get("uia_inspector"),
                            )
                            if resume:
                                remaining = 0
                                break
                            reason = "popup_handled" if state["policy"] else "popup"
                            interrupted = True
                            remaining = -1
                            break
                if remaining == -1:
                    break
            if state["cancel"].is_set() and not interrupted:
                reason = "cancelled"
                interrupted = True
        except Exception as error:
            reason = "error"
            interrupted = True
            self.out.emit({
                "evt": "type_error", "id": request_id,
                "job_id": state["job_id"],
                "error": "%s: %s" % (type(error).__name__, error),
            })
        finally:
            state["typed"] = typed
            state["interrupted"] = interrupted
            state["reason"] = reason
            state["seq"] = seq
            state["done"].set()
            self.out.emit({
                "evt": "type_done",
                "id": request_id,
                "job_id": state["job_id"],
                "ok": reason not in ("error",),
                "typed_chars": typed,
                "total_chars": state["total"],
                "remaining_chars": state["total"] - typed,
                "interrupted": interrupted,
                "reason": reason,
            })

    def type_cancel(self, request):
        with self.state_lock:
            state = self.type_state
            if state is None or not self.type_thread.is_alive():
                return {"ok": True, "cancelled": False, "active": False}
            state["cancel"].set()
            return {"ok": True, "cancelled": True, "job_id": state["job_id"]}

    def type_status(self):
        with self.state_lock:
            state = self.type_state
            if state is None:
                return {"ok": True, "active": False}
            return {
                "ok": True,
                "active": bool(self.type_thread and self.type_thread.is_alive()),
                "job_id": state["job_id"],
                "typed_chars": state["typed"],
                "total_chars": state["total"],
                "reason": state["reason"],
            }

    def start_watch(self, request, request_id):
        with self.state_lock:
            if self.watch_thread is not None and self.watch_thread.is_alive():
                raise RuntimeError("popup watcher is already active")
            job_id = "watch-%d" % self._request_id()
            capture_spec = None
            if request.get("capture_on_popup", True):
                capture_spec = {
                    "region": request.get("region") or request.get("capture_region"),
                    "max_width": int(request.get("max_width", 640)),
                    "quality": int(request.get("quality", 48)),
                    "fmt": request.get("format", "JPEG"),
                    "timeout": float(request.get("timeout", 2.5)),
                    "output_index": int(request.get("output_index", 0)),
                }
            baseline = set(visible_top_windows())
            state = {
                "stop": threading.Event(),
                "job_id": job_id,
                "poll": max(0.005, float(request.get("poll_interval", 0.02))),
                "baseline": baseline,
                "active_seen": set(),
                "capture_spec": capture_spec,
                "policy": request.get("popup_policy") or {},
                "uia_poll": max(0.02, float(request.get("uia_poll", 0.05))),
                "uia_inspector": None,
                "last_uia_scan": 0.0,
                "seq": 0,
            }
            self.watch_state = state
            thread = threading.Thread(
                target=self._watch_worker,
                args=(request_id, state),
                name=job_id,
                daemon=True,
            )
            self.watch_thread = thread
            thread.start()
            return {"ok": True, "watching": True, "job_id": job_id, "baseline_windows": len(baseline)}

    def _watch_worker(self, request_id, state):
        try:
            state["uia_inspector"] = UIAInspector()
        except Exception as error:
            self.out.emit({
                "evt": "uia_unavailable", "id": request_id,
                "job_id": state["job_id"],
                "error": "%s: %s" % (type(error).__name__, error),
            })
        try:
            while not state["stop"].is_set():
                popups = self._scan_popups_for_state(state)
                if popups:
                    _resume, _result, state["seq"] = self._resolve_popup(
                        request_id, "watch", state["job_id"], popups,
                        state["policy"], state["capture_spec"], state["seq"],
                        state.get("uia_inspector"),
                    )
                state["stop"].wait(state["poll"])
        except Exception as error:
            self.out.emit({
                "evt": "watch_error", "id": request_id,
                "job_id": state["job_id"],
                "error": "%s: %s" % (type(error).__name__, error),
            })

    def stop_watch(self):
        with self.state_lock:
            state = self.watch_state
            thread = self.watch_thread
            if state is None or thread is None or not thread.is_alive():
                return {"ok": True, "stopped": False}
            state["stop"].set()
            job_id = state["job_id"]
        thread.join(timeout=2.0)
        return {"ok": True, "stopped": not thread.is_alive(), "job_id": job_id}

    def stop_all(self):
        with self.state_lock:
            type_state = self.type_state
            type_thread = self.type_thread
        if type_state is not None:
            type_state["cancel"].set()
        if type_thread is not None and type_thread.is_alive():
            type_thread.join(timeout=2.0)
        self.stop_watch()
        with self.camera_lock:
            camera = self.camera
            self.camera = None
            self.last_frame = None
        if camera is not None:
            release = getattr(BASE, "release_camera", None)
            if callable(release):
                try:
                    release(camera)
                except Exception:
                    pass

    def dispatch(self, request):
        request_id = request.get("id")
        op = request.get("op")
        if op == "observe":
            encoded = self.capture_encoded(
                region=request.get("region"),
                max_width=int(request.get("max_width", 960)),
                quality=int(request.get("quality", 58)),
                fmt=request.get("format", "JPEG"),
                timeout=float(request.get("timeout", 2.5)),
                output_index=int(request.get("output_index", 0)),
            )
            self.out.emit_image(encoded, request_id, legacy=True)
            return False
        if op == "info":
            response = {"id": request_id, "ok": True}
            response.update(BASE.screen_info())
            with self.camera_lock:
                if self.camera is None:
                    self.camera = BASE.make_camera(int(request.get("output_index", 0)))
                    self.camera_output_index = int(request.get("output_index", 0))
                dxgi = BASE.dxgi_info(self.camera)
                dxgi["output_index"] = int(self.camera_output_index)
                response["dxgi"] = dxgi
            self.out.emit(response)
        elif op == "position":
            response = {"id": request_id}
            response.update(BASE.operation_position())
            self.out.emit(response)
        elif op == "move":
            response = {"id": request_id}
            response.update(BASE.operation_move(request["x"], request["y"], float(request.get("duration", 0))))
            self.out.emit(response)
        elif op == "click":
            response = {"id": request_id}
            response.update(BASE.operation_click(
                x=request.get("x"), y=request.get("y"),
                button=request.get("button", "left"),
                count=int(request.get("count", 1)),
                duration=float(request.get("duration", 0)),
                interval=float(request.get("interval", 0.08)),
            ))
            self.out.emit(response)
        elif op == "drag":
            response = {"id": request_id}
            response.update(BASE.operation_drag(
                request["x1"], request["y1"], request["x2"], request["y2"],
                duration=float(request.get("duration", 0.6)),
                button=request.get("button", "left"),
            ))
            self.out.emit(response)
        elif op == "scroll":
            response = {"id": request_id}
            response.update(BASE.operation_scroll(
                int(request["steps"]), x=request.get("x"), y=request.get("y"),
                duration=float(request.get("duration", 0)),
                horizontal=bool(request.get("horizontal", False)),
            ))
            self.out.emit(response)
        elif op == "key":
            BASE.press_combo(request["combo"])
            self.out.emit({"id": request_id, "ok": True, "key_combo": request["combo"]})
        elif op == "type":
            BASE.type_text(request["text"])
            self.out.emit({"id": request_id, "ok": True, "typed_chars": len(request["text"])})
        elif op == "wait":
            time.sleep(float(request.get("seconds", 0.1)))
            self.out.emit({"id": request_id, "ok": True, "waited": True})
        elif op == "type_async":
            response = {"id": request_id}
            response.update(self.start_type_async(request, request_id))
            self.out.emit(response)
        elif op == "type_cancel":
            response = {"id": request_id}
            response.update(self.type_cancel(request))
            self.out.emit(response)
        elif op == "type_status":
            response = {"id": request_id}
            response.update(self.type_status())
            self.out.emit(response)
        elif op == "watch_start":
            response = {"id": request_id}
            response.update(self.start_watch(request, request_id))
            self.out.emit(response)
        elif op == "watch_stop":
            response = {"id": request_id}
            response.update(self.stop_watch())
            self.out.emit(response)
        elif op == "quit":
            self.stop_all()
            self.out.emit({"id": request_id, "ok": True, "bye": True})
            return True
        else:
            raise ValueError("Unknown op: %s" % op)
        return False

    def run(self):
        restore_echo = disable_console_echo()
        # First DXGI initialization can take several hundred milliseconds.
        # Warm it in the background so a popup appearing in the first seconds
        # of a session does not pay that cost between detection and action.
        threading.Thread(target=self._warm_camera, name="dxgi-warmup", daemon=True).start()
        try:
            for raw_line in sys.stdin:
                line = raw_line.strip()
                if not line:
                    continue
                request_id = None
                try:
                    request = json.loads(line)
                    request_id = request.get("id")
                    if self.dispatch(request):
                        break
                except Exception as error:
                    self.out.emit({
                        "id": request_id,
                        "ok": False,
                        "error": "%s: %s" % (type(error).__name__, error),
                    })
        finally:
            self.stop_all()
            restore_console_echo(restore_echo)

    def _warm_camera(self):
        try:
            self.capture_raw_frame(timeout=1.5, output_index=0)
        except Exception:
            pass


def disable_console_echo():
    if not sys.stdin.isatty():
        return None
    try:
        handle = kernel32.GetStdHandle(-10)
        mode = wintypes.DWORD()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return None
        original = int(mode.value)
        kernel32.SetConsoleMode(handle, original & ~ENABLE_ECHO_INPUT)
        return handle, original
    except Exception:
        return None


def restore_console_echo(saved):
    if saved is None:
        return
    try:
        handle, mode = saved
        kernel32.SetConsoleMode(handle, mode)
    except Exception:
        pass



def main():
    parser = build_parser()
    args = parser.parse_args()
    try:
        if args.command == "serve":
            DesktopControlServer().run()
        else:
            args.func(args)
    except Exception as error:
        sys.stderr.write("%s: %s\n" % (type(error).__name__, error))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
