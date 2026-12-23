"""生成/刷新桌面快捷方式「羽墨季语音」。

两个坑，绕开方式如下：
1. 手写 lnk 缺少 ShellItemIDList 时 Windows 双击无反应 -> 必须用 Windows 原生 COM 生成。
2. 桌面上的旧 lnk 可能被进程独占，os.remove / COM Save 覆盖都会 Access Denied
   -> 先在临时路径生成，再用 CreateFileW(独占) 原地覆写。
"""
import ctypes
import os
import tempfile
from ctypes import wintypes

import win32com.client

PROJ = r"E:\Woekbuddy mulu\模型\vocies-live"
DESKTOP = r"C:\Users\Dell\Desktop"

TARGET = os.path.join(PROJ, "启动羽墨季.bat")
ICON = os.path.join(PROJ, "羽墨季星球.ico")
OUT = os.path.join(DESKTOP, "羽墨季语音.lnk")

GENERIC_WRITE = 0x40000000
GENERIC_READ = 0x80000000
OPEN_EXISTING = 3
CREATE_ALWAYS = 2


def fix_bat(path):
    """bat 必须是 GBK + CRLF：UTF-8 中文乱码，LF 会让 cmd 把中文行截断成乱码命令。"""
    raw = open(path, "rb").read()
    changed = []
    try:
        raw.decode("gbk")
    except UnicodeDecodeError:
        raw = raw.decode("utf-8")
        changed.append("utf-8->gbk")
        raw = raw.encode("gbk")
    crlf = raw.count(b"\r\n")
    if crlf != raw.count(b"\n"):
        changed.append("lf->crlf")
    raw = raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    if changed:
        open(path, "wb").write(raw)
    return changed or "无需改动"


def build_lnk(out_path):
    shell = win32com.client.Dispatch("WScript.Shell")
    sc = shell.CreateShortcut(out_path)
    sc.TargetPath = TARGET
    sc.WorkingDirectory = PROJ
    sc.IconLocation = ICON + ",0"
    sc.Description = "羽墨季 · 实时语音助手 一键启动"
    sc.WindowStyle = 7  # 最小化：控制台不弹脸
    sc.Save()


def _bind_kernel32():
    """64 位下必须显式声明 HANDLE 类型，否则句柄被截断成 32 位 -> WriteFile 报 6。"""
    k = ctypes.windll.kernel32
    k.CreateFileW.restype = wintypes.HANDLE
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                              wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                              wintypes.HANDLE]
    k.WriteFile.restype = wintypes.BOOL
    k.WriteFile.argtypes = [wintypes.HANDLE, wintypes.LPCVOID, wintypes.DWORD,
                            ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    k.SetEndOfFile.restype = wintypes.BOOL
    k.SetEndOfFile.argtypes = [wintypes.HANDLE]
    k.CloseHandle.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    return k


def overwrite_inplace(path, data):
    """用独占 CreateFileW 覆写被占用的文件（Python open() 的共享模式会被拒）。"""
    k = _bind_kernel32()
    h = k.CreateFileW(path, GENERIC_WRITE, 0, None, OPEN_EXISTING, 0x80, None)
    if not h or h == ctypes.c_void_p(-1).value:
        raise OSError("CreateFileW 失败: %s" % k.GetLastError())
    try:
        written = wintypes.DWORD(0)
        buf = ctypes.create_string_buffer(data)
        if not k.WriteFile(h, buf, len(data), ctypes.byref(written), None):
            raise OSError("WriteFile 失败: %s" % k.GetLastError())
        k.SetEndOfFile(h)
        return written.value
    finally:
        k.CloseHandle(h)


def main():
    print("bat 转 GBK:", fix_bat(TARGET))

    tmp = os.path.join(tempfile.gettempdir(), "_ymj.lnk")
    if os.path.exists(tmp):
        os.remove(tmp)
    build_lnk(tmp)
    data = open(tmp, "rb").read()
    print("临时生成:", len(data), "bytes")

    try:
        build_lnk(OUT)
        print("直接保存成功")
    except Exception as e:
        print("直接保存失败(%s) -> 原地覆写" % str(e).strip().splitlines()[0][:40])
        overwrite_inplace(OUT, data)

    print("桌面快捷方式:", os.path.getsize(OUT), "bytes")
    os.remove(tmp)


if __name__ == "__main__":
    main()
