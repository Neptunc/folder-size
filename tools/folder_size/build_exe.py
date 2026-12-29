"""Build the portable Windows x64 GUI using this directory's virtual environment."""
from pathlib import Path
import os
import shutil
import struct
import subprocess
import sys
import sysconfig


def build_native(source, work):
    if sys.version_info[:2] != (3, 13) or sysconfig.get_config_var("Py_GIL_DISABLED"):
        raise SystemExit("高速模块需要标准版 64 位 CPython 3.13。")
    compiler = source / "scratch" / "toolchain" / "ziglang" / "zig.exe"
    if not compiler.exists():
        compiler = shutil.which("zig")
    if not compiler:
        raise SystemExit("未找到 Zig 编译器，请按 README 的构建步骤准备工具链。")
    env = dict(os.environ, TMP=str(work), TEMP=str(work),
               ZIG_LOCAL_CACHE_DIR=str(source / "scratch" / "ziglocal"),
               ZIG_GLOBAL_CACHE_DIR=str(source / "scratch" / "zigglobal"))
    base = Path(sys.base_prefix)
    output = source / ("_fastdir" + sysconfig.get_config_var("EXT_SUFFIX"))
    subprocess.run([compiler, "cc", "-shared", "-O3", "-DNDEBUG", "-I", base / "include",
                    source / "fastdir.c", base / "libs" / "python313.lib", "-o", output],
                   env=env, cwd=work, check=True)
    subprocess.run([sys.executable, "-B", "-c", "import _fastdir"], cwd=source, check=True)


if __name__ == "__main__":
    if sys.platform != "win32" or struct.calcsize("P") != 8:
        raise SystemExit("请在 64 位 Windows 上使用 64 位 Python 构建。")
    source = Path(__file__).resolve().parent
    work = source / "scratch" / "packaging"
    work.mkdir(parents=True, exist_ok=True)
    # Fail early instead of shipping a scanner without its optional recycling backend.
    import tkinter
    import win32file
    from win32com.shell import shell

    build_native(source, work)
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--onefile", "--windowed", "--noupx",
        "--noconfirm", "--name", "文件夹空间统计",
        "--specpath", str(work), "--workpath", str(work / "build"),
        "--distpath", str(source.parents[1]),
        "--icon", str(source / "folder.ico"),
        "--add-data", f"{source / 'folder.ico'}:.",
        "--hidden-import", "_fastdir",
        "--hidden-import", "win32com.shell.shell",
        "--hidden-import", "win32com.shell.shellcon",
        "--hidden-import", "win32com.server.util",
        "--hidden-import", "win32com.server.policy",
        "--hidden-import", "win32timezone",
        str(source / "app.py"),
    ], cwd=source, check=True)
