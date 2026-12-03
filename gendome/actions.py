"""Экономия энергии, пока нет света: режим питания Windows, яркость мониторов, закрытие программ, свои команды.

apply() — свет пропал, restore() — свет дали. Что было «до», лежит в data/actions.json,
поэтому вернуть всё назад можно и после перезапуска полоски.
Ни одна функция отсюда не бросает исключений и не держит вызывающего дольше нескольких секунд.
"""
from __future__ import annotations

import base64
import ctypes
import json
import logging
import os
import subprocess
import sys
import threading
import time
import uuid
from ctypes import wintypes
from pathlib import Path

from . import events

log = logging.getLogger(__name__)

SAVER = "961cc777-2547-4f9d-8174-7d86181b8a7a"    # наложение «Наилучшая энергоэффективность»
BALANCED = "00000000-0000-0000-0000-000000000000"  # «Сбалансированный» (рекомендуемый)
MODE_NAMES = {SAVER: "экономия энергии", BALANCED: "сбалансированный",
              "ded574b5-45a0-4f42-8737-46345c09c238": "макс. производительность",
              "3af9b8d9-7c97-431d-ad78-34a8bfea439f": "повышенная производительность"}
PROTECTED = {"explorer.exe", "python.exe", "pythonw.exe"}   # эти программы не закрываем никогда
BRIGHT_WAIT = 5.0                 # столько ждём яркость; не успела — доделается в фоне
PS_TIMEOUT = 4.0                  # один вызов PowerShell (WMI ноутбучной панели)
WMI_RECHECK = 3600                # панели нет — час не спрашиваем заново (PowerShell стартует ~1 с)
NO_WINDOW = 0x08000000            # CREATE_NO_WINDOW
WM_CLOSE = 0x0010

_lock = threading.RLock()         # файл состояния
_bright_lock = threading.Lock()   # яркость меняет один поток за раз
_api_cache: dict = {}
_wmi_skip_until = 0.0


def _state_file() -> Path:
    return events.DATA / "actions.json"


# ---------------------------------------------------------------- состояние «до»
def _load() -> dict:
    try:
        st = json.loads(_state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(st, dict):
        return {}
    if not isinstance(st.get("bright"), dict):
        st.pop("bright", None)
    if not isinstance(st.get("mode"), str):
        st.pop("mode", None)
    return st


def _edit(fn) -> None:
    """Прочитать состояние, изменить, записать; пустое — файл удаляется."""
    with _lock:
        st = _load()
        fn(st)
        if not st.get("bright"):
            st.pop("bright", None)
        path = _state_file()
        if "mode" in st or "bright" in st:
            st.setdefault("t", round(time.time()))
            events.write_atomic(path, json.dumps(st, ensure_ascii=False, indent=1))
        else:
            try:
                path.unlink()
            except FileNotFoundError:
                pass


def _timed(fn, timeout: float, *args):
    """Выполнить в отдельном потоке и ждать не дольше timeout (TimeoutError — поток доработает сам)."""
    box: dict = {}

    def run() -> None:
        try:
            box["r"] = fn(*args)
        except Exception as e:  # noqa: BLE001
            box["e"] = e

    t = threading.Thread(target=run, daemon=True, name="gendome-actions")
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise TimeoutError
    if "e" in box:
        raise box["e"]
    return box.get("r")


# ---------------------------------------------------------------- Win32
class _GUID(ctypes.Structure):
    _fields_ = [("b", ctypes.c_ubyte * 16)]


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]


class _PHYSICAL_MONITOR(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("handle", wintypes.HANDLE), ("name", wintypes.WCHAR * 128)]


_MONITORENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HANDLE,
                                      ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def _proto(dll, name: str, restype, *argtypes):
    f = getattr(dll, name)
    f.restype, f.argtypes = restype, list(argtypes)
    return f


def _api(name: str):
    """Свои экземпляры DLL с прописанными типами (общие ctypes.windll не трогаем — ими пользуются другие модули)."""
    with _lock:
        if name in _api_cache:
            return _api_cache[name]
        D, B, H = wintypes.DWORD, wintypes.BOOL, wintypes.HANDLE
        PD = ctypes.POINTER(D)
        ns: dict = {}
        if name == "powrprof":
            dll = ctypes.WinDLL("powrprof")
            ns["get"] = _proto(dll, "PowerGetEffectiveOverlayScheme", D, ctypes.POINTER(_GUID))
            ns["set"] = _proto(dll, "PowerSetActiveOverlayScheme", D, ctypes.POINTER(_GUID))
            try:                                       # что задано ползунком (действовать может и другое)
                ns["actual"] = _proto(dll, "PowerGetActualOverlayScheme", D, ctypes.POINTER(_GUID))
            except AttributeError:
                ns["actual"] = ns["get"]
        elif name == "monitors":
            u = ctypes.WinDLL("user32", use_last_error=True)
            x = ctypes.WinDLL("dxva2", use_last_error=True)
            ns["enum"] = _proto(u, "EnumDisplayMonitors", B, H, ctypes.POINTER(wintypes.RECT),
                                _MONITORENUMPROC, wintypes.LPARAM)
            ns["info"] = _proto(u, "GetMonitorInfoW", B, H, ctypes.POINTER(_MONITORINFOEXW))
            ns["count"] = _proto(x, "GetNumberOfPhysicalMonitorsFromHMONITOR", B, H, PD)
            ns["phys"] = _proto(x, "GetPhysicalMonitorsFromHMONITOR", B, H, D, ctypes.POINTER(_PHYSICAL_MONITOR))
            ns["get"] = _proto(x, "GetMonitorBrightness", B, H, PD, PD, PD)
            ns["set"] = _proto(x, "SetMonitorBrightness", B, H, D)
            ns["free"] = _proto(x, "DestroyPhysicalMonitors", B, D, ctypes.POINTER(_PHYSICAL_MONITOR))
        elif name == "windows":
            u = ctypes.WinDLL("user32", use_last_error=True)
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            ns["enum"] = _proto(u, "EnumWindows", B, _WNDENUMPROC, wintypes.LPARAM)
            ns["visible"] = _proto(u, "IsWindowVisible", B, wintypes.HWND)
            ns["pid"] = _proto(u, "GetWindowThreadProcessId", D, wintypes.HWND, PD)
            ns["post"] = _proto(u, "PostMessageW", B, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
            ns["open"] = _proto(k, "OpenProcess", H, D, B, D)
            ns["image"] = _proto(k, "QueryFullProcessImageNameW", B, H, D, wintypes.LPWSTR, PD)
            ns["close"] = _proto(k, "CloseHandle", B, H)
        else:
            raise KeyError(name)
        _api_cache[name] = ns
        return ns


# ---------------------------------------------------------------- режим питания
def _mode_get(actual: bool = False) -> str | None:
    """Режим питания: действующий сейчас или (actual) заданный — его и меняет _mode_set.

    Они расходятся, когда выбрана схема питания не «Сбалансированная»: режим задан, но Windows его не применяет.
    """
    try:
        g = _GUID()
        if _api("powrprof")["actual" if actual else "get"](ctypes.byref(g)) != 0:
            return None
        return str(uuid.UUID(bytes_le=bytes(g.b)))
    except (OSError, AttributeError, ValueError):      # старая Windows — функций нет
        return None


def _mode_set(guid: str) -> bool:
    try:
        g = _GUID()
        g.b[:] = uuid.UUID(guid).bytes_le
        return _api("powrprof")["set"](ctypes.byref(g)) == 0
    except (OSError, AttributeError, ValueError):
        return False


def power_mode() -> str | None:
    """Действующий режим питания (GUID наложения); None — в этой Windows его нет."""
    try:
        return _mode_get()
    except Exception:  # noqa: BLE001
        return None


def _mode_name(guid: str) -> str:
    return MODE_NAMES.get(guid, guid)


def _saver_on() -> list[str]:
    cur = _mode_get(True)
    if cur is None:
        return ["Режим питания: Windows не даёт им управлять"]
    if cur == SAVER:
        return ["Режим питания: экономия уже включена"]
    kept = "mode" in _load()
    if not kept:                                       # «до» пишем раньше, чем меняем
        _edit(lambda st: st.__setitem__("mode", cur))
    done = _mode_set(SAVER)
    if done and _mode_get() == SAVER:
        return ["Режим питания: включена экономия энергии"]
    if done and _mode_get(True) == SAVER:              # задан, но не действует; restore вернёт прежний
        return ["Режим питания: экономия задана, но Windows её не применяет (схема питания не «Сбалансированная»)"]
    if not kept:
        _edit(lambda st: st.pop("mode", None))
    return ["Режим питания: переключить не удалось"]


def _saver_off() -> list[str]:
    prev = _load().get("mode")
    if prev is None:
        return []
    cur = _mode_get(True)
    if cur is None:
        return ["Режим питания: вернуть не удалось — Windows не отвечает"]   # состояние оставляем
    if cur != SAVER:                                   # за время без света режим сменили руками
        _edit(lambda st: st.pop("mode", None))
        return ["Режим питания: его меняли вручную, оставлен как есть"]
    if _mode_set(prev):
        _edit(lambda st: st.pop("mode", None))
        return [f"Режим питания: возвращён ({_mode_name(prev)})"]
    return ["Режим питания: вернуть не удалось"]


# ---------------------------------------------------------------- яркость: DDC/CI
def _ddc_each(fn) -> None:
    """fn(ключ, дескриптор, основной?) для каждого физического монитора."""
    a = _api("monitors")
    hmons: list = []

    @_MONITORENUMPROC
    def cb(hmon, _hdc, _rect, _lp):
        hmons.append(hmon)
        return True

    a["enum"](None, None, cb, 0)
    for hmon in hmons:
        mi = _MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(mi)
        if not a["info"](hmon, ctypes.byref(mi)):
            continue
        primary = bool(mi.dwFlags & 1)                 # MONITORINFOF_PRIMARY
        n = wintypes.DWORD(0)
        if not a["count"](hmon, ctypes.byref(n)) or not n.value:
            continue
        arr = (_PHYSICAL_MONITOR * n.value)()
        if not a["phys"](hmon, n.value, arr):
            continue
        try:
            for i in range(n.value):
                fn(f"ddc:{mi.szDevice}:{i}", arr[i].handle, primary)
        finally:
            a["free"](n.value, arr)


def _ddc_read(handle) -> tuple[int, int, int] | None:
    """(минимум, сейчас, максимум) в единицах монитора; None — монитор не отвечает по DDC/CI."""
    a = _api("monitors")
    lo, cur, hi = wintypes.DWORD(), wintypes.DWORD(), wintypes.DWORD()
    for _ in range(2):                                 # DDC иногда промахивается с первого раза
        if a["get"](handle, ctypes.byref(lo), ctypes.byref(cur), ctypes.byref(hi)) and hi.value > lo.value:
            return lo.value, cur.value, hi.value
    return None


def _to_pct(lo: int, cur: int, hi: int) -> int:
    return max(0, min(100, round((cur - lo) * 100 / (hi - lo))))


def _to_raw(lo: int, pct: int, hi: int) -> int:
    return lo + round(max(0, min(100, pct)) * (hi - lo) / 100)


def _ddc_scan() -> list[dict]:
    """Мониторы, которые отвечают по DDC/CI: ключ, процент, сырые значения."""
    out: list[dict] = []

    def one(key, handle, primary):
        r = _ddc_read(handle)
        if r:
            out.append({"key": key, "pct": _to_pct(*r), "lo": r[0], "cur": r[1], "hi": r[2], "primary": primary})

    try:
        _ddc_each(one)
    except (OSError, AttributeError) as e:
        log.warning("ddc scan: %s", e)
    return out


def _ddc_get() -> dict[str, int]:
    return {m["key"]: m["pct"] for m in _ddc_scan()}


def _ddc_set(values: dict[str, int]) -> set[str]:
    """Поставить яркость (в процентах) по ключам; возвращает ключи, где получилось."""
    ok: set[str] = set()
    a = _api("monitors")

    def one(key, handle, _primary):
        if key not in values:
            return
        r = _ddc_read(handle)
        if r and a["set"](handle, _to_raw(r[0], int(values[key]), r[2])):
            ok.add(key)

    try:
        _ddc_each(one)
    except (OSError, AttributeError) as e:
        log.warning("ddc set: %s", e)
    return ok


# ---------------------------------------------------------------- яркость: панель ноутбука (WMI)
def _ps(script: str) -> str | None:
    """Скрытый PowerShell с ограничением по времени; None — не запустился, не успел или вернул ошибку."""
    exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    code = "$ProgressPreference='SilentlyContinue';[Console]::OutputEncoding=[Text.Encoding]::UTF8;" + script
    enc = base64.b64encode(code.encode("utf-16-le")).decode("ascii")
    try:
        r = subprocess.run([str(exe), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-EncodedCommand", enc],
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           timeout=PS_TIMEOUT, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("powershell: %s", e)
        return None
    if r.returncode != 0:
        return None
    return r.stdout.decode("utf-8", errors="replace")


def _wmi_get() -> dict[str, int]:
    global _wmi_skip_until
    if time.monotonic() < _wmi_skip_until:
        return {}
    out = _ps("Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness -ErrorAction SilentlyContinue"
              " | ForEach-Object { \"$($_.CurrentBrightness)|$($_.InstanceName)\" }")
    if out is None:
        return {}
    res: dict[str, int] = {}
    for line in out.splitlines():
        val, _, name = line.strip().partition("|")
        if name and val.isdigit():
            res["wmi:" + name] = max(0, min(100, int(val)))
    if not res:                                        # настольный ПК: панели нет — не спрашивать каждый раз
        _wmi_skip_until = time.monotonic() + WMI_RECHECK
    return res


def _wmi_set(values: dict[str, int]) -> set[str]:
    if not values:
        return set()
    names = list(values)
    parts = ["$m = @(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods"
             " -ErrorAction SilentlyContinue)"]
    for i, key in enumerate(names):
        name = key[4:].replace("'", "''")
        pct = max(0, min(100, int(values[key])))
        parts.append(f"$x = $m | Where-Object {{ $_.InstanceName -eq '{name}' }} | Select-Object -First 1;"
                     f" if ($x) {{ try {{ Invoke-CimMethod -InputObject $x -MethodName WmiSetBrightness"
                     f" -Arguments @{{Timeout=[uint32]1;Brightness=[byte]{pct}}} -ErrorAction Stop | Out-Null;"
                     f" 'OK|{i}' }} catch {{ 'ERR|{i}' }} }}")
    out = _ps("\n".join(parts)) or ""
    ok: set[str] = set()
    for line in out.splitlines():
        tag, _, idx = line.strip().partition("|")
        if tag == "OK" and idx.isdigit() and int(idx) < len(names):
            ok.add(names[int(idx)])
    return ok


def _bright_get() -> dict[str, int]:
    """Яркость всех управляемых экранов в процентах: «ddc:…» — внешние мониторы, «wmi:…» — панель ноутбука."""
    return {**_ddc_get(), **_wmi_get()}


def _bright_set(values: dict[str, int]) -> set[str]:
    ddc = {k: v for k, v in values.items() if k.startswith("ddc:")}
    wmi = {k: v for k, v in values.items() if k.startswith("wmi:")}
    ok: set[str] = set()
    if ddc:
        ok |= _ddc_set(ddc)
    if wmi:
        ok |= _wmi_set(wmi)
    return ok


def _brightness_now() -> int | None:
    for m in sorted(_ddc_scan(), key=lambda m: not m["primary"]):
        return m["pct"]
    for v in _wmi_get().values():
        return v
    return None


def brightness() -> int | None:
    """Яркость основного монитора в процентах (он не управляется — первого, который управляется).

    None — ни один экран не даёт управлять яркостью (или не ответил вовремя).
    """
    try:
        return _timed(_brightness_now, BRIGHT_WAIT)
    except Exception:  # noqa: BLE001
        return None


def _screens(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} экран"
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return f"{n} экрана"
    return f"{n} экранов"


def _bright_down(target: int) -> list[str]:
    with _bright_lock:
        now = _bright_get()
        if not now:
            return ["Яркость: мониторы не дают ей управлять (нет DDC/CI)"]
        want = {k: target for k, v in now.items() if v > target}      # ярче не делаем никогда
        if not want:
            return [f"Яркость: уже не выше {target} %"]
        saved = _load().get("bright") or {}
        new = {k: now[k] for k in want if k not in saved}             # уже сохранённое «до» не затираем
        if new:
            _edit(lambda st: st.setdefault("bright", {}).update(new))
        ok = _bright_set(want)
        bad = [k for k in want if k not in ok]
        drop = [k for k in bad if k in new]
        if drop:
            _edit(lambda st: [st.get("bright", {}).pop(k, None) for k in drop])
        lines = []
        if ok:
            lines.append(f"Яркость: {_screens(len(ok))} → {target} %")
        if bad:
            lines.append(f"Яркость: не удалось убавить — {_screens(len(bad))}")
        return lines


def _bright_back() -> list[str]:
    with _bright_lock:
        saved = {}
        for k, v in (_load().get("bright") or {}).items():
            try:
                saved[k] = max(0, min(100, int(v)))
            except (TypeError, ValueError):
                pass
        if not saved:
            _edit(lambda st: st.pop("bright", None))
            return []
        now = _bright_get()
        todo = {k: v for k, v in saved.items() if k in now and now[k] != v}
        ok = _bright_set(todo) if todo else set()
        same = [k for k in saved if k in now and now[k] == saved[k]]
        gone = [k for k in saved if k not in now]                     # монитор выключен или отключён
        bad = {k: saved[k] for k in todo if k not in ok}

        def keep(st: dict) -> None:                                   # не получилось — оставляем на следующий раз
            st["bright"] = dict(bad)

        _edit(keep)
        lines = []
        if ok or same:
            lines.append(f"Яркость: возвращена — {_screens(len(ok) + len(same))}")
        if bad:
            lines.append(f"Яркость: не удалось вернуть — {_screens(len(bad))}")
        if gone:
            lines.append(f"Яркость: {_screens(len(gone))} сейчас не на связи, пропущено")
        return lines


# ---------------------------------------------------------------- закрытие программ
def _close_names(text: str) -> list[str]:
    """Имена из настройки: «blender, obs64.exe» → ['blender.exe', 'obs64.exe'] без запрещённых."""
    own = os.path.basename(sys.executable or "").lower()
    out: list[str] = []
    for part in str(text or "").replace(";", ",").split(","):
        name = os.path.basename(part.strip().strip('"\'').strip().replace("/", "\\")).lower()
        if not name:
            continue
        if not name.endswith(".exe"):
            name += ".exe"
        if name in PROTECTED or name == own or name in out:
            continue
        out.append(name)
    return out


def _windows() -> list[tuple[int, int]]:
    """Видимые окна верхнего уровня: (окно, процесс)."""
    a = _api("windows")
    found: list[tuple[int, int]] = []

    @_WNDENUMPROC
    def cb(hwnd, _lp):
        if a["visible"](hwnd):
            pid = wintypes.DWORD(0)
            a["pid"](hwnd, ctypes.byref(pid))
            if pid.value:
                found.append((hwnd, pid.value))
        return True

    a["enum"](cb, 0)
    return found


def _exe_name(pid: int) -> str:
    a = _api("windows")
    h = a["open"](0x1000, False, pid)                  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = wintypes.DWORD(len(buf))
        if not a["image"](h, 0, buf, ctypes.byref(n)):
            return ""
        return os.path.basename(buf.value).lower()
    finally:
        a["close"](h)


def _close(text: str) -> list[str]:
    """Вежливо закрыть окна программ (WM_CLOSE): программа сама решает, спросить ли про сохранение."""
    names = _close_names(text)
    if not names:
        return []
    a = _api("windows")
    me = os.getpid()
    exe: dict[int, str] = {}
    sent = dict.fromkeys(names, 0)
    refused = dict.fromkeys(names, 0)
    for hwnd, pid in _windows():
        if pid == me:
            continue
        if pid not in exe:
            exe[pid] = _exe_name(pid)
        name = exe[pid]
        if name not in sent:
            continue
        if a["post"](hwnd, WM_CLOSE, 0, 0):
            sent[name] += 1
        else:                                          # окно программы с правами администратора
            refused[name] += 1
    lines = []
    for name in names:
        if sent[name]:
            lines.append(f"Закрытие: {name} — попросили закрыться (окон: {sent[name]})")
        elif refused[name]:
            lines.append(f"Закрытие: {name} — не принимает просьбу (запущена от администратора?)")
        else:
            lines.append(f"Закрытие: {name} — открытых окон нет")
    return lines


# ---------------------------------------------------------------- свои команды
def _run(cmd: str, what: str) -> list[str]:
    cmd = str(cmd or "").strip()
    if not cmd:
        return []
    try:
        subprocess.Popen(cmd, shell=True, creationflags=NO_WINDOW, cwd=str(Path.home()),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:  # noqa: BLE001
        return [f"Команда «{what}»: не запустилась — {e}"]
    return [f"Команда «{what}»: запущена"]


# ---------------------------------------------------------------- вход
def _step(lines: list[str], title: str, fn, *args, timeout: float | None = None) -> None:
    """Одно действие: ошибка или задержка в нём не мешает остальным."""
    try:
        lines += (_timed(fn, timeout, *args) if timeout else fn(*args)) or []
    except TimeoutError:
        lines.append(f"{title}: не успели за {timeout:g} с, доделывается в фоне")
    except Exception as e:  # noqa: BLE001
        log.warning("actions: %s: %s", title, e)
        lines.append(f"{title}: ошибка — {e}")


def _percent(s) -> int:
    try:
        return max(0, min(100, int(getattr(s, "act_brightness", 0) or 0)))
    except (TypeError, ValueError):
        return 0


def apply(s) -> list[str]:
    """Свет пропал: выполнить включённые действия. Возвращает строки для журнала."""
    lines: list[str] = []
    try:
        _step(lines, "Команда «свет пропал»", _run, getattr(s, "act_cmd_off", ""), "свет пропал")
        _step(lines, "Закрытие программ", _close, getattr(s, "act_close", ""))
        if getattr(s, "act_power_saver", False):
            _step(lines, "Режим питания", _saver_on)
        target = _percent(s)
        if target:
            _step(lines, "Яркость", _bright_down, target, timeout=BRIGHT_WAIT)
    except Exception as e:  # noqa: BLE001
        log.exception("actions.apply")
        lines.append(f"Действия при пропаже света: ошибка — {e}")
    return lines


def restore(s) -> list[str]:
    """Свет дали: вернуть режим питания и яркость, как были до apply(), и выполнить свою команду."""
    lines: list[str] = []
    try:
        st = _load()
        if "mode" in st:
            _step(lines, "Режим питания", _saver_off)
        if st.get("bright"):
            _step(lines, "Яркость", _bright_back, timeout=BRIGHT_WAIT)
        if st and "mode" not in st and not st.get("bright"):          # в файле нет ничего полезного
            _step(lines, "Состояние", _edit, lambda x: None)
        _step(lines, "Команда «свет дали»", _run, getattr(s, "act_cmd_on", ""), "свет дали")
    except Exception as e:  # noqa: BLE001
        log.exception("actions.restore")
        lines.append(f"Действия при возврате света: ошибка — {e}")
    return lines
