"""Transactional Unicode clipboard input for Windows.

The desktop agent uses the system clipboard only because Chromium and several
Electron applications do not accept reliable Unicode SendInput text.  This
module keeps that fallback bounded: it refuses to overwrite non-text-only
clipboard content, marks the temporary value as private, and restores the
previous text unless another process changed the clipboard in the meantime.
"""

import ctypes
from ctypes import wintypes
import time


CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002


class ClipboardSafetyError(RuntimeError):
    """Structured failure raised before unsafe clipboard replacement."""

    def __init__(self, message, kind="clipboard_safety_error", details=None, hint=None):
        super().__init__(message)
        self.kind = kind
        self.details = details or {}
        self.hint = hint
        self.retryable = False


def _default_api():
    return ctypes.windll.user32, ctypes.windll.kernel32


def _configure_api(user32, kernel32):
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.EnumClipboardFormats.argtypes = [wintypes.UINT]
    user32.EnumClipboardFormats.restype = wintypes.UINT
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.GetClipboardSequenceNumber.argtypes = []
    user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
    user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterClipboardFormatW.restype = wintypes.UINT

    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = wintypes.LPVOID
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL


def _open_clipboard(user32, attempts=25):
    for _ in range(attempts):
        if user32.OpenClipboard(None):
            return True
        time.sleep(0.02)
    return False


def _clipboard_formats(user32):
    formats = []
    current = 0
    while len(formats) < 1024:
        current = int(user32.EnumClipboardFormats(current) or 0)
        if current == 0:
            break
        formats.append(current)
    return formats


def _read_unicode_text(user32, kernel32):
    handle = user32.GetClipboardData(CF_UNICODETEXT)
    if not handle:
        return None
    pointer = kernel32.GlobalLock(handle)
    if not pointer:
        raise OSError("GlobalLock failed while reading the clipboard")
    try:
        return ctypes.wstring_at(pointer)
    finally:
        kernel32.GlobalUnlock(handle)


def _allocate_global(kernel32, data):
    handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not handle:
        raise OSError("GlobalAlloc failed while preparing clipboard data")
    pointer = kernel32.GlobalLock(handle)
    if not pointer:
        kernel32.GlobalFree(handle)
        raise OSError("GlobalLock failed while preparing clipboard data")
    try:
        ctypes.memmove(pointer, data, len(data))
    finally:
        kernel32.GlobalUnlock(handle)
    return handle


def _privacy_formats(user32):
    names = (
        ("CanIncludeInClipboardHistory", 0),
        ("CanUploadToCloudClipboard", 0),
        ("ExcludeClipboardContentFromMonitorProcessing", 1),
    )
    result = []
    for name, value in names:
        format_id = int(user32.RegisterClipboardFormatW(name) or 0)
        if format_id:
            result.append((format_id, value))
    return result


def _write_clipboard(user32, kernel32, text, exclude_from_history=True):
    privacy_formats = (
        _privacy_formats(user32) if exclude_from_history else []
    )
    if not _open_clipboard(user32):
        raise OSError("OpenClipboard failed")
    handles = []
    try:
        if not user32.EmptyClipboard():
            raise OSError("EmptyClipboard failed")

        unicode_handle = _allocate_global(
            kernel32, (str(text) + "\0").encode("utf-16-le")
        )
        handles.append({
            "format_id": CF_UNICODETEXT,
            "handle": unicode_handle,
            "transferred": False,
        })
        if privacy_formats:
            for format_id, value in privacy_formats:
                data = int(value).to_bytes(4, "little", signed=False)
                handles.append({
                    "format_id": format_id,
                    "handle": _allocate_global(kernel32, data),
                    "transferred": False,
                })

        for item in handles:
            format_id = item["format_id"]
            handle = item["handle"]
            if not user32.SetClipboardData(format_id, handle):
                raise OSError(
                    "SetClipboardData failed for clipboard format %d" % format_id
                )
            # SetClipboardData owns the handle after a successful call.
            item["transferred"] = True
            item["handle"] = None
    finally:
        user32.CloseClipboard()
        for item in handles:
            if item["transferred"]:
                continue
            handle = item["handle"]
            try:
                if handle:
                    kernel32.GlobalFree(handle)
            except Exception:
                pass


def _clear_clipboard(user32):
    if not _open_clipboard(user32):
        raise OSError("OpenClipboard failed")
    try:
        if not user32.EmptyClipboard():
            raise OSError("EmptyClipboard failed")
    finally:
        user32.CloseClipboard()


def capture_clipboard(user32=None, kernel32=None):
    """Capture restorable clipboard content without removing non-text data."""
    if user32 is None or kernel32 is None:
        default_user32, default_kernel32 = _default_api()
        user32 = user32 or default_user32
        kernel32 = kernel32 or default_kernel32
    _configure_api(user32, kernel32)
    sequence = int(user32.GetClipboardSequenceNumber() or 0)
    if not _open_clipboard(user32):
        raise ClipboardSafetyError(
            "clipboard is busy; no input was sent",
            kind="clipboard_busy",
            hint="Release the clipboard or retry the clipboard input later.",
        )
    try:
        formats = _clipboard_formats(user32)
        has_text = CF_UNICODETEXT in formats
        text = _read_unicode_text(user32, kernel32) if has_text else None
    finally:
        user32.CloseClipboard()
    if formats and not has_text:
        raise ClipboardSafetyError(
            "clipboard contains non-text data that cannot be restored safely",
            kind="clipboard_non_text_content",
            details={"formats": formats},
            hint=(
                "Preserve that clipboard content elsewhere and clear the clipboard, "
                "or use a non-clipboard input method."
            ),
        )
    return {
        "has_text": bool(has_text),
        "text": text,
        "had_content": bool(formats),
        "sequence": sequence,
    }


def replace_clipboard_text(text, user32=None, kernel32=None):
    """Replace clipboard text with a private pastable value and return a token."""
    if user32 is None or kernel32 is None:
        default_user32, default_kernel32 = _default_api()
        user32 = user32 or default_user32
        kernel32 = kernel32 or default_kernel32
    _configure_api(user32, kernel32)
    before = capture_clipboard(user32=user32, kernel32=kernel32)
    try:
        _write_clipboard(user32, kernel32, text, exclude_from_history=True)
    except Exception:
        try:
            if before["has_text"]:
                _write_clipboard(user32, kernel32, before["text"] or "")
            else:
                _clear_clipboard(user32)
        except Exception:
            pass
        raise
    return {
        "before": before,
        "sequence_after_replace": int(
            user32.GetClipboardSequenceNumber() or 0
        ),
        "privacy_formats_requested": True,
    }


def finish_clipboard_text(transaction, user32=None, kernel32=None):
    """Restore prior text only if another process has not changed the clipboard."""
    if user32 is None or kernel32 is None:
        default_user32, default_kernel32 = _default_api()
        user32 = user32 or default_user32
        kernel32 = kernel32 or default_kernel32
    _configure_api(user32, kernel32)
    current_sequence = int(user32.GetClipboardSequenceNumber() or 0)
    expected_sequence = int(transaction.get("sequence_after_replace") or 0)
    if current_sequence != expected_sequence:
        return {
            "restored": False,
            "reason": "clipboard_changed_by_other_process",
            "sequence_expected": expected_sequence,
            "sequence_current": current_sequence,
            "history_excluded": bool(transaction.get("privacy_formats_requested")),
        }
    before = transaction.get("before") or {}
    try:
        if before.get("has_text"):
            _write_clipboard(
                user32,
                kernel32,
                before.get("text") or "",
                exclude_from_history=True,
            )
            reason = "previous_text_restored"
        else:
            _clear_clipboard(user32)
            reason = "clipboard_cleared"
    except Exception as error:
        return {
            "restored": False,
            "reason": "restore_failed",
            "error": "%s: %s" % (type(error).__name__, error),
            "history_excluded": bool(transaction.get("privacy_formats_requested")),
        }
    return {
        "restored": True,
        "reason": reason,
        "sequence_after_restore": int(
            user32.GetClipboardSequenceNumber() or 0
        ),
        "history_excluded": bool(transaction.get("privacy_formats_requested")),
    }
