"""O(1) filesystem change watcher for hub roster directories (agents_dir, teams_dir)."""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import queue
import select
import struct
import sys
import threading
import weakref
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TypeVar

_IN_MODIFY = 0x00000002
_IN_ATTRIB = 0x00000004
_IN_CLOSE_WRITE = 0x00000008
_IN_MOVED_FROM = 0x00000040
_IN_MOVED_TO = 0x00000080
_IN_CREATE = 0x00000100
_IN_DELETE = 0x00000200
_IN_DELETE_SELF = 0x00000400
_IN_MOVE_SELF = 0x00000800
_IN_IGNORED = 0x00008000
_IN_DROP_MASK = _IN_IGNORED | _IN_DELETE_SELF | _IN_MOVE_SELF
_IN_EVENT_HEADER = struct.Struct("iIII")
_IN_WATCH_MASK = (
    _IN_MODIFY
    | _IN_ATTRIB
    | _IN_CLOSE_WRITE
    | _IN_MOVED_FROM
    | _IN_MOVED_TO
    | _IN_CREATE
    | _IN_DELETE
    | _IN_DELETE_SELF
    | _IN_MOVE_SELF
)
_MAX_KQUEUE_FDS = 512
_WIN_NOTIFY_MASK = 0x0000015F
_WAIT_OBJECT_0 = 0x00000000
_WAIT_TIMEOUT = 0x00000102
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_T = TypeVar("_T")
_WIN_IRP_LOCK = threading.Lock()
_WIN_IRP_QUEUE: queue.SimpleQueue[tuple[Callable[[], object], threading.Event, list[object], list[BaseException]]] = (
    queue.SimpleQueue()
)
_WIN_IRP_THREAD: threading.Thread | None = None


def _win32_irp_worker() -> None:
    while True:
        fn, done, out, err = _WIN_IRP_QUEUE.get()
        try:
            out.append(fn())
        except BaseException as exc:
            err.append(exc)
        finally:
            done.set()


def _run_win32_irp(fn: Callable[[], _T]) -> _T:
    global _WIN_IRP_THREAD
    with _WIN_IRP_LOCK:
        if _WIN_IRP_THREAD is None or not _WIN_IRP_THREAD.is_alive():
            _WIN_IRP_THREAD = threading.Thread(
                target=_win32_irp_worker,
                name="herdr-roster-watch-irp",
                daemon=True,
            )
            _WIN_IRP_THREAD.start()
    done = threading.Event()
    out: list[object] = []
    err: list[BaseException] = []
    _WIN_IRP_QUEUE.put((fn, done, out, err))
    if not done.wait(timeout=5.0):
        raise OSError("Timed out waiting for Win32 roster watch IRP worker")
    if err:
        raise err[0]
    return out[0]  # type: ignore[return-value]


def _load_inotify_libc() -> AnyLibc | None:
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        if not hasattr(libc, "inotify_init1") or not hasattr(libc, "inotify_add_watch"):
            name = ctypes.util.find_library("c")
            if not name:
                return None
            libc = ctypes.CDLL(name, use_errno=True)
        if not hasattr(libc, "inotify_init1") or not hasattr(libc, "inotify_add_watch"):
            return None
        libc.inotify_init1.argtypes = [ctypes.c_int]
        libc.inotify_init1.restype = ctypes.c_int
        libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        libc.inotify_add_watch.restype = ctypes.c_int
        libc.inotify_rm_watch.argtypes = [ctypes.c_int, ctypes.c_int]
        libc.inotify_rm_watch.restype = ctypes.c_int
        return libc
    except OSError:
        return None


def _load_win32_kernel32() -> AnyLibc | None:
    win_dll = getattr(ctypes, "WinDLL", None)
    if win_dll is None:
        return None
    try:
        k32 = win_dll("kernel32", use_last_error=True)
        k32.FindFirstChangeNotificationW.argtypes = [ctypes.c_wchar_p, ctypes.c_int, ctypes.c_uint32]
        k32.FindFirstChangeNotificationW.restype = ctypes.c_void_p
        k32.FindNextChangeNotification.argtypes = [ctypes.c_void_p]
        k32.FindNextChangeNotification.restype = ctypes.c_int
        k32.FindCloseChangeNotification.argtypes = [ctypes.c_void_p]
        k32.FindCloseChangeNotification.restype = ctypes.c_int
        k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        k32.WaitForSingleObject.restype = ctypes.c_uint32
        return k32
    except (AttributeError, OSError):
        return None


AnyLibc = object


def _dir_identity(path: Path) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (int(st.st_dev), int(st.st_ino))


def _cleanup_fds(state: dict[str, object]) -> None:
    kq = state.get("kq")
    state["kq"] = None
    watched_fds = state.get("watched_fds")
    if isinstance(watched_fds, dict):
        for fd, _ in list(watched_fds.values()):
            try:
                os.close(fd)
            except OSError:
                pass
        watched_fds.clear()
    if kq is not None and hasattr(kq, "close"):
        try:
            kq.close()
        except OSError:
            pass
    ifd = state.get("ifd")
    state["ifd"] = None
    if isinstance(ifd, int) and ifd >= 0:
        try:
            os.close(ifd)
        except OSError:
            pass
    watches = state.get("inotify_watches")
    if isinstance(watches, dict):
        watches.clear()
    buf = state.get("inotify_buf")
    if isinstance(buf, bytearray):
        buf.clear()
    k32 = state.get("k32")
    win_watches = state.get("win_watches")
    if isinstance(win_watches, dict):
        for entry in list(win_watches.values()):
            handle = entry[0] if isinstance(entry, tuple) else entry
            if k32 is not None and handle is not None:
                try:
                    k32.FindCloseChangeNotification(handle)  # type: ignore[attr-defined]
                except OSError:
                    pass
        win_watches.clear()


class RosterWatcher:
    """Detect roster directory/file edits in O(1) without stat()ing every file on 304."""

    def __init__(self, dirs: Iterable[Path | str | None]) -> None:
        unique_dirs: list[Path] = []
        seen: set[Path] = set()
        for raw in dirs:
            if raw is None:
                continue
            p = Path(raw).expanduser()
            if p not in seen:
                seen.add(p)
                unique_dirs.append(p)
        self._dirs = tuple(unique_dirs)
        self._missing_dirs: set[Path] = set()
        self._armed = False
        self._closed = False
        self._fallback = False
        self._backend = "fallback"
        self._state: dict[str, object] = {
            "kq": None,
            "watched_fds": {},
            "ifd": None,
            "inotify_watches": {},
            "inotify_buf": bytearray(),
            "k32": None,
            "win_watches": {},
        }
        self._libc: object | None = None

        if not self._dirs:
            self._backend = "none"
            self._armed = True
        elif hasattr(select, "kqueue"):
            try:
                self._state["kq"] = select.kqueue()
                self._backend = "kqueue"
            except OSError:
                self._fallback = True
        elif sys.platform.startswith("linux"):
            libc = _load_inotify_libc()
            if libc is not None:
                flags = getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
                ifd = libc.inotify_init1(flags)  # type: ignore[attr-defined]
                if ifd >= 0:
                    self._libc = libc
                    self._state["ifd"] = int(ifd)
                    self._backend = "inotify"
                else:
                    self._fallback = True
            else:
                self._fallback = True
        elif sys.platform == "win32":
            k32 = _load_win32_kernel32()
            if k32 is not None:
                self._libc = k32
                self._state["k32"] = k32
                self._backend = "win32"
            else:
                self._fallback = True
        else:
            self._fallback = True

        self._finalizer = weakref.finalize(self, _cleanup_fds, self._state)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._finalizer.alive:
            self._finalizer()

    def _enter_fallback(self) -> None:
        _cleanup_fds(self._state)
        self._backend = "fallback"
        self._fallback = True

    def has_changes(self) -> bool:
        if self._closed:
            return False
        if self._backend == "none":
            return False
        if self._fallback or not self._armed:
            return True
        if self._missing_dirs and any(os.path.isdir(d) for d in self._missing_dirs):
            return True

        if self._backend == "kqueue":
            kq = self._state["kq"]
            assert isinstance(kq, select.kqueue)
            try:
                events = kq.control(None, 64, 0)
            except OSError:
                self._enter_fallback()
                return True
            return bool(events)

        if self._backend == "inotify":
            return self._poll_inotify()

        if self._backend == "win32":
            return self._poll_win32()

        return True

    def _poll_inotify(self) -> bool:
        ifd = self._state["ifd"]
        watches = self._state["inotify_watches"]
        buf = self._state["inotify_buf"]
        assert isinstance(ifd, int)
        assert isinstance(watches, dict)
        assert isinstance(buf, bytearray)
        changed = False
        while True:
            try:
                chunk = os.read(ifd, 4096)
            except BlockingIOError:
                break
            except OSError:
                self._enter_fallback()
                return True
            if not chunk:
                break
            changed = True
            buf.extend(chunk)
        dropped_wds: set[int] = set()
        off = 0
        hdr_size = _IN_EVENT_HEADER.size
        while off + hdr_size <= len(buf):
            wd, mask, _cookie, name_len = _IN_EVENT_HEADER.unpack_from(buf, off)
            ev_end = off + hdr_size + name_len
            if ev_end > len(buf):
                break
            if mask & _IN_DROP_MASK:
                dropped_wds.add(int(wd))
            off = ev_end
        if off > 0:
            del buf[:off]
        if dropped_wds:
            for path, entry in list(watches.items()):
                w_id = entry[0] if isinstance(entry, tuple) else entry
                if int(w_id) in dropped_wds:
                    watches.pop(path, None)
                    self._armed = False
        return changed

    def _poll_win32(self) -> bool:
        k32 = self._libc
        win_watches = self._state["win_watches"]
        assert k32 is not None
        assert isinstance(win_watches, dict)
        changed = False
        for path, entry in list(win_watches.items()):
            handle, prev_id = entry if isinstance(entry, tuple) else (entry, None)
            rc = int(k32.WaitForSingleObject(handle, 0))  # type: ignore[attr-defined]
            if rc == _WAIT_TIMEOUT:
                if _dir_identity(path) != prev_id:
                    k32.FindCloseChangeNotification(handle)  # type: ignore[attr-defined]
                    win_watches.pop(path, None)
                    self._armed = False
                    changed = True
                continue
            changed = True
            if rc != _WAIT_OBJECT_0 or not os.path.isdir(path) or _dir_identity(path) != prev_id:
                k32.FindCloseChangeNotification(handle)  # type: ignore[attr-defined]
                win_watches.pop(path, None)
                self._armed = False
                continue

            def _drain(h: object = handle) -> bool:
                drained = 0
                while drained < 64:
                    drained += 1
                    if not int(k32.FindNextChangeNotification(h)):  # type: ignore[attr-defined]
                        return False
                    if int(k32.WaitForSingleObject(h, 0)) != _WAIT_OBJECT_0:  # type: ignore[attr-defined]
                        return True
                return True

            try:
                ok = _run_win32_irp(_drain)
            except OSError:
                ok = False
            if not ok:
                k32.FindCloseChangeNotification(handle)  # type: ignore[attr-defined]
                win_watches.pop(path, None)
                self._armed = False
        return changed

    def sync(self, file_sigs: dict[Path, tuple[int, ...]]) -> None:
        if self._closed or self._backend == "none" or self._fallback:
            return

        existing_dirs = [d for d in self._dirs if os.path.isdir(d)]
        self._missing_dirs = {d for d in self._dirs if d not in existing_dirs}

        if self._backend == "kqueue":
            self._sync_kqueue(existing_dirs, file_sigs)
        elif self._backend == "inotify":
            self._sync_inotify(existing_dirs)
        elif self._backend == "win32":
            self._sync_win32(existing_dirs)
        self._armed = True

    def _sync_kqueue(
        self,
        existing_dirs: list[Path],
        file_sigs: dict[Path, tuple[int, ...]],
    ) -> None:
        kq = self._state["kq"]
        watched_fds = self._state["watched_fds"]
        assert isinstance(kq, select.kqueue)
        assert isinstance(watched_fds, dict)

        desired: dict[Path, tuple[int, int] | None] = {d: _dir_identity(d) for d in existing_dirs}
        for path, sig in file_sigs.items():
            desired[path] = (int(sig[0]), int(sig[1])) if len(sig) >= 2 else None

        if len(desired) > _MAX_KQUEUE_FDS:
            self._enter_fallback()
            return

        for path in list(watched_fds.keys()):
            fd, prev_id = watched_fds[path]
            if path not in desired or desired[path] != prev_id:
                try:
                    os.close(fd)
                except OSError:
                    pass
                del watched_fds[path]

        open_flags = getattr(os, "O_EVTONLY", os.O_RDONLY) | getattr(os, "O_CLOEXEC", 0)
        ev_flags = select.KQ_EV_ADD | select.KQ_EV_CLEAR
        fflags = (
            select.KQ_NOTE_WRITE
            | select.KQ_NOTE_DELETE
            | select.KQ_NOTE_RENAME
            | select.KQ_NOTE_EXTEND
            | select.KQ_NOTE_ATTRIB
        )
        new_events: list[select.kevent] = []
        for path, dev_ino in desired.items():
            if path in watched_fds:
                continue
            try:
                fd = os.open(path, open_flags)
            except OSError:
                continue
            watched_fds[path] = (fd, dev_ino)
            new_events.append(
                select.kevent(
                    fd,
                    filter=select.KQ_FILTER_VNODE,
                    flags=ev_flags,
                    fflags=fflags,
                )
            )
        if new_events:
            try:
                kq.control(new_events, 0, 0)
            except OSError:
                self._enter_fallback()

    def _sync_inotify(self, existing_dirs: list[Path]) -> None:
        ifd = self._state["ifd"]
        watches = self._state["inotify_watches"]
        libc = self._libc
        assert isinstance(ifd, int)
        assert isinstance(watches, dict)
        assert libc is not None

        desired_ids = {d: _dir_identity(d) for d in existing_dirs}
        for path in list(watches.keys()):
            entry = watches[path]
            prev_wd, prev_id = entry if isinstance(entry, tuple) else (entry, None)
            if path not in desired_ids or desired_ids[path] != prev_id:
                watches.pop(path, None)
                libc.inotify_rm_watch(ifd, prev_wd)  # type: ignore[attr-defined]
        for path in existing_dirs:
            dev_ino = desired_ids[path]
            if path in watches or dev_ino is None:
                continue
            wd = int(libc.inotify_add_watch(ifd, os.fsencode(path), _IN_WATCH_MASK))  # type: ignore[attr-defined]
            if wd < 0:
                self._enter_fallback()
                return
            watches[path] = (wd, dev_ino)

    def _sync_win32(self, existing_dirs: list[Path]) -> None:
        k32 = self._libc
        win_watches = self._state["win_watches"]
        assert k32 is not None
        assert isinstance(win_watches, dict)

        desired_ids = {d: _dir_identity(d) for d in existing_dirs}
        for path in list(win_watches.keys()):
            entry = win_watches[path]
            handle, prev_id = entry if isinstance(entry, tuple) else (entry, None)
            if path not in desired_ids or desired_ids[path] != prev_id:
                win_watches.pop(path, None)
                k32.FindCloseChangeNotification(handle)  # type: ignore[attr-defined]
        for path in existing_dirs:
            dev_ino = desired_ids[path]
            if path in win_watches or dev_ino is None:
                continue
            try:
                handle = _run_win32_irp(
                    lambda p=path: k32.FindFirstChangeNotificationW(os.fspath(p), 0, _WIN_NOTIFY_MASK)  # type: ignore[attr-defined,misc]
                )
            except OSError:
                handle = None
            if handle in (None, 0, _INVALID_HANDLE_VALUE):
                self._enter_fallback()
                return
            win_watches[path] = (handle, dev_ino)
