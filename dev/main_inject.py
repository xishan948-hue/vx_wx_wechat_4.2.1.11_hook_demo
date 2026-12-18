# -*- coding: utf-8 -*-
"""
main_inject.py - main_inject.cpp 的 Python 移植版

通过 ctypes 调用 Win32 API 完成远程 DLL 注入/卸载。
仅在 Windows 上运行，且 Python 解释器位数需与目标进程一致（同为 x64 或同为 x86）。
"""

import ctypes
import ntpath
import sys
import time
from ctypes import wintypes
from pathlib import Path

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
PROCESS_ALL_ACCESS = 0x1F0FFF
MEM_COMMIT = 0x1000
MEM_RESERVE = 0x2000
MEM_RELEASE = 0x8000
PAGE_READWRITE = 0x04
TH32CS_SNAPPROCESS = 0x00000002
TH32CS_SNAPMODULE = 0x00000008
TH32CS_SNAPMODULE32 = 0x00000010
INFINITE = 0xFFFFFFFF
MB_OK = 0x00000000
VK_CONTROL = 0x11
MAX_PATH = 260

INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
SIZE_T = ctypes.c_size_t

WECHAT_PROCESS_NAME = "WeChat.exe"   # 原 C++ 中的宏，main 里实际没有用到
INJECT_PROCESS_NAME = "Weixin.exe"   # 原 C++ main() 中查找的进程名

# 打包后 DLL 可能被放到的相对位置（相对于解包目录 / exe 所在目录）
_DLL_RELATIVE_PATHS = (
    ("wxhook.dll",),
    ("siatic", "wxhook.dll"),
    ("dev", "siatic", "wxhook.dll"),
)

# ---------------------------------------------------------------------------
# 结构体
# ---------------------------------------------------------------------------
class PROCESSENTRY32A(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", ctypes.c_char * MAX_PATH),
    ]


class MODULEENTRY32A(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("th32ModuleID", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("GlblcntUsage", wintypes.DWORD),
        ("ProccntUsage", wintypes.DWORD),
        ("modBaseAddr", ctypes.c_void_p),
        ("modBaseSize", wintypes.DWORD),
        ("hModule", wintypes.HMODULE),
        ("szModule", ctypes.c_char * 256),
        ("szExePath", ctypes.c_char * MAX_PATH),
    ]


# ---------------------------------------------------------------------------
# Win32 API 原型（不声明 argtypes/restype 时指针在 64 位下会被截断）
# ---------------------------------------------------------------------------
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE

kernel32.VirtualAllocEx.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, SIZE_T, wintypes.DWORD, wintypes.DWORD
]
kernel32.VirtualAllocEx.restype = ctypes.c_void_p

kernel32.VirtualFreeEx.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, SIZE_T, wintypes.DWORD
]
kernel32.VirtualFreeEx.restype = wintypes.BOOL

kernel32.WriteProcessMemory.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, SIZE_T,
    ctypes.POINTER(SIZE_T)
]
kernel32.WriteProcessMemory.restype = wintypes.BOOL

kernel32.ReadProcessMemory.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, SIZE_T,
    ctypes.POINTER(SIZE_T)
]
kernel32.ReadProcessMemory.restype = wintypes.BOOL

kernel32.GetModuleHandleA.argtypes = [wintypes.LPCSTR]
kernel32.GetModuleHandleA.restype = wintypes.HMODULE

kernel32.GetProcAddress.argtypes = [wintypes.HMODULE, wintypes.LPCSTR]
kernel32.GetProcAddress.restype = ctypes.c_void_p

kernel32.CreateRemoteThread.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, SIZE_T, ctypes.c_void_p,
    ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)
]
kernel32.CreateRemoteThread.restype = wintypes.HANDLE

kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.WaitForSingleObject.restype = wintypes.DWORD

kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL

kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE

kernel32.Process32First.argtypes = [
    wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32A)
]
kernel32.Process32First.restype = wintypes.BOOL

kernel32.Process32Next.argtypes = [
    wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32A)
]
kernel32.Process32Next.restype = wintypes.BOOL

kernel32.Module32First.argtypes = [
    wintypes.HANDLE, ctypes.POINTER(MODULEENTRY32A)
]
kernel32.Module32First.restype = wintypes.BOOL

kernel32.Module32Next.argtypes = [
    wintypes.HANDLE, ctypes.POINTER(MODULEENTRY32A)
]
kernel32.Module32Next.restype = wintypes.BOOL

kernel32.LoadLibraryA.argtypes = [wintypes.LPCSTR]
kernel32.LoadLibraryA.restype = wintypes.HMODULE

kernel32.LoadLibraryW.argtypes = [wintypes.LPCWSTR]
kernel32.LoadLibraryW.restype = wintypes.HMODULE

kernel32.FreeLibrary.argtypes = [wintypes.HMODULE]
kernel32.FreeLibrary.restype = wintypes.BOOL

user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short

user32.MessageBoxW.argtypes = [
    wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT
]
user32.MessageBoxW.restype = ctypes.c_int


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------
def _message_box(text, title="错误"):
    """对应 C++ 中的 MessageBox(NULL, text, title, MB_OK)。"""
    user32.MessageBoxW(None, text, title, MB_OK)


def _last_error_text():
    err = ctypes.get_last_error()
    try:
        return "[WinError {}] {}".format(err, ctypes.FormatError(err))
    except Exception:
        return "[WinError {}]".format(err)


def _to_ansi(value):
    """把 str/bytes 转成窄字符（ANSI，即 xxxA 系列 API 使用的编码）。"""
    if isinstance(value, bytes):
        return value
    return value.encode("mbcs")


def _print_pointer(name, value):
    print("{}: 0x{:X}".format(name, value or 0))


def _get_dll_search_dirs():
    """返回可能存放 wxhook.dll 的目录，按优先级排列。

    打包后优先查 PyInstaller 等的解包目录 sys._MEIPASS，其次查 exe 所在目录
    （onedir 的 _internal 子目录也一并查找）；未打包时查本文件所在目录及其
    上级项目目录。
    """
    if getattr(sys, "frozen", False):
        dirs = []
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            dirs.append(Path(meipass).resolve())
        exe_dir = Path(sys.executable).resolve().parent
        dirs.extend((exe_dir, exe_dir / "_internal"))
        return dirs
    script_dir = Path(__file__).resolve().parent
    return [script_dir, script_dir.parent]


def get_dll_path():
    """在当前程序的目录下查找 wxhook.dll。

    找到返回 DLL 路径（str），找不到返回空字符串 ""。
    """
    for base_dir in _get_dll_search_dirs():
        for relative_path in _DLL_RELATIVE_PATHS:
            candidate = base_dir.joinpath(*relative_path)
            if candidate.is_file():
                return str(candidate)
    return ""


# 保持模块级 DLL_PATH 可用；运行时是否找到 DLL 由 get_dll_path() 实时判断。
DLL_PATH = get_dll_path()


# ---------------------------------------------------------------------------
# 原始 C++ 中的各个函数
# ---------------------------------------------------------------------------
def process_name_find_PID(processName):
    """按进程名查找 PID，找不到返回 0。"""
    target = _to_ansi(processName)
    print("正在寻找进程：", target.decode("mbcs", "replace"))

    hSnapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not hSnapshot or hSnapshot == INVALID_HANDLE_VALUE:
        print("没有找到对应的pid（快照失败）", _last_error_text())
        return 0

    try:
        pe = PROCESSENTRY32A()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32A)

        # 注意：原 C++ 直接调用 Process32Next 而漏掉了 Process32First，
        # 这里补上，否则枚举不到任何进程。
        if not kernel32.Process32First(hSnapshot, ctypes.byref(pe)):
            print("没有找到对应的pid（枚举进程失败）", _last_error_text())
            return 0

        while True:
            if pe.szExeFile == target:
                return pe.th32ProcessID
            if not kernel32.Process32Next(hSnapshot, ctypes.byref(pe)):
                break
        return 0
    finally:
        kernel32.CloseHandle(hSnapshot)

def find_process_by_name(process_name):
    # 用python代码实现按进程名查找PID的功能
    import psutil
    for proc in psutil.process_iter(['pid', 'name']):
        if proc.info['name'] == process_name:
            return proc.info['pid']
    return 0


def inject_dll(PID, dll_path) -> bool:
    """向 PID 注入 dll_path 指定的 DLL，成功返回 True。"""
    path = _to_ansi(dll_path)
    path_with_null = path + b"\x00"

    # 第二步，打开微信进程，获取句柄
    h_process = kernel32.OpenProcess(PROCESS_ALL_ACCESS, False, PID)
    if not h_process:
        print("没有找到对应的pid（打开进程失败）", _last_error_text())
        _message_box("没有找到对应的pid（打开进程失败）", "错误")
        return False

    dll_memory = None
    thread_created = False
    try:
        # 第三步，在微信进程里申请内存
        dll_memory = kernel32.VirtualAllocEx(
            h_process, None, len(path_with_null),
            MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE
        )
        if not dll_memory:
            print("在微信进程里申请内存失败", _last_error_text())
            _message_box("在微信进程里申请内存失败", "错误")
            return False

        # 第四步，写入 DLL 路径
        buffer = ctypes.create_string_buffer(path)
        written = SIZE_T()
        success = kernel32.WriteProcessMemory(
            h_process, dll_memory, ctypes.cast(buffer, ctypes.c_void_p),
            len(path_with_null), ctypes.byref(written)
        )
        if not success:
            print("写入DLL路径到申请的内存里失败", _last_error_text())
            _message_box("写入DLL路径到申请的内存里失败", "错误")
            return False

        # 第五步，获取 kernel32.dll 里 LoadLibraryA 的地址
        k_32 = kernel32.GetModuleHandleA(b"kernel32.dll")
        if not k_32:
            print("获取kernel32.dll的句柄失败", _last_error_text())
            _message_box("获取kernel32.dll的句柄失败", "错误")
            return False

        load_lib = kernel32.GetProcAddress(k_32, b"LoadLibraryA")
        if not load_lib:
            print("获取LoadLibraryA函数的地址失败", _last_error_text())
            _message_box("获取LoadLibraryA函数的地址失败", "错误")
            return False

        # 第六步，创建远程线程执行 LoadLibraryA(dll_path)
        dll_thread = kernel32.CreateRemoteThread(
            h_process, None, 0, load_lib, dll_memory, 0, None
        )
        if not dll_thread:
            print("在微信进程里创建远程线程失败", _last_error_text())
            _message_box("在微信进程里创建远程线程失败", "错误")
            return False

        thread_created = True
        print("pid:", PID)
        print("dll_path:", path.decode("mbcs", "replace"))
        _print_pointer("h_process", h_process)
        _print_pointer("dll_memory", dll_memory)
        _print_pointer("dll_thread", dll_thread)
        print("注入成功")

        # 清理线程句柄
        kernel32.CloseHandle(dll_thread)
        return True
    finally:
        # 与原 C++ 一致：注入成功后远程路径内存不释放（线程可能仍在使用），
        # 仅在失败路径释放。
        if dll_memory and not thread_created:
            kernel32.VirtualFreeEx(h_process, dll_memory, 0, MEM_RELEASE)
        kernel32.CloseHandle(h_process)
    return False


def _find_remote_module_base(pid, module_name):
    """在目标进程模块列表中按模块名查找基地址（HMODULE）。"""
    target = ntpath.basename(_to_ansi(module_name)).lower()
    hSnapshot = kernel32.CreateToolhelp32Snapshot(
        TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32, pid
    )
    if not hSnapshot or hSnapshot == INVALID_HANDLE_VALUE:
        print("获取模块快照失败", _last_error_text())
        return None

    try:
        me = MODULEENTRY32A()
        me.dwSize = ctypes.sizeof(MODULEENTRY32A)
        if not kernel32.Module32First(hSnapshot, ctypes.byref(me)):
            print("枚举模块失败", _last_error_text())
            return None

        while True:
            if me.szModule.lower() == target:
                return me.hModule or me.modBaseAddr
            if not kernel32.Module32Next(hSnapshot, ctypes.byref(me)):
                break
        return None
    finally:
        kernel32.CloseHandle(hSnapshot)


def UnloadRemoteDll(pid, dllName):
    """卸载目标进程中已加载的 DLL，成功返回 True。"""
    hModule = _find_remote_module_base(pid, dllName)
    if not hModule:
        print("目标进程中未找到该 DLL。")
        return False

    hProcess = kernel32.OpenProcess(PROCESS_ALL_ACCESS, False, pid)
    if not hProcess:
        print("打开进程失败。", _last_error_text())
        return False

    try:
        pFreeLibrary = kernel32.GetProcAddress(
            kernel32.GetModuleHandleA(b"kernel32.dll"), b"FreeLibrary"
        )
        if not pFreeLibrary:
            print("获取 FreeLibrary 地址失败。", _last_error_text())
            return False

        # 原 C++ 把 pid 当成了 FreeLibrary 的参数（模块句柄），这是错误的；
        # 这里传入真正找到的模块基地址。
        hThread = kernel32.CreateRemoteThread(
            hProcess, None, 0, pFreeLibrary, hModule, 0, None
        )
        if not hThread:
            print("创建卸载线程失败。", _last_error_text())
            return False

        try:
            kernel32.WaitForSingleObject(hThread, INFINITE)
        finally:
            kernel32.CloseHandle(hThread)

        print("DLL 卸载指令已发送。")
        return True
    finally:
        kernel32.CloseHandle(hProcess)


def getWeixinBaseAdd():
    """在当前进程加载 read_write_Dll.dll 并调用导出函数 getWeixinAddStr2。"""
    weixinBase = kernel32.LoadLibraryW(
        r"E:\c_demo\read_write_Dll\x64\Release\read_write_Dll.dll"
    )
    if not weixinBase:
        print("加载 DLL 失败", _last_error_text())
        _message_box("加载 DLL 失败", "错误")
        return

    try:
        fn_addr = kernel32.GetProcAddress(weixinBase, b"getWeixinAddStr2")
        if not fn_addr:
            print("获取函数地址失败")
            _message_box("获取函数地址失败", "错误")
            return

        # const char* (__cdecl*)(void)
        getWeixinAddressFn = ctypes.CFUNCTYPE(ctypes.c_char_p)(fn_addr)
        weixinAddStr = getWeixinAddressFn()
        weixinAddStr = (weixinAddStr or b"").decode("mbcs", "replace")

        print("weixinAddStr:", weixinAddStr)
    finally:
        kernel32.FreeLibrary(weixinBase)


def getWeChatWinAdd():
    """在当前进程加载 WeChatWin.dll，返回原 C++ 中 DWORD 形式的句柄。"""
    wechatWin = kernel32.LoadLibraryA(b"WeChatWin.dll")
    if not wechatWin:
        print("加载 WeChatWin.dll 失败", _last_error_text())
        return 0
    # 原函数返回 (DWORD)wechatWin，在 x64 下会截断高 32 位。
    return wechatWin & 0xFFFFFFFF


def HandleData(value):
    """对应 C++ 的 HandleData 回调。"""
    if isinstance(value, bytes):
        value = value.decode("mbcs", "replace")
    print("Received data:", value)


def write_memory(pid, address, buffer, size):
    """向目标进程写内存，成功返回 True。"""
    if isinstance(buffer, str):
        buffer = _to_ansi(buffer)
    data = bytes(buffer)[:size]

    hProcess = kernel32.OpenProcess(PROCESS_ALL_ACCESS, False, pid)
    if not hProcess:
        print("打开进程失败。", _last_error_text())
        return False

    try:
        if not data:
            return True
        buf = ctypes.create_string_buffer(data)
        written = SIZE_T()
        if not kernel32.WriteProcessMemory(
            hProcess, address, ctypes.cast(buf, ctypes.c_void_p),
            len(data), ctypes.byref(written)
        ):
            print("写入内存失败。", _last_error_text())
            return False
        return True
    finally:
        kernel32.CloseHandle(hProcess)


def read_memory(pid, address, size):
    """读取目标进程内存，成功返回 bytes，失败返回 None。"""
    hProcess = kernel32.OpenProcess(PROCESS_ALL_ACCESS, False, pid)
    if not hProcess:
        print("打开进程失败。", _last_error_text())
        return None

    try:
        buf = ctypes.create_string_buffer(max(size, 1))
        read = SIZE_T()
        if not kernel32.ReadProcessMemory(
            hProcess, address, ctypes.cast(buf, ctypes.c_void_p),
            size, ctypes.byref(read)
        ):
            print("读取内存失败。", _last_error_text())
            return None
        return buf.raw[:size]
    finally:
        kernel32.CloseHandle(hProcess)


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main_inject_wx() -> bool:
    dll_path = get_dll_path()
    if not dll_path:
        print("未找到 dll请确认已将其与程序一起打包")
        _message_box("未找到 相关DLL，请确认已将其与程序一起打包", "错误")
        return False

    weChatPid = process_name_find_PID(INJECT_PROCESS_NAME)
    # weChatPid = find_process_by_name(INJECT_PROCESS_NAME)
    if weChatPid == 0:
        print("没有找到对应的pid")
        _message_box("没有找到对应的pid", "错误")
        return False

    return inject_dll(weChatPid, dll_path)

    # try:
    #     while True:
    #         # 检查用户是否按下了 Ctrl+C
    #         ctrl_down = user32.GetAsyncKeyState(VK_CONTROL) & 0x8000
    #         c_down = user32.GetAsyncKeyState(ord("C")) & 0x8000
    #         if ctrl_down and c_down:
    #             if UnloadRemoteDll(weChatPid, DLL_PATH):
    #                 _message_box("卸载成功", "成功")
    #             break
    #         time.sleep(0.05)
    # except KeyboardInterrupt:
    #     # 在控制台中按 Ctrl+C 通常触发 KeyboardInterrupt，而不是走到上面的
    #     # GetAsyncKeyState 分支；这里同样执行卸载，保持原代码的预期行为。
    #     if UnloadRemoteDll(weChatPid, DLL_PATH):
    #         _message_box("卸载成功", "成功")
    #     print("\n已退出。")

    # return 0


if __name__ == "__main__":
    # sys.exit(main())
    main_inject_wx()
