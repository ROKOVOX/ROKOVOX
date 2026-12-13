"""Windows per-user process ownership, independent of install folder/version.

Kernel mutex ownership disappears on exit/crash. No file/PID marker, account
data, API credentials or stale-lock cleanup. Entry points acquire before startup.
"""
from __future__ import annotations
import ctypes
from contextlib import contextmanager
from ctypes import wintypes as w
from functools import lru_cache
import os

APPLICATION_KEY = 'Sub2Voice.SingleInstance'
_app_owns_instance = False
ALREADY_RUNNING = ('ROKOVOX уже запущен.\n\nЗакройте другое окно программы, '
                   'прежде чем запускать новую копию, в том числе из другой папки.')
GUARD_FAILED = ('Не удалось установить защиту от второго экземпляра ROKOVOX.\n\n'
                'Запуск остановлен. Закройте другие копии программы и повторите попытку.')


@lru_cache(maxsize=1)
def _api():
    k=ctypes.WinDLL('kernel32',use_last_error=True)
    a=ctypes.WinDLL('advapi32',use_last_error=True)
    for lib,name,args,result in [
        (k,'GetCurrentProcess',[],w.HANDLE),
        (k,'CloseHandle',[w.HANDLE],w.BOOL),
        (k,'CreateMutexW',[ctypes.c_void_p,w.BOOL,w.LPCWSTR],w.HANDLE),
        (k,'WaitForSingleObject',[w.HANDLE,w.DWORD],w.DWORD),
        (k,'ReleaseMutex',[w.HANDLE],w.BOOL),
        (k,'LocalFree',[ctypes.c_void_p],ctypes.c_void_p),
        (a,'OpenProcessToken',[w.HANDLE,w.DWORD,ctypes.POINTER(w.HANDLE)],w.BOOL),
        (a,'GetTokenInformation',[w.HANDLE,ctypes.c_uint,ctypes.c_void_p,w.DWORD,ctypes.POINTER(w.DWORD)],w.BOOL),
        (a,'ConvertSidToStringSidW',[ctypes.c_void_p,ctypes.POINTER(w.LPWSTR)],w.BOOL),
    ]:
        fn=getattr(lib,name);fn.argtypes=args;fn.restype=result
    return k,a


def user_sid():
    k,a=_api();token=w.HANDLE()
    if not a.OpenProcessToken(k.GetCurrentProcess(),0x0008,ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        size=w.DWORD()
        a.GetTokenInformation(token,1,None,0,ctypes.byref(size))
        if not size.value:raise ctypes.WinError(ctypes.get_last_error())
        buffer=ctypes.create_string_buffer(size.value)
        if not a.GetTokenInformation(token,1,buffer,size,ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        # TOKEN_USER starts with SID_AND_ATTRIBUTES; the first field is PSID.
        sid=ctypes.cast(buffer,ctypes.POINTER(ctypes.c_void_p))[0]
        text=w.LPWSTR()
        if not a.ConvertSidToStringSidW(sid,ctypes.byref(text)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:return text.value
        finally:k.LocalFree(ctypes.cast(text,ctypes.c_void_p))
    finally:k.CloseHandle(token)


class WindowsInstanceGuard:
    def __init__(self, *, application_key=APPLICATION_KEY):
        # application_key is injectable only by direct offline tests. There is
        # no CLI/env/config switch to change the production namespace.
        self.name='Global\\'+application_key+'.'+user_sid()
        self._handle=None
        self.abandoned=False

    def acquire(self):
        if self._handle is not None:return True
        k,_=_api();handle=k.CreateMutexW(None,False,self.name)
        if not handle:raise ctypes.WinError(ctypes.get_last_error())
        result=k.WaitForSingleObject(handle,0)
        if result in (0,0x80):  # WAIT_OBJECT_0 / WAIT_ABANDONED
            self._handle=handle;self.abandoned=result==0x80
            return True
        error=ctypes.get_last_error()
        k.CloseHandle(handle)
        if result==0x102:return False  # WAIT_TIMEOUT: another owner
        raise ctypes.WinError(error)

    def close(self):
        handle,self._handle=self._handle,None
        if handle is None:return
        k,_=_api()
        try:
            if not k.ReleaseMutex(handle):raise ctypes.WinError(ctypes.get_last_error())
        finally:k.CloseHandle(handle)


def show_message(text):
    # A rejected launch needs neither QApplication nor user data initialization.
    u=ctypes.WinDLL('user32',use_last_error=True)
    u.MessageBoxW.argtypes=[w.HWND,w.LPCWSTR,w.LPCWSTR,w.UINT]
    u.MessageBoxW.restype=ctypes.c_int
    u.MessageBoxW(None,text,'ROKOVOX',0x40|0x10000)


@contextmanager
def exclusive_operation():
    """Offline maintenance shares the same mutex as every application version."""
    if os.name != 'nt':
        raise OSError('Windows instance lock is required')
    guard = WindowsInstanceGuard()
    if not guard.acquire():
        raise BlockingIOError('ROKOVOX уже запущен. Закройте приложение.')
    try:
        yield
    finally:
        guard.close()


@contextmanager
def profile_operation():
    """Share the application lock for standalone profile maintenance on Windows."""
    if _app_owns_instance or os.name != 'nt':
        yield
    else:
        with exclusive_operation():
            yield


def launch(start):
    global _app_owns_instance
    if os.name!='nt':return start()  # Only Windows is covered by this guard.
    guard=None
    try:
        guard=WindowsInstanceGuard()
        acquired=guard.acquire()
    except OSError:
        show_message(GUARD_FAILED)
        return 1  # Never continue unguarded after a Windows protection failure.
    if not acquired:
        show_message(ALREADY_RUNNING)
        return 2
    _app_owns_instance = True
    try:return start()
    finally:
        _app_owns_instance = False
        guard.close()
