import unittest
from unittest import mock

from desktop_agent import clipboard_safety


class FakeClipboardAPI:
    def __init__(self, text="旧剪贴板", content=True):
        self.sequence = 10
        self.text = text if content else None
        self.content = bool(content)
        self.formats = [13] if content and text is not None else ([2] if content else [])
        self.registered = {}

    def OpenClipboard(self, _owner):
        return 1

    def CloseClipboard(self):
        return 1

    def EmptyClipboard(self):
        self.sequence += 1
        self.text = None
        self.content = False
        self.formats = []
        return 1

    def EnumClipboardFormats(self, current):
        if not self.formats:
            return 0
        if not current:
            return self.formats[0]
        try:
            index = self.formats.index(int(current))
        except ValueError:
            return 0
        return self.formats[index + 1] if index + 1 < len(self.formats) else 0

    def GetClipboardData(self, format_id):
        return 1 if int(format_id) == 13 and self.text is not None else 0

    def SetClipboardData(self, format_id, handle):
        self.sequence += 1
        format_id = int(format_id)
        if format_id == 13:
            self.text = self.kernel.handles[int(handle)].decode("utf-16-le").rstrip("\0")
            self.content = True
        if format_id not in self.formats:
            self.formats.append(format_id)
        return handle

    def GetClipboardSequenceNumber(self):
        return self.sequence

    def RegisterClipboardFormatW(self, name):
        if name not in self.registered:
            self.registered[name] = 0xC000 + len(self.registered) + 1
        return self.registered[name]

    def change_externally(self, text):
        self.sequence += 1
        self.text = text
        self.content = True
        self.formats = [13]


class FakeKernelAPI:
    def __init__(self):
        self.handles = {}
        self.next_handle = 100

    def GlobalFree(self, _handle):
        return 0


def fake_allocate(kernel, data):
    kernel.next_handle += 1
    kernel.handles[kernel.next_handle] = bytes(data)
    return kernel.next_handle


def fake_read_text(user32, _kernel32):
    return user32.text if user32.GetClipboardData(13) else None


class ClipboardSafetyTests(unittest.TestCase):
    def setUp(self):
        self.user32 = FakeClipboardAPI()
        self.kernel32 = FakeKernelAPI()
        self.user32.kernel = self.kernel32
        patches = [
            mock.patch.object(clipboard_safety, "_configure_api"),
            mock.patch.object(clipboard_safety, "_allocate_global", side_effect=fake_allocate),
            mock.patch.object(clipboard_safety, "_read_unicode_text", side_effect=fake_read_text),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_replacement_is_private_and_prior_text_is_restored(self):
        transaction = clipboard_safety.replace_clipboard_text(
            "临时中文输入", self.user32, self.kernel32
        )
        self.assertEqual(self.user32.text, "临时中文输入")
        registered_names = set(self.user32.registered)
        self.assertIn("CanIncludeInClipboardHistory", registered_names)
        self.assertIn("CanUploadToCloudClipboard", registered_names)
        self.assertIn("ExcludeClipboardContentFromMonitorProcessing", registered_names)

        restored = clipboard_safety.finish_clipboard_text(
            transaction, self.user32, self.kernel32
        )
        self.assertTrue(restored["restored"])
        self.assertEqual(restored["reason"], "previous_text_restored")
        self.assertEqual(self.user32.text, "旧剪贴板")

    def test_restore_yields_to_external_clipboard_change(self):
        transaction = clipboard_safety.replace_clipboard_text(
            "临时输入", self.user32, self.kernel32
        )
        self.user32.change_externally("用户刚复制的新内容")
        result = clipboard_safety.finish_clipboard_text(
            transaction, self.user32, self.kernel32
        )
        self.assertFalse(result["restored"])
        self.assertEqual(result["reason"], "clipboard_changed_by_other_process")
        self.assertEqual(self.user32.text, "用户刚复制的新内容")

    def test_empty_clipboard_returns_to_empty(self):
        self.user32 = FakeClipboardAPI(content=False)
        self.user32.kernel = self.kernel32
        transaction = clipboard_safety.replace_clipboard_text(
            "临时值", self.user32, self.kernel32
        )
        restored = clipboard_safety.finish_clipboard_text(
            transaction, self.user32, self.kernel32
        )
        self.assertTrue(restored["restored"])
        self.assertEqual(restored["reason"], "clipboard_cleared")
        self.assertIsNone(self.user32.text)
        self.assertFalse(self.user32.content)

    def test_non_text_only_clipboard_is_rejected_before_replacement(self):
        self.user32 = FakeClipboardAPI(text=None, content=True)
        self.user32.kernel = self.kernel32
        with self.assertRaises(clipboard_safety.ClipboardSafetyError) as caught:
            clipboard_safety.capture_clipboard(self.user32, self.kernel32)
        self.assertEqual(caught.exception.kind, "clipboard_non_text_content")
        self.assertEqual(self.user32.formats, [2])

    def test_restore_failure_is_reported_without_masking_the_input_result(self):
        transaction = clipboard_safety.replace_clipboard_text(
            "临时输入", self.user32, self.kernel32
        )
        with mock.patch.object(clipboard_safety, "_open_clipboard", return_value=False):
            result = clipboard_safety.finish_clipboard_text(
                transaction, self.user32, self.kernel32
            )
        self.assertFalse(result["restored"])
        self.assertEqual(result["reason"], "restore_failed")
        self.assertIn("OpenClipboard failed", result["error"])


if __name__ == "__main__":
    unittest.main()
