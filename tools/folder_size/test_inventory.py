import os
import time
from unittest import skipUnless
from unittest.mock import patch

from changes import watch
from inventory import build, read_dir
from scan import scan
import test_folder_size as original


class InventoryTests(original.Sample):
    def test_all_cached_views_match_full_scan(self):
        self.sample()
        for fast in [False, True]:
            tree = build(self.root, fast=fast)
            for path in tree.nodes:
                expected = scan(path)
                with patch("inventory.read_one", side_effect=AssertionError("cache miss")):
                    self.assertEqual(tree.view(path), expected)

    @skipUnless(read_dir, "Native module not built")
    def test_multiple_native_batches_and_unicode(self):
        folder = self.root / "图片 🌿"
        folder.mkdir()
        for number in range(1200):
            (folder / f"测试长名称-é-{number} 文件.dat").write_bytes(bytes(number % 23))
        tree = build(self.root, fast=True)
        self.assertEqual(tree.native_reads, 2)
        self.assertEqual(tree.view(str(self.root)), scan(self.root))

    def test_native_partial_failure_retries_once(self):
        self.sample()

        def fail(path, prefix, create, files, dirs, skipped, stop):
            files.append(create(1000000, "discard"))
            raise OSError("unsupported")

        with patch("inventory.read_dir", fail):
            tree = build(self.root, fast=True)
        self.assertEqual(tree.native_reads, 0)
        self.assertEqual(tree.view(str(self.root)), scan(self.root))

    def test_incremental_snapshot_isolation(self):
        self.sample()
        old = build(self.root)
        parent = self.root / "素材"
        branch = parent / "嵌套"
        (branch / "视频.bin").write_bytes(b"xyz")
        new = build(self.root, previous=old, changes=({str(branch)}, set()))
        self.assertEqual(new.reads, 1)
        self.assertEqual(new.view(str(self.root)), scan(self.root))
        self.assertEqual(old.view(str(self.root)).total, 5420)
        self.assertEqual(new.view(str(parent)).total, 103)
        self.assertIs(new.nodes[str(self.root / "代码")], old.nodes[str(self.root / "代码")])

    def test_replace_directory_with_same_name(self):
        self.sample()
        old = build(self.root)
        path = self.root / "素材"
        path.rename(self.base / "previous")
        (path / "嵌套").mkdir(parents=True)
        (path / "嵌套" / "new.bin").write_bytes(b"1")
        new = build(self.root, previous=old, changes=({str(self.root)}, {str(path)}))
        self.assertEqual(new.view(str(self.root)), scan(self.root))

    @skipUnless(os.name == "nt", "Windows changes")
    def test_windows_notifications_and_rename(self):
        self.sample()
        monitor = watch(str(self.root))
        if monitor is None:
            self.skipTest("Change notifications unavailable")
        self.addCleanup(monitor.close)
        tree = build(self.root, fast=True)
        (self.root / "代码" / "副本.bin").write_bytes(bytes(333))
        (self.root / "素材" / "嵌套").rename(self.root / "素材" / "新名称")
        (self.root / "新目录").mkdir()
        (self.root / "新目录" / "a").write_bytes(bytes(19))
        (self.root / "根文件").unlink()
        time.sleep(.05)
        events = monitor.drain()
        self.assertTrue(events[0])
        updated = build(self.root, fast=True, previous=tree, changes=events)
        self.assertEqual(updated.view(str(self.root)), scan(self.root))
        # NTFS may report additional directory timestamp changes after the writes.
        for _ in range(5):
            time.sleep(.02)
            clean = build(self.root, fast=True, previous=updated, changes=monitor.drain())
            if not clean.reads:
                break
            updated = clean
        self.assertEqual(clean.reads, 0)


class NavigationTests(original.Sample):
    make_window = original.WindowTests.make_window
    wait_for_scan = original.WindowTests.wait_for_scan

    def test_cached_navigation_incremental_and_overflow(self):
        window = self.make_window()
        window.go.invoke()
        self.wait_for_scan(window)
        with patch("inventory.read_one", side_effect=AssertionError("unexpected read")):
            window.select(window.folders.rows[0])
            window.enter.invoke()
            self.wait_for_scan(window)
        self.assertIn("目录缓存", window.status["text"])
        branch = self.root / "素材"
        (branch / "新文件").write_bytes(b"abcd")
        time.sleep(.04)
        window.refresh.invoke()
        self.wait_for_scan(window)
        self.assertEqual(window.report.total, 4200)
        if window.monitor:
            self.assertIn(window.index.reads, (1, 2))  # containing directory and its timestamp
        window.up.invoke()
        self.wait_for_scan(window)
        self.assertEqual(window.report.total, 5424)
        (self.root / "零").touch()
        if window.monitor:
            with patch.object(window.monitor, "drain", return_value=None):
                window.refresh.invoke()
        else:
            window.refresh.invoke()
        self.wait_for_scan(window)
        self.assertEqual(window.index.reads, 5)
        self.assertEqual(window.report, scan(self.root))

    def test_no_watcher_falls_back_to_full(self):
        window = self.make_window()
        with patch("app.watch", return_value=None):
            window.go.invoke()
            self.wait_for_scan(window)
            (self.root / "素材" / "副本.bin").write_bytes(b"1")
            window.refresh.invoke()
            self.wait_for_scan(window)
        self.assertEqual(window.report, scan(self.root))
        self.assertEqual(window.index.reads, 5)
