"""Run from AI-Lab with py -3 -B -m unittest discover -s tools/folder_size -v."""
import json
import os
from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from recycle import recycle, target_identity
from scan import Item, display_size, scan


class Sample(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "中文 样例 [1] & 数据"
        self.root.mkdir()

    def sample(self):
        (self.root / "空目录").mkdir()
        (self.root / "素材" / "嵌套").mkdir(parents=True)
        (self.root / "代码").mkdir()
        for rel, size in [("素材/嵌套/视频.bin", 4096), ("素材/副本.bin", 100),
                          ("代码/副本.bin", 200), ("根文件", 1024), ("空文件", 0)]:
            (self.root / rel).write_bytes(b"x" * size)


class ScanTests(Sample):
    def test_known_totals_and_no_changes(self):
        self.sample()

        def snapshot():
            return {p: (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
                    for p in self.root.rglob("*")}

        before = snapshot()
        r = scan(self.root)
        self.assertEqual((r.total, r.files, r.folders, r.skipped, r.errors), (5420, 5, 4, 0, 0))
        self.assertEqual(r.largest_folders, [Item(4196, str(self.root / "素材")),
                                             Item(200, str(self.root / "代码")),
                                             Item(0, str(self.root / "空目录"))])
        self.assertEqual([x.size for x in r.largest_files], [4096, 1024, 200, 100, 0])
        self.assertEqual(r.largest_files[0].path, str(self.root / "素材/嵌套/视频.bin"))
        self.assertEqual(snapshot(), before)

    def test_empty_and_invalid(self):
        r = scan(self.root)
        self.assertEqual((r.total, r.files, r.folders, r.largest_files), (0, 0, 0, []))
        file = self.root / "file"
        file.touch()
        for path in (file, "", self.root / "不存在"):
            with self.assertRaises((ValueError, FileNotFoundError)):
                scan(path)
        for bad in (0, -1, 1001):
            with self.assertRaises(ValueError):
                scan(self.root, bad)
        self.assertEqual(display_size(1024**3 * 6), "6.00 GiB")

    def test_bounded_rankings(self):
        for i in range(15):
            sub = self.root / str(i)
            sub.mkdir()
            (sub / "test").write_bytes(bytes(i))
        r = scan(self.root, top=3)
        self.assertEqual(r.total, sum(range(15)))
        for ranking in (r.largest_folders, r.largest_files):
            self.assertEqual([item.size for item in ranking], [14, 13, 12])

    def test_all_rows_by_default(self):
        for i in range(24):
            sub = self.root / str(i)
            sub.mkdir()
            (sub / "test").write_bytes(bytes(i))
        report = scan(self.root)
        for rows in (report.largest_folders, report.largest_files):
            self.assertEqual([item.size for item in rows], list(reversed(range(24))))
        output = subprocess.check_output([sys.executable, "-B", str(Path(__file__).with_name("scan.py")),
                                          str(self.root), "--json"])
        data = json.loads(output)
        self.assertEqual(len(data["largest_files"]), 24)
        self.assertEqual(len(data["largest_folders"]), 24)

    def test_unreadable_subfolder(self):
        self.sample()
        denied = self.root / "素材" / "嵌套"
        real = os.scandir

        def restricted(path):
            if Path(path) == denied:
                raise PermissionError(13, "Access denied")
            return real(path)

        with patch("os.scandir", restricted):
            result = scan(self.root)
        self.assertEqual((result.errors, result.total, result.files), (1, 1324, 4))
        self.assertIn(str(denied), result.error_examples[0])

    def test_cancel_before_first_read(self):
        stop = threading.Event()
        stop.set()
        with patch("os.scandir") as reader:
            self.assertTrue(scan(self.root, stop=stop).cancelled)
            reader.assert_not_called()

    def test_partial_file_errors_and_progress(self):
        self.sample()
        original = os.DirEntry.stat
        progress = []

        def read(entry, **options):
            if entry.name == "根文件":
                raise FileNotFoundError(2, "File removed")
            return original(entry, **options)

        with patch.object(os.DirEntry, "stat", read), patch("scan.time.monotonic", side_effect=iter(range(100))):
            r = scan(self.root, progress=lambda *args: progress.append(args))
        self.assertEqual((r.total, r.errors, r.files), (4396, 1, 4))
        self.assertIn("根文件", r.error_examples[0])
        self.assertTrue(progress)

    def test_directory_link(self):
        self.sample()
        target = self.base / "外部"
        target.mkdir()
        (target / "不应统计").write_bytes(bytes(500))
        link = self.root / "素材" / "联接"
        if os.name == "nt":
            subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                            "$ErrorActionPreference='Stop'; New-Item -ItemType Junction "
                            "-Path $env:TEST_LINK -Target $env:TEST_TARGET | Out-Null"],
                           env=dict(os.environ, TEST_LINK=str(link), TEST_TARGET=str(target)),
                           check=True)
        else:
            link.symlink_to(target, target_is_directory=True)
        result = scan(self.root)
        self.assertEqual((result.total, result.skipped, result.errors), (5420, 1, 0))
        from inventory import build
        for fast in (True, False):
            self.assertEqual(build(self.root, fast=fast).view(str(self.root)), result)
        self.assertEqual(result.skipped_examples, [str(link)])
        with self.assertRaises(ValueError):
            scan(link)
        self.assertTrue((target / "不应统计").exists())

    def test_cli(self):
        self.sample()
        command = [sys.executable, "-B", str(Path(__file__).with_name("scan.py"))]
        output = subprocess.check_output(command + [str(self.root), "--top", "1", "--json"])
        data = json.loads(output)
        self.assertEqual(data["total"], 5420)
        self.assertEqual(len(data["largest_files"]), 1)
        self.assertEqual(data["root"], str(self.root))
        text = subprocess.check_output(command + [str(self.root)], encoding="utf-8")
        self.assertIn(str(self.root / "素材/嵌套/视频.bin"), text)
        bad = subprocess.run(command + [str(self.root / "不存在")], capture_output=True)
        self.assertEqual(bad.returncode, 1)


class WindowTests(Sample):
    def make_window(self):
        import tkinter as tk
        from app import Window

        self.sample()
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        self.callback_errors = []
        root.report_callback_exception = lambda *exc: self.callback_errors.append(exc)
        return Window(root, str(self.root))

    def wait_for_scan(self, window):
        deadline = time.monotonic() + 5
        while window.stop is not None and time.monotonic() < deadline:
            window.root.update()
            time.sleep(.01)
        self.assertFalse(self.callback_errors)
        self.assertIsNone(window.stop)

    def test_enter_two_levels_and_restore_without_scanning(self):
        window = self.make_window()
        window.go.invoke()
        self.wait_for_scan(window)
        self.assertEqual(window.up["state"], "disabled")
        window.select(window.files.rows[0])
        self.assertEqual(window.enter["state"], "disabled")
        folder = self.root / "素材"
        nested = folder / "嵌套"
        for path, total in [(folder, 4196), (nested, 4096)]:
            window.select(window.folders.rows[0])
            self.assertEqual(window.enter["state"], "normal")
            window.enter.invoke()
            self.assertEqual(window.up["state"], "disabled")
            self.assertEqual(window.enter["state"], "disabled")
            self.wait_for_scan(window)
            self.assertEqual(window.path.get(), str(path))
            self.assertEqual(window.report.total, total)
            self.assertEqual(window.files.rows[0].path, str(nested / "视频.bin"))
            self.assertEqual(window.up["state"], "normal")
        with patch("app.scan") as scanner:
            for path, selected, total in [(folder, nested, 4196), (self.root, folder, 5420)]:
                window.up.invoke()
                self.assertEqual(window.path.get(), str(path))
                self.assertEqual(window.selected_path, str(selected))
                self.assertEqual(window.report.total, total)
                self.assertEqual(window.enter["state"], "normal")
            self.assertEqual(window.up["state"], "disabled")
            scanner.assert_not_called()

    def test_cancel_and_missing_child_restore_selection(self):
        window = self.make_window()
        window.go.invoke()
        self.wait_for_scan(window)
        original = window.report
        empty = window.folders.rows[-1]
        window.select(empty)
        window.enter.invoke()
        window.go.invoke()
        self.wait_for_scan(window)
        self.assertIn("已取消", window.status["text"])
        self.assertIs(window.report, original)
        self.assertEqual(window.selected_path, empty.path)
        Path(empty.path).rmdir()
        window.enter.invoke()
        self.wait_for_scan(window)
        self.assertIn("已恢复", window.status["text"])
        self.assertEqual(window.path.get(), original.root)
        self.assertIs(window.report, original)
        self.assertEqual(window.up["state"], "disabled")

    def test_refresh_and_replace_starting_folder(self):
        window = self.make_window()
        window.go.invoke()
        self.wait_for_scan(window)
        window.select(window.folders.rows[-1])
        window.enter.invoke()
        self.wait_for_scan(window)
        self.assertEqual(window.report.total, 0)
        (self.root / "空目录" / "new").write_bytes(b"abc")
        window.go.invoke()
        self.wait_for_scan(window)
        self.assertEqual(window.report.total, 3)
        self.assertEqual(len(window.parents), 1)
        window.path.set(str(self.root / "代码"))
        window.go.invoke()
        self.wait_for_scan(window)
        self.assertEqual(window.report.total, 200)
        self.assertEqual(window.up["state"], "disabled")

    def test_scroll_context_menu_and_return(self):
        window = self.make_window()
        for i in range(40):
            sub = self.root / f"目录 {i}"
            sub.mkdir()
            (sub / "file").write_bytes(bytes(i + 1))
        window.go.invoke()
        self.wait_for_scan(window)
        left, right = window.folders, window.files
        self.assertEqual((len(left.rows), len(right.rows)), (43, 45))
        left.wheel(SimpleNamespace(delta=-120))
        self.assertEqual((left.offset, right.offset), (3, 0))
        left.scroll("scroll", "12", "units")
        right.scroll("moveto", "1.0")
        self.assertEqual(right.offset + right.visible, len(right.rows))
        saved = left.offset, right.offset
        target = left.rows[left.offset]
        event = SimpleNamespace(y=left.header, x_root=40, y_root=80)
        window.select(right.rows[-1])
        with patch.object(left.menu, "tk_popup") as popup:
            left.context_menu(SimpleNamespace(y=1))
            popup.assert_not_called()
            left.context_menu(event)
            popup.assert_called_once_with(40, 80)
        self.assertEqual(window.selected_path, target.path)
        left.menu.invoke("统计此目录")
        self.wait_for_scan(window)
        self.assertEqual(window.report.root, target.path)
        self.assertEqual((left.offset, right.offset), (0, 0))
        window.up.invoke()
        self.assertEqual((left.offset, right.offset), saved)
        self.assertEqual(window.selected_path, target.path)
        with patch.object(right.menu, "tk_popup"):
            right.context_menu(event)
        self.assertEqual(window.selected_path, right.rows[right.offset].path)
        self.assertEqual(window.enter["state"], "disabled")
        self.assertNotIn("统计此目录", [right.menu.entrycget(i, "label")
                                     for i in range(right.menu.index("end") + 1)
                                     if right.menu.type(i) == "command"])

    def test_cancel_recycle_from_both_menus(self):
        window = self.make_window()
        window.show_report(scan(self.root))
        with patch("app.messagebox.askokcancel", return_value=False) as ask, patch("app.recycle") as move:
            for panel in (window.files, window.folders):
                item = panel.rows[0]
                window.select(item)
                panel.menu.invoke("删除到回收站…")
                self.assertIn(item.path, ask.call_args.args[1])
                self.assertEqual(ask.call_args.kwargs["default"], "cancel")
                self.assertTrue(Path(item.path).exists())
            self.assertEqual(ask.call_count, 2)
            move.assert_not_called()
        self.assertFalse(self.callback_errors)

    def test_recycle_refreshes_current_and_parent(self):
        window = self.make_window()
        window.show_report(scan(self.root))
        window.select(window.folders.rows[0])
        window.enter.invoke()
        self.wait_for_scan(window)

        def fake_bin(root, path, folder, identity):
            self.assertEqual(target_identity(root, path, folder), identity)
            Path(path).rename(self.base / Path(path).name)

        with patch("app.messagebox.askokcancel", return_value=True), \
                patch("app.recycle", side_effect=fake_bin), patch("app.messagebox.showerror") as error:
            window.select(window.files.rows[0])
            window.files.menu.invoke("删除到回收站…")
            self.wait_for_scan(window)
            self.assertEqual(window.report.total, 100)
            self.assertIsNone(window.selected_item)
            window.up.invoke()
            self.wait_for_scan(window)
            self.assertEqual(window.report.total, 1324)
            self.assertEqual(window.selected_folder.size, 100)
            window.folders.menu.invoke("删除到回收站…")
            self.wait_for_scan(window)
            self.assertEqual(window.report.total, 1224)
            self.assertEqual(len(window.folders.rows), 2)
            error.assert_not_called()

    def test_recycle_failure_keeps_item(self):
        window = self.make_window()
        window.show_report(scan(self.root))
        item = window.files.rows[0]
        window.select(item)
        with patch("app.messagebox.askokcancel", return_value=True), \
                patch("app.recycle", side_effect=RuntimeError("无法回收")), \
                patch("app.messagebox.showerror") as error:
            window.recycle_selected()
            error.assert_called_once()
        self.assertTrue(Path(item.path).exists())
        self.assertEqual(window.report.total, 5420)
        self.assertIsNone(window.stop)

    def test_reject_changed_or_out_of_scope_target(self):
        self.sample()
        item = self.root / "根文件"
        for path, folder in [(self.base, True), (self.root, True), (item, True)]:
            with self.assertRaises(ValueError):
                target_identity(self.root, path, folder)
        identity = target_identity(self.root, item, False)
        item.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            recycle(self.root, item, False, identity)
        self.assertEqual(item.read_bytes(), b"changed")

    def test_large_list_renders_only_visible_rows(self):
        window = self.make_window()
        panel = window.files
        rows = [Item(1, f"file-{i}") for i in range(10001)]
        panel.show(rows, len(rows))
        panel.scroll("moveto", 1)
        self.assertEqual(panel.offset, len(rows) - panel.visible)
        self.assertLessEqual(len(panel.find_all()), 5 + 7 * panel.visible)
        panel.click(SimpleNamespace(y=panel.header))
        self.assertEqual(window.selected_path, rows[panel.offset].path)
        panel.scroll("scroll", -20000, "pages")
        self.assertEqual(panel.offset, 0)
        panel.show([], 0)
        self.assertIsNone(panel.row_at(panel.header))

    def test_reveal_ranked_items(self):

        window = self.make_window()
        report = scan(self.root)
        self.assertEqual(window.locate["state"], "disabled")
        with patch("app.subprocess.Popen") as launch:
            for panel, rows in ((window.files, report.largest_files),
                                (window.folders, report.largest_folders)):
                panel.show(rows, report.total)
                first_row = SimpleNamespace(y=46)
                panel.click(first_row)
                self.assertEqual(window.locate["state"], "normal")
                launch.assert_not_called()
                window.locate.invoke()
                launch.assert_called_once()
                self.assertTrue(launch.call_args.args[0].endswith(f' /select,"{rows[0].path}"'))
                launch.reset_mock()
                panel.click(SimpleNamespace(y=0), activate=True)
                launch.assert_not_called()
                panel.click(first_row, activate=True)
                launch.assert_called_once()
                self.assertTrue(launch.call_args.args[0].endswith(f' /select,"{rows[0].path}"'))
                launch.reset_mock()
            window.clear()
            self.assertEqual(window.locate["state"], "disabled")
            window.locate.invoke()
            launch.assert_not_called()

    def test_missing_item_and_explorer_errors(self):
        window = self.make_window()
        report = scan(self.root)
        with patch("app.subprocess.Popen") as launch, patch("app.messagebox.showwarning") as warn:
            for item in (report.largest_files[0], report.largest_folders[-1]):
                window.select(item)
                target = Path(item.path)
                if target.is_dir():
                    target.rmdir()
                else:
                    target.unlink()
                window.locate.invoke()
                self.assertIn(item.path, warn.call_args.args[1])
            self.assertEqual(warn.call_count, 2)
            launch.assert_not_called()
            window.select(report.largest_folders[0])
            with patch("app.os.lstat", side_effect=PermissionError("access denied")):
                window.locate.invoke()
            self.assertEqual(warn.call_args.args[0], "无法访问项目")
            launch.assert_not_called()
            launch.side_effect = OSError("explorer.exe")
            with patch("app.messagebox.showerror") as error:
                window.locate.invoke()
                error.assert_called_once()

    def test_scan_select_clear_cancel_and_retry(self):
        window = self.make_window()
        root = window.root

        window.go.invoke()
        self.wait_for_scan(window)
        self.assertEqual(window.report.total, 5420)
        window.select(window.files.rows[0])
        self.assertEqual(window.selection.get(), str(self.root / "素材/嵌套/视频.bin"))
        with patch.object(root, "clipboard_clear"), patch.object(root, "clipboard_append") as copy:
            window.copy.invoke()
            copy.assert_called_once_with(window.selected_path)
        window.path.set(str(self.root / "空目录"))
        self.assertIsNone(window.report)
        window.go.invoke()
        window.go.invoke()
        self.wait_for_scan(window)
        self.assertIn("已取消", window.status["text"])
        window.go.invoke()
        self.wait_for_scan(window)
        self.assertEqual(window.report.total, 0)
        window.fast.set(False)  # Inject the read error into the portable backend.
        with patch("os.scandir", side_effect=PermissionError(13, "Access denied")):
            window.go.invoke()
            self.wait_for_scan(window)
        self.assertIn("统计不完整", window.status["text"])
        self.assertEqual(window.report.errors, 1)
        window.path.set(str(self.root / "不存在"))
        window.go.invoke()
        self.wait_for_scan(window)
        self.assertIn("无法统计", window.status["text"])


if __name__ == "__main__":
    unittest.main()
