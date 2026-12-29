"""Read-only folder totals and size rankings. No GUI dependencies."""
import argparse
import heapq
import json
import os
import stat
import sys
import time
from dataclasses import asdict, dataclass, field
from threading import Event
from typing import Callable


@dataclass(order=True, slots=True)
class Item:
    size: int
    path: str


@dataclass
class Report:
    root: str
    total: int = 0
    files: int = 0
    folders: int = 0
    skipped: int = 0
    errors: int = 0
    cancelled: bool = False
    largest_folders: list[Item] = field(default_factory=list)
    largest_files: list[Item] = field(default_factory=list)
    skipped_examples: list[str] = field(default_factory=list)
    error_examples: list[str] = field(default_factory=list)

    def note(self, path, error=None):
        if error is None:
            self.skipped += 1
            if len(self.skipped_examples) < 30:
                self.skipped_examples.append(path)
        else:
            self.errors += 1
            if len(self.error_examples) < 30:
                self.error_examples.append(f"{path}  ·  {error.strerror or error}")


def display_size(size):
    amount = float(size)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB", "EiB"):
        if amount < 1024 or unit == "EiB":
            return f"{size:,} B" if unit == "B" else f"{amount:,.2f} {unit}"
        amount /= 1024


def is_link(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def validate_root(path):
    if not path:
        raise ValueError("请先选择一个文件夹。")
    root = os.path.abspath(path)
    info = os.lstat(root)
    if is_link(info):
        raise ValueError("所选目录是链接或重解析点，请选择目标文件夹本身。")
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("请选择文件夹，不能选择单个文件。")
    return root


def scan(path, top=None, stop: Event | None = None,
         progress: Callable[[int, int, int], None] | None = None):
    """Count each file path once. Only direct child folders enter the folder list."""
    if top is not None and not 1 <= top <= 1000:
        raise ValueError("排行数量必须在 1 到 1000 之间。")
    root = validate_root(path)
    report = Report(root)
    next_update = time.monotonic() + 0.15

    def rank(items, size, name):
        if top is None:
            items.append(Item(size, name))
        elif len(items) < top:
            heapq.heappush(items, Item(size, name))
        elif size >= items[0].size:
            heapq.heappushpop(items, Item(size, name))

    def cancelled():
        nonlocal next_update
        if stop and stop.is_set():
            report.cancelled = True
            return True
        if progress and time.monotonic() >= next_update:
            progress(report.files, report.folders, report.total)
            next_update = time.monotonic() + 0.15
        return False

    def read_folder(folder, children):
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if cancelled():
                        return
                    try:
                        meta = entry.stat(follow_symlinks=False)
                    except OSError as exc:
                        report.note(entry.path, exc)
                        continue
                    if is_link(meta):
                        report.note(entry.path)
                    elif stat.S_ISDIR(meta.st_mode):
                        report.folders += 1
                        children.append(entry.path)
                    elif stat.S_ISREG(meta.st_mode):
                        report.files += 1
                        report.total += meta.st_size
                        rank(report.largest_files, meta.st_size, entry.path)
                    else:
                        report.note(entry.path)
        except OSError as exc:
            report.note(folder, exc)

    # Process each top-level branch separately. Descendants contribute to
    # its subtotal via the running total, never by adding directory sizes.
    branches = []
    if not cancelled():
        read_folder(root, branches)
    for branch in branches:
        if cancelled():
            break
        before = report.total
        pending = [branch]
        while pending and not cancelled():
            read_folder(pending.pop(), pending)
        if report.cancelled:
            break
        rank(report.largest_folders, report.total - before, branch)

    if not report.cancelled:
        for rows in (report.largest_folders, report.largest_files):
            rows.sort(key=lambda item: (item.size, item.path), reverse=True)
    return report


def main():
    parser = argparse.ArgumentParser(description="按文件逻辑大小统计目录，跳过链接和重解析点。")
    parser.add_argument("path", help="要统计的目录")
    parser.add_argument("--top", type=int, help="仅列出每份排行的前 N 项，默认全部列出")
    parser.add_argument("--json", action="store_true", help="输出 JSON，大小单位为字节")
    args = parser.parse_args()
    try:
        result = scan(args.path, args.top)
    except (ValueError, OSError) as exc:
        print(f"无法统计  {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(asdict(result), ensure_ascii=True))
    else:
        print(result.root)
        print(f"合计 {display_size(result.total)}（{result.total:,} 字节）  "
              f"文件 {result.files:,}  子目录 {result.folders:,}  跳过 {result.skipped:,}")
        if result.errors:
            print(f"统计不完整，读取失败 {result.errors} 项")
        for title, rows in (("一级子目录", result.largest_folders), ("所有层级的文件", result.largest_files)):
            print(f"\n{title}")
            for row in rows:
                print(f"{display_size(row.size):>14}  {row.path}")
        for message in result.error_examples:
            print("读取失败  " + message)
        for path in result.skipped_examples:
            print("已跳过  " + path)
    return 2 if result.errors else 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if not stream.isatty():
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.exit(main())
