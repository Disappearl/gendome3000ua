"""Проверка gendome/actions.py. Настройки ПК не меняет: режим питания и яркость только читаются
(и ставятся в то же самое значение), логика apply/restore идёт на подставных функциях.

Запуск: .venv\\Scripts\\python.exe tools\\test_actions.py [папка для временных файлов]
"""
from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gendome import actions, events  # noqa: E402

WORK = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="gd_actions_"))
WORK.mkdir(parents=True, exist_ok=True)
REAL_DATA = events.DATA
events.DATA = WORK / "data"                     # в настоящую data/ ничего не пишем
shutil.rmtree(events.DATA, ignore_errors=True)
STATE = events.DATA / "actions.json"

FAILS: list[str] = []


def check(name: str, cond, extra: str = "") -> None:
    print(("PASS  " if cond else "FAIL  ") + name + (f"   [{extra}]" if extra else ""))
    if not cond:
        FAILS.append(name)


def S(**kw) -> SimpleNamespace:
    base = dict(act_power_saver=False, act_brightness=0, act_close="", act_cmd_off="", act_cmd_on="")
    return SimpleNamespace(**(base | kw))


class Fake:
    """Подставные режим питания и мониторы; записывает вызовы."""

    def __init__(self, mode=actions.BALANCED, bright=None):
        self.mode, self.bright = mode, dict(bright or {})
        self.calls: list = []
        self.fail_mode = self.raise_bright = self.no_effect = False
        self.fail_keys: set = set()

    def mode_get(self, actual=False):
        if self.no_effect and not actual:           # схема «Высокая производительность»: действует всегда «ноль»
            return actions.BALANCED
        return self.mode

    def mode_set(self, g):
        self.calls.append(("mode", g))
        if self.fail_mode:
            return False
        self.mode = g
        return True

    def bright_get(self):
        if self.raise_bright:
            raise RuntimeError("сломалось")
        return dict(self.bright)

    def bright_set(self, values):
        self.calls.append(("bright", dict(values)))
        ok = set()
        for k, v in values.items():
            if k in self.bright and k not in self.fail_keys:
                self.bright[k] = v
                ok.add(k)
        return ok

    def install(self):
        actions._mode_get, actions._mode_set = self.mode_get, self.mode_set
        actions._bright_get, actions._bright_set = self.bright_get, self.bright_set
        return self


REAL = (actions._mode_get, actions._mode_set, actions._bright_get, actions._bright_set)


def unpatch() -> None:
    actions._mode_get, actions._mode_set, actions._bright_get, actions._bright_set = REAL


def state() -> dict:
    return actions._load()


# ================================================================ 1. настоящее чтение
print("--- чтение с этого ПК")
mode = actions.power_mode()
print(f"power_mode() = {mode!r}  ({actions.MODE_NAMES.get(mode or '', '?')})")
actual = actions._mode_get(True)
print(f"заданный режим = {actual!r}  ({actions.MODE_NAMES.get(actual or '', '?')})")
t0 = time.time()
br = actions.brightness()
print(f"brightness() = {br!r}  за {time.time() - t0:.2f} с")
scan = actions._ddc_scan()
print(f"DDC/CI: {scan}")
t0 = time.time()
wmi = actions._wmi_get()
print(f"WMI: {wmi}  за {time.time() - t0:.2f} с")
check("power_mode() отвечает строкой GUID или None", mode is None or (isinstance(mode, str) and len(mode) == 36))
check("brightness() — None или 0..100", br is None or (isinstance(br, int) and 0 <= br <= 100))

# поставить то же самое значение — настройка не меняется
if actual is not None:                              # ставится именно «заданный» режим — его же и ставим
    ok = actions._mode_set(actual)
    check("режим питания: установка того же значения проходит",
          ok and actions._mode_get(True) == actual and actions.power_mode() == mode)
else:
    print("SKIP  режим питания: API недоступен")
exact = {m["key"]: m["pct"] for m in scan if actions._to_raw(m["lo"], m["pct"], m["hi"]) == m["cur"]}
if exact:
    ok = actions._ddc_set(exact)
    after = {m["key"]: m["cur"] for m in actions._ddc_scan()}
    check("DDC: установка той же яркости проходит", ok == set(exact), f"{ok}")
    check("DDC: яркость после этого прежняя", all(after.get(m["key"]) == m["cur"] for m in scan), f"{after}")
else:
    print("SKIP  DDC: нет мониторов с управлением яркостью — установку проверить не на чем")
if wmi:
    check("WMI: установка той же яркости проходит", actions._wmi_set(wmi) == set(wmi))
else:
    print("SKIP  WMI: панели ноутбука нет")
check("в настоящую data/ ничего не записано", not (REAL_DATA / "actions.json").exists()
      or (REAL_DATA / "actions.json").stat().st_mtime < time.time() - 60)

# ================================================================ 2. логика на подставных функциях
print("--- apply / restore")
A, B, W = "ddc:\\\\.\\DISPLAY1:0", "ddc:\\\\.\\DISPLAY2:0", "wmi:DISPLAY\\PANEL\\1_0"
HP = "ded574b5-45a0-4f42-8737-46345c09c238"

f = Fake(mode=HP, bright={A: 80, B: 20, W: 60}).install()
s = S(act_power_saver=True, act_brightness=30)
lines = actions.apply(s)
print("   ", lines)
check("apply: режим переключён на экономию", f.mode == actions.SAVER)
check("apply: яркие экраны убавлены, тусклый не тронут", f.bright == {A: 30, B: 20, W: 30}, str(f.bright))
check("apply: тусклому экрану ничего не посылали", all(B not in c[1] for c in f.calls if c[0] == "bright"))
check("apply: «до» записано", state().get("mode") == HP and state().get("bright") == {A: 80, W: 60}, str(state()))
check("apply: вернул строки", len(lines) == 2 and all(isinstance(x, str) for x in lines))

n = len(f.calls)
lines = actions.apply(s)
print("   ", lines)
check("apply повторно: «до» не затёрто", state().get("mode") == HP and state().get("bright") == {A: 80, W: 60})
check("apply повторно: лишних установок нет", len(f.calls) == n)

f.bright[A] = 55                                    # убавили руками до 55, новый apply опять убавит
actions.apply(s)
check("apply в третий раз: «до» всё ещё первое", state()["bright"][A] == 80 and f.bright[A] == 30)

f2 = Fake(mode=f.mode, bright=f.bright).install()   # «перезапуск полоски»: в памяти ничего, только файл
lines = actions.restore(s)
print("   ", lines)
check("restore после перезапуска: режим возвращён", f2.mode == HP)
check("restore: каждому экрану своя яркость", f2.bright == {A: 80, B: 20, W: 60}, str(f2.bright))
check("restore: файл состояния удалён", not STATE.exists())

n = len(f2.calls)
lines = actions.restore(s)
check("restore без состояния: ничего не делает", lines == [] and len(f2.calls) == n, str(lines))

print("--- особые случаи")
f = Fake(mode=actions.SAVER, bright={A: 10}).install()
lines = actions.apply(S(act_power_saver=True, act_brightness=30))
check("уже экономия и уже тускло: ничего не меняется и не сохраняется", f.calls == [] and not STATE.exists(), str(lines))

f = Fake(mode=HP, bright={A: 80}).install()
actions.apply(S())
check("всё выключено в настройках: ничего не делается", f.calls == [] and not STATE.exists())

f = Fake(mode=HP, bright={A: 80}).install()
actions.apply(S(act_power_saver=True, act_brightness=40))
f.mode = actions.BALANCED                           # режим сменили руками, пока света не было
lines = actions.restore(S())                        # действия в настройках уже выключены — вернуть всё равно надо
print("   ", lines)
check("restore: режим, изменённый вручную, не трогаем", f.mode == actions.BALANCED)
check("restore: яркость возвращена при выключенных настройках", f.bright == {A: 80} and not STATE.exists())

f = Fake(mode=HP, bright={A: 80}).install()
f.fail_mode = True
lines = actions.apply(S(act_power_saver=True, act_brightness=40))
print("   ", lines)
check("сбой режима: яркость всё равно убавлена", f.bright == {A: 40})
check("сбой режима: «до» для режима не оставлено", "mode" not in state() and state().get("bright") == {A: 80})
actions.restore(S())
check("после этого restore возвращает яркость", f.bright == {A: 80} and not STATE.exists())

f = Fake(mode=HP, bright={A: 80}).install()
f.no_effect = True                                  # как на этом ПК: режим задаётся, но не действует
lines = actions.apply(S(act_power_saver=True))
print("   ", lines)
check("режим не действует: задан, «до» сохранено, в строке сказано", f.mode == actions.SAVER
      and state().get("mode") == HP and "не применяет" in lines[0])
lines = actions.restore(S())
check("режим не действует: restore вернул заданный", f.mode == HP and not STATE.exists(), str(lines))

f = Fake(mode=HP, bright={A: 80}).install()
f.raise_bright = True
try:
    lines = actions.apply(S(act_power_saver=True, act_brightness=40))
    print("   ", lines)
    check("исключение в яркости: наружу не вышло, режим переключён", f.mode == actions.SAVER
          and any("ошибка" in x for x in lines))
    lines = actions.restore(S())
    check("restore после этого: режим возвращён", f.mode == HP and not STATE.exists(), str(lines))
except Exception as e:  # noqa: BLE001
    check(f"исключение в яркости: наружу не вышло ({e!r})", False)

f = Fake(mode=HP, bright={A: 80, B: 90}).install()
f.fail_keys = {B}
lines = actions.apply(S(act_brightness=50))
print("   ", lines)
check("экран не послушался: его «до» не сохранено", state().get("bright") == {A: 80}, str(state()))
f.fail_keys = {A}
lines = actions.restore(S())
print("   ", lines)
check("restore не удался: состояние осталось", STATE.exists() and state().get("bright") == {A: 80})
f.fail_keys = set()
actions.restore(S())
check("повторный restore: возвращено, файл удалён", f.bright[A] == 80 and not STATE.exists())

f = Fake(mode=HP, bright={A: 80, B: 70}).install()
actions.apply(S(act_brightness=50))
del f.bright[B]                                     # монитор выключили
lines = actions.restore(S())
print("   ", lines)
check("restore: отключённый монитор пропущен, файл удалён", f.bright == {A: 80} and not STATE.exists())

events.DATA.mkdir(parents=True, exist_ok=True)
STATE.write_text("{не json", encoding="utf-8")
f = Fake(mode=HP, bright={A: 80}).install()
check("испорченный файл состояния: restore ничего не делает", actions.restore(S()) == [] and f.calls == [])
actions.apply(S(act_brightness=50))
check("испорченный файл состояния: apply работает", state().get("bright") == {A: 80})
actions.restore(S())

for bad in ("abc", None, -5, 400):
    f = Fake(mode=HP, bright={A: 80}).install()
    try:
        actions.apply(S(act_brightness=bad))
        actions.restore(S())
        ok = f.bright[A] == 80
    except Exception:  # noqa: BLE001
        ok = False
    check(f"act_brightness={bad!r}: без исключений", ok)

try:                                                # объект вообще без нужных полей
    check("настройки без полей act_*: пусто", actions.apply(object()) == [] and actions.restore(object()) == [])
except Exception as e:  # noqa: BLE001
    check(f"настройки без полей act_* ({e!r})", False)

print("--- задержка")
f = Fake(mode=HP, bright={A: 80}).install()
slow_get = f.bright_get
actions._bright_get = lambda: (time.sleep(1.5), slow_get())[1]
old_wait, actions.BRIGHT_WAIT = actions.BRIGHT_WAIT, 0.3
t0 = time.time()
lines = actions.apply(S(act_power_saver=True, act_brightness=40))
took = time.time() - t0
print("   ", lines, f"{took:.2f} с")
check("медленный монитор: apply вернулся вовремя", took < 1.0 and any("не успели" in x for x in lines))
time.sleep(1.8)
check("медленный монитор: доделано в фоне", f.bright == {A: 40} and state().get("bright") == {A: 80})
actions.BRIGHT_WAIT = old_wait
actions._bright_get = slow_get
actions.restore(S())
check("и возвращено", f.bright == {A: 80} and f.mode == HP and not STATE.exists())

print("--- команды")
Fake().install()
m_off, m_on = WORK / "cmd_off.txt", WORK / "cmd_on.txt"
for m in (m_off, m_on):
    m.unlink(missing_ok=True)
lines = actions.apply(S(act_cmd_off=f'echo %CD%> "{m_off}"'))
lines += actions.restore(S(act_cmd_on=f'echo on> "{m_on}"'))
print("   ", lines)
for _ in range(50):
    if m_off.exists() and m_on.exists() and m_off.stat().st_size:
        break
    time.sleep(0.1)
check("команда «свет пропал» выполнена", m_off.exists())
check("команда «свет дали» выполнена (без сохранённого состояния)", m_on.exists())
cwd = m_off.read_text(errors="replace").strip() if m_off.exists() else ""
check("команды идут из домашней папки", cwd.lower() == str(Path.home()).lower(), cwd)
check("команды: состояние не создаётся", not STATE.exists())

print("--- закрытие программ")
names = actions._close_names(' Blender , "obs64.exe", , explorer.exe, PYTHON.exe, pythonw.exe; C:\\x\\Foo.EXE, blender.exe')
check("разбор имён и запрещённые программы", names == ["blender.exe", "obs64.exe", "foo.exe"], str(names))
check("свой процесс не трогаем", os.path.basename(sys.executable).lower() not in
      actions._close_names(os.path.basename(sys.executable)))
check("пустой список: ничего", actions._close("") == [] and actions._close(" , ") == [])

HELPER = r'''
import ctypes, sys, time
from ctypes import wintypes
u = ctypes.WinDLL("user32")
u.CreateWindowExW.restype = wintypes.HWND
u.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                              ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                              wintypes.HWND, wintypes.HANDLE, wintypes.HANDLE, ctypes.c_void_p]
u.IsWindow.argtypes = [wintypes.HWND]
u.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
u.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
# окно далеко за экраном, без кнопки на панели задач, фокус не забирает
hwnd = u.CreateWindowExW(0x80 | 0x08000000, "STATIC", "gd actions test", 0x80000000 | 0x10000000,
                         -12000, -12000, 120, 60, None, None, None, None)
if not hwnd:
    sys.exit(3)
print("ready", flush=True)
msg = wintypes.MSG()
end = time.time() + 60
while u.IsWindow(hwnd) and time.time() < end:
    while u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
        u.DispatchMessageW(ctypes.byref(msg))
    time.sleep(0.02)
sys.exit(0 if not u.IsWindow(hwnd) else 4)
'''
base = Path(sys.base_prefix)
box = WORK / "close_test"
box.mkdir(exist_ok=True)
(box / "win_helper.py").write_text(HELPER, encoding="utf-8")
for dll in base.glob("*.dll"):
    if not (box / dll.name).exists():
        shutil.copy2(dll, box / dll.name)
procs = {}
env = os.environ | {"PYTHONHOME": str(base), "PYTHONDONTWRITEBYTECODE": "1"}
env.pop("PYTHONPATH", None)
try:
    for exe in ("gd_close_test.exe", "gd_keep_test.exe"):
        if not (box / exe).exists():
            shutil.copy2(base / "python.exe", box / exe)
        procs[exe] = subprocess.Popen([str(box / exe), "-s", "-B", str(box / "win_helper.py")], stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, env=env,
                                      creationflags=actions.NO_WINDOW)
    ready = all(p.stdout.readline().strip() == b"ready" for p in procs.values())
    check("проверочные окна созданы", ready)
    if ready:
        pids = {p.pid for p in procs.values()}
        seen = {pid for _, pid in actions._windows() if pid in pids}
        check("окна за экраном видны перечислению", seen == pids)
        check("имя процесса определяется", actions._exe_name(procs["gd_close_test.exe"].pid) == "gd_close_test.exe")
        lines = actions.apply(S(act_close="GD_Close_Test, nothing_like_this_zz.exe, explorer.exe"))
        print("   ", lines)
        try:
            code = procs["gd_close_test.exe"].wait(5)
        except subprocess.TimeoutExpired:
            code = None
        check("программа закрылась сама после WM_CLOSE", code == 0, f"код {code}")
        time.sleep(0.3)
        check("программа с другим именем не тронута", procs["gd_keep_test.exe"].poll() is None)
        check("в строках: закрытая, отсутствующая, а explorer не упомянут",
              len(lines) == 2 and "gd_close_test.exe" in lines[0] and "окон нет" in lines[1], str(lines))
finally:
    for p in procs.values():                        # только свои дочерние процессы, по дескриптору
        if p.poll() is None:
            p.terminate()
        p.wait(5)
        p.stdout.close()

unpatch()
shutil.rmtree(events.DATA, ignore_errors=True)
print()
if FAILS:
    print(f"FAILED: {len(FAILS)}")
    for x in FAILS:
        print("  -", x)
    sys.exit(1)
print("ALL OK")
