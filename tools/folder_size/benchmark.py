"""Measure the two engines on generated data only. No user directories are scanned."""
from pathlib import Path
from statistics import median
import gc
import os
import tempfile
import time
import tracemalloc

from changes import watch
from inventory import build, read_dir
from scan import scan


def populate(base):
    for i in range(256):
        path = base / str(i % 4) / f"目录{i}"
        path.mkdir(parents=True)
        for j in range(64):
            (path / f"文件{j:03d}.bin").write_bytes(bytes(i + j))


def measure(root, rounds=9):
    root = os.path.abspath(root)
    child = os.path.join(root, "0")
    modified = Path(child) / "目录0" / "文件000.bin"
    assert modified.read_bytes() == b"" and read_dir is not None
    progress = lambda *_: None
    log = {}
    monitor = watch(root)
    assert monitor is not None

    def timed(name, fn):
        start = time.perf_counter()
        answer = fn()
        log.setdefault(name, []).append((time.perf_counter() - start) * 1000)
        return answer

    def full(fast):
        index = build(root, fast=fast, progress=progress)
        return index, index.view(root)

    try:
        for i in range(rounds + 1):
            gc.collect()
            ref = timed("原扫描", lambda: scan(root, progress=progress))
            _, ordinary = timed("普通模式", lambda: full(False))
            index, result = timed("高速模式", lambda: full(True))
            assert index.native_reads == 261 and ref == result == ordinary
            sub = timed("原子目录", lambda: scan(child, progress=progress))
            cached = timed("缓存子目录", lambda: index.view(child))
            assert sub == cached
            monitor.drain()
            modified.write_bytes(bytes(123 + i))
            time.sleep(.03)  # let Windows deliver changes before the measured refresh
            def update():
                changes = monitor.drain()
                assert changes and changes[0]
                updated = build(root, fast=True, previous=index, changes=changes, progress=progress)
                return updated, updated.view(root)
            updated, report = timed("单文件变化后刷新", update)
            assert report == scan(root) and 0 < updated.reads < index.reads
            print(f"轮次 {i}，增量读取 {updated.reads}/{index.reads} 个目录")
            modified.write_bytes(b"")
        for label, samples in log.items():
            print(f"{label}  {median(samples[1:]):.3f} ms")
        for name, action in [("原扫描", lambda: scan(root)), ("高速含索引", lambda: full(True))]:
            gc.collect()
            tracemalloc.start()
            current = action()
            used, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            print(f"{name} Python 内存 {used / 2**20:.2f} MiB，峰值 {peak / 2**20:.2f} MiB")
            del current
    finally:
        monitor.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="AI-Lab-008-") as temp:
        base = Path(temp) / "数据"
        populate(base)
        measure(base)
