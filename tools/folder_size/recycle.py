"""Send one confirmed item to the Windows Recycle Bin. Never retry as a delete."""
import os
import stat
from pathlib import Path

from scan import is_link


def target_identity(root, path, folder):
    """Reject stale rows, redirected paths and anything outside the displayed tree."""
    base, target = Path(root), Path(path)
    if not target.is_absolute() or base == target or base not in target.parents:
        raise ValueError("只能移除当前统计目录内的项目。")
    if any(part.casefold() == "$recycle.bin" for part in target.parts):
        raise ValueError("不能对回收站本身或其中的项目执行此操作。")
    if target.resolve(strict=True) != base.resolve(strict=True) / target.relative_to(base):
        raise ValueError("路径已被重定向，请重新统计。")
    info = target.lstat()
    if is_link(info) or not (stat.S_ISDIR if folder else stat.S_ISREG)(info.st_mode):
        raise ValueError("项目类型已改变或是链接，请重新统计。")
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size


def recycle(root, path, folder, identity):
    if target_identity(root, path, folder) != identity:
        raise ValueError("项目在确认期间已改变，请重新统计。")
    # Import lazily so scanning still works on installations without pywin32.
    try:
        import pythoncom
        import win32file
        import winerror
        from win32com.server.exception import COMException
        from win32com.server.policy import DesignatedWrapPolicy
        from win32com.shell import shell, shellcon
    except ImportError as exc:
        raise RuntimeError("回收站功能需要 pywin32，当前环境不可用。") from exc

    if win32file.GetDriveType(Path(path).anchor) == win32file.DRIVE_REMOTE:
        raise ValueError("网络位置不支持本机回收站，已停止操作。")

    class RecycleGuard(DesignatedWrapPolicy):
        _com_interfaces_ = [shell.IID_IFileOperationProgressSink]
        _public_methods_ = ["PreDeleteItem", "PostDeleteItem", "StartOperations",
                            "FinishOperations", "UpdateProgress", "ResetTimer",
                            "PauseTimer", "ResumeTimer"]
        refused = False
        received = False

        def __init__(self):
            self._wrap_(self)

        def PreDeleteItem(self, flags, item):
            self.refused = True
            if not flags & shellcon.TSF_DELETE_RECYCLE_IF_POSSIBLE:
                raise COMException(scode=winerror.E_ABORT)
            actual = item.GetDisplayName(shellcon.SIGDN_FILESYSPATH)
            if Path(actual) != Path(path) or target_identity(root, path, folder) != identity:
                raise COMException(scode=winerror.E_ABORT)
            self.refused = False

        def PostDeleteItem(self, flags, item, result, destination):
            self.received = 0 <= result < 0x80000000 and destination is not None

        def StartOperations(self, *args):
            pass

        FinishOperations = UpdateProgress = ResetTimer = PauseTimer = ResumeTimer = StartOperations

    guard = RecycleGuard()
    try:
        operation = pythoncom.CoCreateInstance(shell.CLSID_FileOperation, None,
                                               pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IFileOperation)
        # FOFX_RECYCLEONDELETE is absent from some pywin32 versions.
        recycle_on_delete = 0x00080000
        operation.SetOperationFlags(recycle_on_delete | shellcon.FOF_NO_CONNECTED_ELEMENTS |
                                    shellcon.FOF_NOERRORUI | shellcon.FOFX_EARLYFAILURE |
                                    shellcon.FOF_SILENT)
        source = shell.SHCreateItemFromParsingName(path, None, shell.IID_IShellItem)
        sink = pythoncom.WrapObject(guard, shell.IID_IFileOperationProgressSink)
        operation.DeleteItem(source, sink)
        operation.PerformOperations()
        aborted = operation.GetAnyOperationsAborted()
    except pythoncom.com_error as exc:
        reason = "系统未允许安全回收该项目。" if guard.refused else exc.strerror
        raise RuntimeError(reason or "Windows 回收站不可用。") from exc
    if aborted or not guard.received or os.path.lexists(path):
        raise RuntimeError("未能确认项目已进入回收站，请检查原位置和回收站。")
