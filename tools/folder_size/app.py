"""Desktop folder scanner with explicitly confirmed Recycle Bin actions."""
import os
import queue
import subprocess
import sys
import time
import threading
import tkinter as tk
from itertools import islice
from tkinter import filedialog, font, messagebox, ttk

from recycle import recycle, target_identity
from changes import watch
from inventory import build as scan, Cancelled, read_dir
from scan import display_size, validate_root

BG, INK, MUTED = "#f2f5f8", "#182941", "#52647b"
TEAL, BLUE, WARN = "#08796e", "#3567c5", "#a54a0c"
FONT = "Microsoft YaHei UI"
SELECTION_HINT = "右键目录可统计，双击在资源管理器中定位"


def button(parent, text, command, primary=False):
    return tk.Button(parent, text=text, command=command, relief="flat", bd=0,
                     padx=15, pady=7, cursor="hand2", font=(FONT, 10, "bold"),
                     bg=TEAL if primary else "#e2e9ef", fg="white" if primary else INK,
                     activebackground="#cbdedc", activeforeground=INK)


def label(parent, text, size=10, color=INK, bold=False):
    return tk.Label(parent, text=text, fg=color, bg=parent["bg"], anchor="w",
                    font=(FONT, size, "bold" if bold else "normal"))


class Ranking(tk.Canvas):
    header = 46

    def __init__(self, parent, title, color, on_select, on_open):
        super().__init__(parent, bg="white", highlightthickness=0, width=1, height=1)
        self.color = color
        self.on_select = on_select
        self.on_open = on_open
        self.title = title
        self.face = font.Font(family=FONT, size=10)
        self.rows = []
        self.offset = 0
        self.visible = 1
        self.row_height = 38
        self.scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.scroll)
        self.scrollbar.bind("<MouseWheel>", self.wheel)
        self.menu = tk.Menu(self, tearoff=False, font=(FONT, 10))
        self.total = 0
        self.selected = None
        self.empty = "选择文件夹后开始统计"
        self.bind("<Configure>", self.draw)
        self.bind("<Button-1>", self.click)
        self.bind("<Double-Button-1>", lambda event: self.click(event, True))
        self.bind("<Button-3>", self.context_menu)
        self.bind("<MouseWheel>", self.wheel)

    def show(self, rows, total, empty="没有可列出的项目", offset=0):
        self.rows, self.total, self.empty = rows, total, empty
        self.offset = offset
        self.selected = None
        self.draw()

    def wheel(self, event):
        if event.delta:
            steps = max(1, round(abs(event.delta) / 120 * 3))
            self.scroll("scroll", -steps if event.delta > 0 else steps, "units")
        return "break"

    def scroll(self, action, amount, unit=None):
        if action == "moveto":
            target = round(float(amount) * len(self.rows))
        else:
            target = self.offset + int(amount) * (self.visible if unit == "pages" else 1)
        target = max(0, min(target, len(self.rows) - self.visible))
        if self.offset != target:
            self.offset = target
            self.draw()

    def row_at(self, y):
        local = int((y - self.header) // self.row_height)
        if 0 <= local < self.visible and self.offset + local < len(self.rows):
            return self.rows[self.offset + local]
        return None

    def click(self, event, activate=False):
        row = self.row_at(event.y)
        if row is not None:
            self.on_select(row)
            if activate:
                self.on_open()

    def context_menu(self, event):
        row = self.row_at(event.y)
        if row is None:
            return
        self.on_select(row)
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    def fit_name(self, name, width):
        if self.face.measure(name) <= width:
            return name
        tail = "…" + name[-8:]
        low, high = 0, max(0, len(name) - 8)
        while low < high:
            mid = (low + high + 1) // 2
            if self.face.measure(name[:mid] + tail) <= width:
                low = mid
            else:
                high = mid - 1
        return name[:low] + tail

    def draw(self, event=None):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        count = len(self.rows)
        available = max(1, h - self.header - 4)
        self.visible = max(1, available // 38)
        self.row_height = available / self.visible
        self.offset = max(0, min(self.offset, count - self.visible))
        end = min(count, self.offset + self.visible)
        if count > self.visible:
            self.scrollbar.place(relx=1, anchor="ne", y=self.header, height=available)
            self.scrollbar.set(self.offset / count, end / count)
            w -= self.scrollbar.winfo_reqwidth()
        else:
            self.scrollbar.place_forget()
        self.create_rectangle(16, 15, 20, 30, fill=self.color, width=0)
        self.create_text(28, 22, text=f"{self.title} · {count:,}", fill=INK, anchor="w", font=(FONT, 11, "bold"))
        self.create_text(w - 16, 22, text="大小    /    总量占比", anchor="e", fill=MUTED, font=(FONT, 9))
        self.create_line(16, 44, w - 16, 44, fill="#e4eaf0")
        if not self.rows:
            self.create_text(w / 2, h / 2, text=self.empty, fill=MUTED, font=self.face)
            return
        # Render only the visible slice, even for very large folders.
        left = 29 + max(2, len(str(count))) * 8
        for i in range(self.offset, end):
            row = self.rows[i]
            top = self.header + self.row_height * (i - self.offset)
            y = top + self.row_height / 2
            ratio = row.size / self.total if self.total else 0
            if self.selected == row:
                self.create_rectangle(4, top, w - 4, top + self.row_height, fill="#edf4f9", width=0)
            self.create_text(16, y, text=f"{i+1:02d}", anchor="w", font=("Segoe UI", 9), fill=MUTED)
            name = self.fit_name(os.path.basename(row.path), w - left - 172)
            self.create_text(left, y - 2, text=name, anchor="w", fill=INK, font=self.face)
            self.create_text(w - 83, y - 2, text=display_size(row.size), anchor="e",
                             fill=INK, font=("Segoe UI", 10, "bold"))
            self.create_text(w - 16, y - 2, text=f"{ratio:.1%}", anchor="e",
                             fill=self.color, font=("Segoe UI", 10))
            baseline = top + self.row_height - 4
            self.create_line(left, baseline, w - 16, baseline, fill="#eaf0f4", width=3)
            if ratio:
                self.create_line(left, baseline, left + max(1, (w - left - 16) * ratio), baseline,
                                 fill=self.color, width=3)


class Window:
    def __init__(self, root, initial=""):
        self.root = root
        root.title("文件夹空间统计  ·  AI-Lab")
        root.configure(bg=BG)
        root.geometry("1060x710")
        root.minsize(880, 640)
        self.events = queue.Queue()
        self.stop = None
        self.report = None
        self.index = None
        self.monitor = None
        self.fast = tk.BooleanVar(value=read_dir is not None)
        root.bind("<Destroy>", self.closed, add="+")
        self.parents = []
        self.stale_parents = set()
        self.returning = False
        self.recycled_offsets = None
        self.previous = None
        self.setting_path = False
        self.selected_item = None
        self.selected_folder = None
        self.selected_path = ""
        self.path = tk.StringVar(value=initial)
        self.selection = tk.StringVar(value=SELECTION_HINT)

        def strip(bg=BG, **kwargs):
            frame = tk.Frame(root, bg=bg)
            frame.pack(fill="x", padx=22, **kwargs)
            return frame

        title = strip(pady=(14, 10))
        label(title, "文件夹空间统计", 17, bold=True).pack(side="left")
        self.mode = tk.Checkbutton(title, text="高速扫描", variable=self.fast,
                                   command=self.change_mode, fg=INK, bg=BG, activebackground=BG,
                                   font=(FONT, 10), state="normal" if read_dir else "disabled")
        self.mode.pack(side="left", padx=16)
        self.status = label(title, "扫描只读  ·  删除需确认", color=MUTED)
        self.status.pack(side="right")
        actions = strip()
        self.up = button(actions, "返回上一级", self.go_up)
        self.up.pack(side="left", padx=(0, 8))
        self.up.config(state="disabled")
        root.bind("<Alt-Left>", lambda _: self.up.invoke())
        self.go = button(actions, "开始统计", self.start, True)
        self.go.pack(side="right")
        self.refresh = button(actions, "增量刷新", self.refresh_view)
        self.refresh.pack(side="right", padx=(8, 0))
        self.refresh.config(state="disabled")
        root.bind("<F5>", lambda _: self.refresh.invoke())
        self.choose = button(actions, "选择文件夹", self.pick)
        self.choose.pack(side="right", padx=8)
        self.entry = tk.Entry(actions, textvariable=self.path, relief="flat", font=(FONT, 11),
                              highlightthickness=1, highlightbackground="#ced8e2", highlightcolor=TEAL)
        self.entry.pack(fill="x", expand=True, ipady=6)
        self.entry.bind("<Return>", lambda _: self.start())
        track = strip(pady=(6, 9))
        track.config(height=4)
        self.activity = ttk.Progressbar(track, mode="indeterminate")
        stats = strip("white", pady=(0, 12))
        self.metrics = []
        for text in ("文件总大小", "文件数", "子目录数", "跳过 / 读取失败"):
            col = tk.Frame(stats, bg="white")
            col.pack(side="left", expand=True, fill="both", padx=16, pady=8)
            label(col, text, 9, MUTED).pack(anchor="w")
            value = label(col, "—", 14, bold=True)
            value.pack(anchor="w")
            self.metrics.append(value)
        self.details = button(stats, "查看明细", self.open_details)
        self.details.pack(side="right", padx=12)
        self.details.config(state="disabled")

        bottom = strip(side="bottom", pady=(12, 16))
        self.enter = button(bottom, "统计此目录", self.enter_folder, True)
        self.enter.pack(side="right", padx=(10, 0))
        self.enter.config(state="disabled", disabledforeground="#c4dedb")
        self.locate = button(bottom, "打开所在文件夹", self.open_location)
        self.locate.pack(side="right", padx=(10, 0))
        self.locate.config(state="disabled")
        self.copy = button(bottom, "复制路径", self.copy_path)
        self.copy.pack(side="right", padx=(10, 0))
        self.copy.config(state="disabled")
        tk.Entry(bottom, textvariable=self.selection, state="readonly", readonlybackground=BG,
                 fg=MUTED, relief="flat", font=(FONT, 10)).pack(fill="x", expand=True, ipady=8)
        body = strip(expand=True)
        body.pack_configure(fill="both")
        self.folders = Ranking(body, "一级子目录", TEAL, self.select, self.open_location)
        self.files = Ranking(body, "所有文件", BLUE, self.select, self.open_location)
        self.folders.menu.add_command(label="统计此目录", command=self.enter_folder)
        self.folders.menu.add_separator()
        for panel in (self.folders, self.files):
            panel.menu.add_command(label="打开所在文件夹", command=self.open_location)
            panel.menu.add_command(label="复制路径", command=self.copy_path)
            panel.menu.add_separator()
            panel.menu.add_command(label="删除到回收站…", command=self.recycle_selected)
        self.folders.pack(side="left", expand=True, fill="both", padx=(0, 6))
        self.files.pack(side="left", expand=True, fill="both", padx=(6, 0))
        self.path.trace_add("write", self.path_edited)
        self.entry.focus_set()

    def pick(self):
        path = filedialog.askdirectory(parent=self.root, title="选择要统计的文件夹", mustexist=True)
        if path:
            self.path.set(os.path.normpath(path))

    def path_edited(self, *_):
        if not self.setting_path:
            self.close_monitor()
            self.index = None
            self.parents.clear()
            self.stale_parents.clear()
            self.clear()

    def close_monitor(self):
        if self.monitor:
            self.monitor.close()
            self.monitor = None

    def closed(self, event):
        if event.widget is self.root:
            if self.stop:
                self.stop.set()
            self.close_monitor()

    def change_mode(self):
        if self.report is not None:
            self.start()

    def refresh_view(self):
        if self.report is not None and self.stop is None:
            self.start(refresh=True)

    def set_path(self, path):
        self.setting_path = True
        try:
            self.path.set(path)
            self.entry.xview_moveto(1)
        finally:
            self.setting_path = False

    def clear(self):
        self.report = None
        self.refresh.config(state="disabled")
        self.go.config(text="开始统计")
        self.up.config(state="disabled")
        self.status.config(text="扫描只读  ·  删除需确认", fg=MUTED)
        self.details.config(state="disabled")
        self.select(None)
        for metric in self.metrics:
            metric.config(text="—")
        for panel in (self.folders, self.files):
            panel.show([], 0, "等待统计")

    def select(self, item):
        self.selected_item = item
        self.selected_path = item.path if item else ""
        self.selected_folder = item if item in self.folders.rows else None
        self.enter.config(state="normal" if self.selected_folder else "disabled")
        self.selection.set(self.selected_path or SELECTION_HINT)
        self.locate.config(state="normal" if item else "disabled")
        self.copy.config(state="normal" if item else "disabled", text="复制路径")
        for panel in (self.folders, self.files):
            panel.selected = item
            panel.draw()

    def copy_path(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.selected_path)
        self.copy.config(text="已复制")

    def recycle_selected(self):
        if self.stop is not None or not self.report or not self.selected_item:
            return
        root, path = self.report.root, self.selected_item.path
        folder = self.selected_folder is not None
        kind = "目录及其全部内容" if folder else "文件"
        prompt = f"确定将以下{kind}移到回收站吗？\n\n{path}"
        if folder:
            prompt += "\n\n包括隐藏文件和统计时跳过的项目。"
        try:
            identity = target_identity(root, path, folder)
            if not messagebox.askokcancel("确认删除到回收站", prompt, parent=self.root,
                                          icon=messagebox.WARNING, default=messagebox.CANCEL):
                return
            recycle(root, path, folder, identity)
        except Exception as exc:
            messagebox.showerror("无法确认回收成功", f"{exc}\n\n{path}", parent=self.root)
            return

        # Old results must not reappear, even if the refresh is cancelled.
        self.stale_parents.update(view[0].root for view in self.parents)
        self.recycled_offsets = self.folders.offset, self.files.offset
        self.report = None
        self.start(refresh=True, removed=path)
        self.status.config(text="已移到回收站  ·  正在刷新…")

    def open_location(self):
        path = self.selected_path
        if not path:
            return
        try:
            os.lstat(path)
        except FileNotFoundError:
            messagebox.showwarning("找不到项目", f"项目可能已移动或删除，请重新统计。\n\n{path}",
                                   parent=self.root)
            return
        except OSError as exc:
            messagebox.showwarning("无法访问项目", str(exc), parent=self.root)
            return
        try:
            explorer = os.path.join(os.environ["SystemRoot"], "explorer.exe")
            # Explorer treats unquoted commas as separators, even in paths without spaces.
            subprocess.Popen(f'"{explorer}" /select,"{path}"', executable=explorer)
        except OSError as exc:
            messagebox.showerror("无法启动资源管理器", str(exc), parent=self.root)

    def open_details(self):
        r = self.report
        popup = tk.Toplevel(self.root)
        popup.title("统计明细")
        popup.geometry("760x430")
        text = tk.Text(popup, wrap="char", font=(FONT, 10), padx=16, pady=12, fg=INK)
        scroll = ttk.Scrollbar(popup, command=text.yview)
        scroll.pack(side="right", fill="y")
        text.configure(yscrollcommand=scroll.set)
        text.pack(fill="both", expand=True)
        text.insert("end", f"{r.root}\n文件逻辑大小合计 {r.total:,} 字节，按路径计数。\n")
        if r.errors:
            text.insert("end", "统计不完整，以下大小和排名只包含成功读取的项目。\n")
        for title, count, lines in (("读取失败", r.errors, r.error_examples),
                                    ("跳过链接、重解析点或特殊文件", r.skipped, r.skipped_examples)):
            if count:
                text.insert("end", f"\n{title} {count} 项（最多显示 30 项）\n" + "\n".join(lines) + "\n")
        def lines():
            for title, rows in (("一级子目录", r.largest_folders), ("所有层级的文件", r.largest_files)):
                yield f"\n{title} · {len(rows):,}\n"
                for row in rows:
                    yield f"{row.size:,} 字节    {row.path}\n"

        remaining = lines()
        timer = None

        def append_batch():
            nonlocal timer
            timer = None
            batch = "".join(islice(remaining, 500))
            if batch:
                text.config(state="normal")
                text.insert("end", batch)
                text.config(state="disabled")
                timer = text.after(10, append_batch)

        text.bind("<Destroy>", lambda _: text.after_cancel(timer) if timer else None)
        append_batch()

    def enter_folder(self):
        if self.stop is None and self.report and self.selected_folder:
            self.start(self.selected_folder.path)

    def go_up(self):
        if self.stop is None and self.parents:
            parent = self.parents[-1][0].root
            if parent in self.stale_parents:
                self.start(parent, returning=True)
            else:
                self.show_report(*self.parents.pop(), title="上次统计")

    def start(self, child=None, returning=False, refresh=False, removed=None):
        if self.stop is not None:
            self.stop.set()
            self.go.config(text="正在取消", state="disabled")
            return
        path = child or self.path.get().strip().strip('"')
        if not path:
            self.pick()
            path = self.path.get()
            if not path:
                return
        self.started = time.perf_counter()
        # Keep the last completed view until the new scan succeeds.
        self.returning = returning
        if self.report:
            self.previous = (self.report, self.selected_item, self.folders.offset, self.files.offset)
        if child:
            self.set_path(child)
        path = os.path.abspath(path)
        fast = self.fast.get()
        index = self.index
        changes = None
        cached = bool(index and index.fast == fast and path in index.nodes)
        if refresh and cached and self.monitor and self.monitor.root == index.root:
            try:
                changes = self.monitor.drain()
            except Exception:
                # Missing events must force a new inventory, not an outdated result.
                changes = None
            if changes is not None and removed:
                changes[0].add(os.path.dirname(removed))
        reuse = cached and (child is not None or changes is not None)
        if not reuse:
            self.close_monitor()
            self.monitor = watch(path)
            index = None
        self.scanning = "缓存" if reuse and not refresh else "增量" if reuse else "全量"
        self.clear()
        self.stop = threading.Event()
        self.mode.config(state="disabled")
        self.go.config(text="取消统计")
        self.entry.config(state="disabled")
        self.choose.config(state="disabled")
        self.status.config(text="正在读取缓存…" if self.scanning == "缓存" else "正在统计…")
        self.activity.place(relwidth=1, relheight=1)
        self.activity.start(15)
        threading.Thread(target=self.worker, args=(path, self.stop, index, changes, fast), daemon=True).start()
        self.root.after(8, self.poll)

    def worker(self, path, stop, index, changes, fast):
        try:
            validate_root(path)
            if index is None or changes is not None:
                base = index.root if index else path
                index = scan(base, fast=fast, previous=index, changes=changes, stop=stop,
                             progress=lambda *counts: self.events.put(counts))
            if path not in index.nodes:
                raise ValueError("目录已变化，请重新统计。")
            self.events.put((index, index.view(path, stop)))
        except Exception as exc:
            self.events.put(exc)

    def counts(self, files, folders, total, notes="—"):
        for label_widget, value in zip(self.metrics, (display_size(total), f"{files:,}", f"{folders:,}", notes)):
            label_widget.config(text=value)

    def poll(self):
        while True:
            try:
                item = self.events.get_nowait()
            except queue.Empty:
                self.root.after(25, self.poll)
                return
            if isinstance(item, tuple) and len(item) == 3:
                self.counts(*item)
            else:
                break
        self.activity.stop()
        self.activity.place_forget()
        self.go.config(text="开始统计", state="normal")
        self.entry.config(state="normal")
        self.choose.config(state="normal")
        self.mode.config(state="normal" if read_dir else "disabled")
        cancelled = self.stop.is_set()
        self.stop = None
        previous, self.previous = self.previous, None
        returning, self.returning = self.returning, False
        offsets, self.recycled_offsets = self.recycled_offsets, None
        if cancelled or isinstance(item, Exception):
            if self.scanning != "缓存":
                self.close_monitor()
            if offsets is not None:
                self.index = None
            if previous:
                if self.index:
                    self.fast.set(self.index.fast)
                self.show_report(*previous)
            else:
                self.clear()
                self.up.config(state="normal" if self.parents else "disabled")
            if cancelled or isinstance(item, Cancelled):
                self.status.config(text="已取消，已恢复上次结果" if previous else "已取消，未保留部分结果")
            else:
                reason = item.strerror if isinstance(item, OSError) else str(item)
                prefix = "已恢复上次结果" if previous else "无法统计"
                self.status.config(text=f"{prefix}  ·  {reason}", fg=WARN)
            return
        self.index, item = item
        if self.scanning != "缓存":
            self.stale_parents.update(view[0].root for view in self.parents)
        elapsed = (time.perf_counter() - self.started) * 1000
        if self.scanning == "缓存":
            action = "目录缓存"
        elif self.scanning == "增量":
            action = f"增量刷新 {self.index.reads:,} 个目录"
        else:
            action = "高速扫描" if self.index.native_reads else "普通扫描"
        title = f"{action}  ·  {elapsed:,.0f} ms"
        if returning:
            _, selected, left, right = self.parents.pop()
            self.stale_parents.discard(item.root)
            row = next((r for r in item.largest_folders if selected and r.path == selected.path), None)
            self.show_report(item, row, left, right, title)
            return
        if offsets is not None:
            self.show_report(item, None, *offsets, title="已移到回收站  ·  " + title)
            return
        if previous and previous[0].root != item.root:
            self.parents.append(previous)
        if previous and previous[0].root == item.root:
            self.show_report(item, None, *previous[2:], title=title)
        else:
            self.show_report(item, title=title)

    def show_report(self, item, selected=None, folder_offset=0, file_offset=0, title="统计完成"):
        self.report = item
        self.set_path(item.root)
        self.refresh.config(state="normal")
        self.go.config(text="重新统计")
        self.up.config(state="normal" if self.parents else "disabled")
        self.details.config(state="normal")
        self.counts(item.files, item.folders, item.total, f"{item.skipped:,} / {item.errors:,}")
        self.folders.show(item.largest_folders, item.total, offset=folder_offset)
        self.files.show(item.largest_files, item.total, offset=file_offset)
        self.select(selected)
        if item.errors:
            self.status.config(text="统计不完整  ·  部分项目读取失败，请查看明细", fg=WARN)
        else:
            suffix = f"  ·  跳过 {item.skipped:,} 项" if item.skipped else ""
            self.status.config(text=f"{title}  ·  {item.total:,} 字节{suffix}", fg=TEAL)


if __name__ == "__main__":
    window = tk.Tk()
    icon = os.path.join(os.path.dirname(__file__), "folder.ico")
    if os.name == "nt" and os.path.isfile(icon):
        window.iconbitmap(default=icon)
    initial = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("FOLDER_SIZE_INPUT", "")
    Window(window, initial)
    window.mainloop()
