"""One overlapped Windows directory subscription, owned by the Tk thread."""
import os
import time

try:
    import pywintypes
    import win32event
    import win32file
    import win32con as c
except ImportError:
    win32file = None


def identity(path):
    meta = os.lstat(path)
    return meta.st_dev, meta.st_ino


class Changes:
    def __init__(self, root):
        self.root = root
        self.key = identity(root)
        self.buffer = win32file.AllocateReadBuffer(65536)
        self.io = pywintypes.OVERLAPPED()
        self.io.hEvent = win32event.CreateEvent(None, True, False, None)
        self.handle = win32file.CreateFile(
            root, 1, c.FILE_SHARE_READ | c.FILE_SHARE_WRITE | c.FILE_SHARE_DELETE,
            None, c.OPEN_EXISTING, c.FILE_FLAG_BACKUP_SEMANTICS |
            win32file.FILE_FLAG_OPEN_REPARSE_POINT | c.FILE_FLAG_OVERLAPPED, None)
        try:
            self.arm()
        except Exception:
            self.handle.Close()
            raise

    def arm(self):
        win32event.ResetEvent(self.io.hEvent)
        mask = (c.FILE_NOTIFY_CHANGE_FILE_NAME | c.FILE_NOTIFY_CHANGE_DIR_NAME |
                c.FILE_NOTIFY_CHANGE_ATTRIBUTES | c.FILE_NOTIFY_CHANGE_SIZE |
                c.FILE_NOTIFY_CHANGE_LAST_WRITE | c.FILE_NOTIFY_CHANGE_SECURITY)
        win32file.ReadDirectoryChangesW(self.handle, self.buffer, True, mask, self.io)

    def drain(self):
        """None means events are unreliable and a complete scan is necessary."""
        dirty, added = set(), set()
        if self.key != identity(self.root):
            return None
        for batch in range(64):
            # After rearming, allow queued changes to reach the new buffer.
            if batch == 1:
                time.sleep(.001)
            if win32event.WaitForSingleObject(self.io.hEvent, 0) != win32event.WAIT_OBJECT_0:
                return dirty, added
            length = win32file.GetOverlappedResult(self.handle, self.io, False)
            if not length:  # Windows discards the whole buffer on overflow.
                return None
            events = win32file.FILE_NOTIFY_INFORMATION(self.buffer, length)
            self.arm()
            for action, name in events:
                path = os.path.join(self.root, name)
                dirty.add(os.path.dirname(path))
                if action in (1, 5):  # FILE_ACTION_ADDED / RENAMED_NEW_NAME
                    added.add(path)
        return None

    def close(self):
        if self.handle is not None:
            try:
                win32file.CancelIo(self.handle)
                win32file.GetOverlappedResult(self.handle, self.io, True)
            except pywintypes.error:
                pass  # ERROR_OPERATION_ABORTED is expected during shutdown.
            finally:
                self.handle.Close()
                self.handle = None


def watch(root):
    if win32file is None:
        return None
    try:
        if win32file.GetDriveType(os.path.splitdrive(root)[0] + os.sep) != win32file.DRIVE_FIXED:
            return None
        return Changes(root)
    except (OSError, pywintypes.error, AttributeError):
        return None
