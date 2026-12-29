"""Immutable directory snapshots. Workers build a replacement, never mutate a live view."""
from dataclasses import dataclass, field, replace
from operator import attrgetter
import os
import stat
import time

from scan import Item, Report, is_link, validate_root

try:
    from _fastdir import read_dir
except ImportError:
    read_dir = None


@dataclass(slots=True)
class Directory:
    files: list = field(default_factory=list)
    children: list = field(default_factory=list)
    skipped: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    direct: int = 0
    total: int = 0

    def error(self, path, exc):
        self.errors.append(f"{path}  ·  {exc.strerror or exc}")


def read_one(path, fast, stop):
    if fast and read_dir:
        node = Directory()
        try:
            prefix = os.path.join(path, "")
            read_dir(path, prefix, Item, node.files, node.children, node.skipped,
                     stop.is_set if stop else None)
            return node, True
        except OSError:
            # Never combine partial native results with the fallback enumeration.
            pass
    node = Directory()
    try:
        if is_link(os.lstat(path)):
            node.skipped.append(path)
            return node, False
        with os.scandir(path) as entries:
            for entry in entries:
                if stop and stop.is_set():
                    break
                try:
                    meta = entry.stat(follow_symlinks=False)
                except OSError as exc:
                    node.error(entry.path, exc)
                    continue
                if is_link(meta):
                    node.skipped.append(entry.path)
                elif stat.S_ISDIR(meta.st_mode):
                    node.children.append(entry.path)
                elif stat.S_ISREG(meta.st_mode):
                    node.files.append(Item(meta.st_size, entry.path))
                else:
                    node.skipped.append(entry.path)
    except OSError as exc:
        node.error(path, exc)
    return node, False


class Cancelled(Exception):
    pass


@dataclass
class Inventory:
    root: str
    nodes: dict
    fast: bool
    reads: int = 0
    native_reads: int = 0

    def view(self, root, stop=None):
        """Assemble a report without enumerating or copying file metadata again."""
        result = Report(root)
        rows = result.largest_files
        direct = self.nodes[root]
        for child in direct.children:
            result.largest_folders.append(Item(self.nodes[child].total, child))
        result.total = direct.total
        pending = [root]
        while pending:
            if stop and stop.is_set():
                raise Cancelled
            node = self.nodes[pending.pop()]
            rows.extend(node.files)
            pending.extend(node.children)
            result.folders += len(node.children)
            result.skipped += len(node.skipped)
            result.errors += len(node.errors)
            if node.errors:
                result.error_examples.extend(node.errors[:30 - len(result.error_examples)])
            if node.skipped:
                result.skipped_examples.extend(node.skipped[:30 - len(result.skipped_examples)])
        result.files = len(rows)
        key = attrgetter("size", "path")
        rows.sort(key=key, reverse=True)
        result.largest_folders.sort(key=key, reverse=True)
        return result


def build(root, *, fast=False, stop=None, progress=None, previous=None, changes=None):
    """Reuse clean directories. Changes are (parent paths to list, new subtree paths)."""
    root = validate_root(root)
    reuse = previous is not None and previous.root == root and previous.fast == fast and changes is not None
    older = previous.nodes if reuse else {}
    dirty, added = changes if reuse else (set(), set())
    dirty = {os.path.normcase(p) for p in dirty}
    added = {os.path.normcase(p) for p in added}
    result = Inventory(root, {}, fast)
    nodes = result.nodes
    pending = [(root, False)]
    files = folders = total = 0
    next_update = time.monotonic() + .15
    # Insertion order is parent before child. Compute totals in reverse below.
    while pending:
        if stop and stop.is_set():
            raise Cancelled
        path, invalidate = pending.pop()
        cached = older.get(path)
        normalized = os.path.normcase(path) if reuse else path
        invalidate = invalidate or normalized in added or cached is None
        if invalidate or cached.errors or normalized in dirty:
            node, native = read_one(path, fast, stop)
            if stop and stop.is_set():
                raise Cancelled
            result.reads += 1
            result.native_reads += native
            node.direct = sum(row.size for row in node.files)
        else:
            node = cached
        nodes[path] = node
        pending.extend((child, invalidate) for child in node.children)
        files += len(node.files)
        folders += len(node.children)
        if progress:
            total += node.direct
            if time.monotonic() >= next_update:
                progress(files, folders, total)
                next_update = time.monotonic() + .15
    for path in reversed(nodes):
        node = nodes[path]
        total = node.direct + sum(nodes[c].total for c in node.children)
        if node.total != total:
            nodes[path] = replace(node, total=total)
    return result
