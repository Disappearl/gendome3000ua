"""Проверка gendome/update.py и tools/make_release.py на копиях проекта.

    .venv\\Scripts\\python.exe tools\\test_update.py ПАПКА_ДЛЯ_ПРОБ

В ПАПКЕ_ДЛЯ_ПРОБ создаётся test_update/ с копиями проекта (без .venv, data и прочего); настоящий
проект только читается. В сеть не ходит: обновление «по сети» проверяется на сервере 127.0.0.1.
"""
from __future__ import annotations

import functools
import hashlib
import http.server
import json
import shutil
import subprocess
import sys
import threading
import zipfile
from pathlib import Path

sys.dont_write_bytecode = True
SRC = Path(__file__).resolve().parent.parent
SKIP = shutil.ignore_patterns(".venv", "data", "apk", "captures", "shots", "release", "__pycache__",
                              "*.lnk", "*.log", ".git")
TOP = "Станция Gendome"
results: list[tuple[bool, str]] = []


def ok(cond, name: str, detail: str = "") -> bool:
    results.append((bool(cond), name))
    print(("PASS  " if cond else "FAIL  ") + name + (f"   [{detail}]" if detail and not cond else ""), flush=True)
    return bool(cond)


def snap(root: Path) -> dict[str, str]:
    """Отпечаток папки программы: все файлы, кроме data/update и __pycache__."""
    out = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_file() and "__pycache__" not in rel and not rel.startswith("data/update/"):
            out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def diff(a: dict, b: dict) -> str:
    return ", ".join(sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k)))[:300]


def make_zip(path: Path, app: Path, version: str, extra: dict[str, bytes] | None = None, top: str = TOP + "/",
             drop: tuple[str, ...] = ()) -> Path:
    """Архив из файлов копии с другой версией и добавками (имена в extra — как есть, без верхней папки)."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in snap(app):
            if rel.startswith(("data/", ".venv/")) or rel in drop or rel == "tools/make_release.py":
                continue
            data = (app / rel).read_bytes()
            if rel == "gendome/version.json":
                data = json.dumps({"version": version, "update_url": ""}).encode()
            z.writestr(top + rel, data)
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return path


KEY: Path | None = None           # проба своим ключом: настоящий ключ подписи тесты не трогают


def release(app: Path, out: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-X", "utf8", "-B", str(app / "tools" / "make_release.py"),
                           "--root", str(app), "--out", str(out), "--key", str(KEY), *args],
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def main() -> int:
    if len(sys.argv) < 2:
        print("нужна папка для проб: test_update.py ПАПКА")
        return 2
    work = Path(sys.argv[1]).resolve() / "test_update"
    if work == SRC or SRC in work.parents or work in SRC.parents:
        print("папка для проб не должна лежать в проекте")
        return 2
    if work.exists():
        shutil.rmtree(work)
    app, app2, zips = work / "app", work / "app2", work / "zips"
    zips.mkdir(parents=True)
    shutil.copytree(SRC, app, ignore=SKIP)
    # «установленная» программа: свои данные, окружение и модуль, которого не будет в новой версии
    (app / "data").mkdir()
    (app / "data" / "settings.json").write_text('{"token": "проба"}', encoding="utf-8")
    (app / "data" / "history.csv").write_text("1;2;3\n", encoding="utf-8")
    (app / ".venv").mkdir()
    (app / ".venv" / "pyvenv.cfg").write_text("home = x\n", encoding="utf-8")
    (app / "gendome" / "old_module.py").write_text("X = 1\n", encoding="utf-8")
    (app / "gendome" / "web" / "old").mkdir()
    (app / "gendome" / "web" / "old" / "gone.js").write_text("// старое\n", encoding="utf-8")
    (app / "Gendome.lnk").write_bytes(b"lnk")
    vj = app / "gendome" / "version.json"     # копия не должна ходить за обновлениями в настоящую сеть
    vj.write_text(json.dumps(dict(json.loads(vj.read_text(encoding="utf-8")), update_url="")), encoding="utf-8")
    # свой ключ подписи для проб; в копию программы — его открытая половина
    global KEY
    import base64
    import re
    from Crypto.PublicKey import ECC
    test_key = ECC.generate(curve="ed25519")
    KEY = work / "test-key.txt"
    KEY.write_text("# проба\n" + base64.b64encode(test_key.seed).decode() + "\n", encoding="utf-8")
    test_pub = base64.b64encode(test_key.public_key().export_key(format="raw")).decode()
    up = app / "gendome" / "update.py"
    up.write_text(re.sub(r'^PUBKEY = "[^"]+"', f'PUBKEY = "{test_pub}"', up.read_text(encoding="utf-8"), flags=re.M),
                  encoding="utf-8")

    sys.path.insert(0, str(app))                 # модуль берём из копии: его ROOT — тоже копия
    from gendome import update as upd
    ok(upd.ROOT == app and SRC not in (upd.ROOT, *upd.ROOT.parents), "модуль загружен из копии")

    # ---- версии ----
    n = upd.newer
    ok(n("1.2.0", "1.1.9") and n("1.10", "1.9") and n("2", "1.99.99") and n("1.1.1", "1.1"), "newer: больше")
    ok(not n("1.1.0", "1.1.0") and not n("1.1", "1.1.0") and not n("1.0.9", "1.1"), "newer: равно и меньше")
    ok(n("v1.2", "1.1") and n("1.2-beta", "1.1.5") and not n("", "1.0") and not n("abc", "0.0.1")
       and not n(None, "1") and n("1.x.5", "1.0.4") and not n("1.1.0\n", "1.1.0"), "newer: мусор не роняет")
    cur = upd.current(app)
    ok(cur["version"] and cur["update_url"] == "" and upd.current() == cur, "current() читает version.json",
       str(cur))
    ok(upd.current(work / "нет")["version"] == "0.0.0", "current() без файла — значения по умолчанию")
    v_old = cur["version"]
    major = int(v_old.split(".")[0])
    v_new, v_newer, v_low = f"{major + 1}.0.0", f"{major + 2}.0.0", "0.0.1"

    # ---- сборка выпуска ----
    r = release(app, work / "rel0")
    z0 = work / "rel0" / f"{TOP}.zip"
    ok(r.returncode == 0 and z0.is_file() and "sha256" in r.stdout, "make_release собирает архив",
       r.stdout + r.stderr)
    names = zipfile.ZipFile(z0).namelist() if z0.is_file() else []
    need = [f"{TOP}/{x}" for x in ("gendome_bar.pyw", "requirements.txt", "README.md", "Установить.bat",
                                   "Удалить.bat", "tools/install.ps1", "tools/uninstall.ps1",
                                   "gendome/version.json", "gendome/update.py", "gendome/web/index.html")]
    bad = [x for x in names if not x.startswith(TOP + "/") or "/data/" in x or ".venv" in x
           or "__pycache__" in x or x.endswith((".lnk", ".log"))
           or (x.startswith(TOP + "/tools/") and not x.endswith(("install.ps1", "uninstall.ps1")))]
    ok(all(x in names for x in need) and not bad, "в архиве нужный набор и ничего лишнего", str(bad))
    man = json.loads((work / "rel0" / "update.json").read_text(encoding="utf-8")) if z0.is_file() else {}
    ok(man.get("version") == v_old and man.get("zip") == "" and man.get("notes") == ""
       and man.get("sha256") == hashlib.sha256(z0.read_bytes()).hexdigest(), "update.json: версия и sha256")
    ok(upd.verify(man.get("version", ""), man.get("sha256", ""), man.get("sig", "")), "update.json подписан", str(man))
    ok(not upd.verify(man.get("version", "") + ".1", man.get("sha256", ""), man.get("sig", ""))
       and not upd.verify(man.get("version", ""), "0" * 64, man.get("sig", "")), "подпись не подходит к другой версии и сумме")
    other = work / "other-key.txt"
    other.write_text(base64.b64encode(ECC.generate(curve="ed25519").seed).decode(), encoding="utf-8")
    r = subprocess.run([sys.executable, "-X", "utf8", "-B", str(app / "tools" / "make_release.py"), "--root", str(app),
                        "--out", str(work / "rel-other"), "--key", str(other)], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    ok(r.returncode != 0 and "не подходит" in r.stdout + r.stderr and not (work / "rel-other" / f"{TOP}.zip").exists(),
       "make_release с чужим ключом не собирает выпуск", r.stdout + r.stderr)
    r = subprocess.run([sys.executable, "-X", "utf8", "-B", str(app / "tools" / "make_release.py"), "--root", str(app),
                        "--out", str(work / "rel-nokey"), "--key", str(work / "нет.txt")], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    ok(r.returncode != 0 and "ключ подписи" in r.stdout + r.stderr, "make_release без ключа падает", r.stdout + r.stderr)
    shutil.copytree(app, work / "broken", ignore=SKIP)
    (work / "broken" / "Удалить.bat").unlink()
    r = release(work / "broken", work / "rel-broken")
    ok(r.returncode != 0 and "Удалить.bat" in (r.stdout + r.stderr) and not (work / "rel-broken").exists(),
       "make_release громко падает без файла из набора", r.stdout + r.stderr)

    # ---- новая версия: копия с правками, собранная тем же make_release ----
    shutil.copytree(app, app2, ignore=SKIP)
    (app2 / "gendome" / "version.json").write_text(json.dumps({"version": v_new, "update_url": ""}), encoding="utf-8")
    (app2 / "gendome" / "old_module.py").unlink()
    shutil.rmtree(app2 / "gendome" / "web" / "old")
    (app2 / "gendome" / "new_module.py").write_text("Y = 2\n", encoding="utf-8")
    (app2 / "gendome" / "web" / "extra").mkdir()
    (app2 / "gendome" / "web" / "extra" / "new.css").write_text("b{}\n", encoding="utf-8")
    with open(app2 / "gendome" / "cards.py", "ab") as f:
        f.write(b"\n# new version\n")
    with open(app2 / "gendome_bar.pyw", "ab") as f:
        f.write(b"\n# new version\n")
    with open(app2 / "requirements.txt", "ab") as f:
        f.write(b"\n# one more\nsomething==1.0\n")
    r = release(app2, work / "rel1", "--notes", "проба обновления")
    z1 = work / "rel1" / f"{TOP}.zip"
    ok(r.returncode == 0 and z1.is_file(), "make_release собирает новую версию", r.stdout + r.stderr)

    before = snap(app)
    data_before = {k: v for k, v in before.items() if k.startswith(("data/", ".venv/"))}

    # ---- отказы: программа должна остаться байт в байт ----
    def refused(name: str, path: Path, text: str, **kw) -> None:
        res = upd.apply_zip(path, app, **kw)
        same = snap(app) == before
        left = list((app / "data" / "update").glob("staging-*")) if (app / "data" / "update").exists() else []
        ok(not res["ok"] and text in res["error"] and same and not left and res["version"] == "",
           f"отказ: {name}", f"{res} | изменилось: {diff(before, snap(app))} | осталось: {left}")

    refused("та же версия", z0, f"уже стоит версия {v_old}")
    refused("более старая версия", make_zip(zips / "low.zip", app2, v_low), "уже стоит версия")
    refused("путь с «..»", make_zip(zips / "dots.zip", app2, v_new, {f"{TOP}/gendome/../../evil.py": b"x = 1\n"}),
            "недопустимый путь")
    refused("путь с «..» вне папки программы", make_zip(zips / "dots2.zip", app2, v_new, {"../evil.txt": b"x"}),
            "недопустимый путь")
    refused("абсолютный путь", make_zip(zips / "abs.zip", app2, v_new, {"/evil.txt": b"x"}), "недопустимый путь")
    refused("буква диска", make_zip(zips / "drive.zip", app2, v_new, {f"{TOP}/gendome/C:/evil.py": b"x"}),
            "недопустимый путь")
    ok(not (work / "evil.py").exists() and not (work / "evil.txt").exists() and not (app / "evil.py").exists(),
       "ничего не записано за пределы папки")
    refused("ошибка в .py", make_zip(zips / "broken.zip", app2, v_new, {f"{TOP}/gendome/oops.py": b"def f(:\n"}),
            "ошибка в файле gendome/oops.py")
    with zipfile.ZipFile(zips / "other.zip", "w") as z:
        z.writestr("readme.txt", "привет")
        z.writestr("gendome/version.json", json.dumps({"version": "9.9.9"}))
    refused("чужой архив", zips / "other.zip", "это не архив «Станция Gendome»")
    refused("архив без version.json", make_zip(zips / "nover.zip", app2, v_new, drop=("gendome/version.json",)),
            "это не архив «Станция Gendome»")
    (zips / "junk.zip").write_bytes(b"this is not a zip" * 50)
    refused("не zip", zips / "junk.zip", "не zip")
    refused("нет файла", zips / "missing.zip", "не найден")
    with zipfile.ZipFile(zips / "bomb.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for rel in snap(app2):
            z.write(app2 / rel, f"{TOP}/{rel}")
        z.writestr(f"{TOP}/gendome/big.bin", b"\0" * (upd.MAX_UNPACKED + 1))
    refused("слишком большой архив", zips / "bomb.zip", "слишком большой")

    # сбой посреди замены файлов -> откат из копии
    real_replace, calls = upd._replace, [0]

    def flaky(src, dst):
        calls[0] += 1
        if calls[0] == 3:
            raise PermissionError(13, "занято", str(dst))
        return real_replace(src, dst)

    upd._replace = flaky
    try:
        res = upd.apply_zip(z1, app)
    finally:
        upd._replace = real_replace
    ok(not res["ok"] and calls[0] >= 3 and "прежняя версия возвращена" in res["error"] and snap(app) == before,
       "сбой посреди замены — всё возвращено", f"{res} | {diff(before, snap(app))}")

    # ---- установка новой версии ----
    res = upd.apply_zip(z1, app)
    after = snap(app)
    ok(res["ok"] and res["version"] == v_new and res["previous"] == v_old and res["error"] == ""
       and upd.current(app)["version"] == v_new, "apply_zip ставит новую версию", str(res))
    want = {k: v for k, v in snap(app2).items()}
    got = {k: v for k, v in after.items() if not k.startswith(("data/", ".venv/")) and k != "Gendome.lnk"
           and (k.startswith("gendome/") or k in want)}
    extra_tools = {k: v for k, v in want.items() if k.startswith("tools/") and not k.endswith(".ps1")}
    ok(got == want, "файлы программы совпали с новой версией", diff(got, want))
    ok(after.get("gendome/cards.py") != before.get("gendome/cards.py")
       and after.get("gendome_bar.pyw") != before.get("gendome_bar.pyw")
       and "gendome/new_module.py" in after and "gendome/web/extra/new.css" in after, "файлы заменены и добавлены")
    ok("gendome/old_module.py" not in after and "gendome/web/old/gone.js" not in after
       and not (app / "gendome" / "web" / "old").exists(), "лишнее из gendome/ убрано")
    ok({k: v for k, v in after.items() if k.startswith(("data/", ".venv/"))} == data_before
       and after.get("Gendome.lnk") == before.get("Gendome.lnk")
       and all(after.get(k) == before.get(k) for k in extra_tools), "data/, .venv и постороннее не тронуты")
    ok(res["deps_changed"] is True, "deps_changed при новом requirements.txt")
    bdir = Path(res["backup"]) if res["backup"] else work / "нет"
    ok(bdir == app / "data" / "update" / f"backup-{v_old}" and (bdir / "gendome" / "old_module.py").is_file()
       and hashlib.sha256((bdir / "gendome" / "cards.py").read_bytes()).hexdigest() == before["gendome/cards.py"]
       and hashlib.sha256((bdir / "gendome" / "version.json").read_bytes()).hexdigest()
       == before["gendome/version.json"], "копия прежней версии лежит в data/update")
    ok(not list((app / "data" / "update").glob("staging-*")) and not list(app.rglob("*.upd-tmp")),
       "временные файлы убраны")
    res2 = upd.apply_zip(z1, app)
    ok(not res2["ok"] and f"уже стоит версия {v_new}" in res2["error"] and snap(app) == after,
       "повтор той же версии отклонён", str(res2))

    # ---- откат ----
    res = upd.rollback(app)
    ok(res["ok"] and res["version"] == v_old and res["previous"] == v_new and res["deps_changed"] is True
       and snap(app) == before, "rollback возвращает прежнюю версию байт в байт",
       f"{res} | {diff(before, snap(app))}")
    ok(not upd.rollback(work / "broken")["ok"], "rollback без копии — ошибка, а не исключение")

    # ---- force, архив без верхней папки, записи data/ и .venv в архиве ----
    flat = make_zip(zips / "flat.zip", app, v_old, {"data/settings.json": b"HACK", ".venv/pyvenv.cfg": b"HACK",
                                                    "tools/evil.exe": b"MZ", "evil.txt": b"x",
                                                    "gendome/__pycache__/x.pyc": b"x"}, top="",
                    drop=("gendome/old_module.py", "gendome/web/old/gone.js"))
    res = upd.apply_zip(flat, app)
    ok(not res["ok"] and snap(app) == before, "та же версия без force отклонена")
    res = upd.apply_zip(flat, app, force=True)
    now = snap(app)
    ok(res["ok"] and res["version"] == v_old and res["deps_changed"] is False
       and "gendome/old_module.py" not in now and "evil.txt" not in now and "tools/evil.exe" not in now
       and {k: v for k, v in now.items() if k.startswith(("data/", ".venv/"))} == data_before
       and not (app / "gendome" / "__pycache__" / "x.pyc").exists(),
       "force + архив без верхней папки; data/, .venv и постороннее из архива не ставятся", str(res))
    ok(upd.rollback(app)["ok"] and snap(app) == before, "rollback после force")

    # ---- по сети: сервер на 127.0.0.1 ----
    web = work / "web"
    web.mkdir()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(web)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        r = release(app2, web, "--notes", "по сети", "--zip-url", f"{base}/Станция%20Gendome.zip")
        ok(r.returncode == 0, "make_release с --zip-url и --notes", r.stdout + r.stderr)
        info = upd.check(f"{base}/update.json")
        ok(info["ok"] and info["latest"] == v_new and info["current"] == v_old and info["newer"] is True
           and info["notes"] == "по сети" and info["zip"].startswith(base) and len(info["sha256"]) == 64
           and info["error"] == "", "check() читает описание", str(info))
        e = upd.check()
        ok(not e["ok"] and e["error"] == "адрес обновлений не задан", "check() без адреса", str(e))
        e = upd.check(f"{base}/nope.json")
        ok(not e["ok"] and "404" in e["error"], "check(): 404", str(e))
        e = upd.check("http://example.invalid/update.json")
        ok(not e["ok"] and "недопустимый адрес" in e["error"], "check(): http:// не с этого компьютера отклонён", str(e))
        e = upd.check("file:///C:/Windows/win.ini")
        ok(not e["ok"] and "недопустимый адрес" in e["error"], "check(): file:// отклонён", str(e))
        (web / "bad.json").write_text("{не json", encoding="utf-8")
        e = upd.check(f"{base}/bad.json")
        ok(not e["ok"] and e["error"], "check(): битое описание", str(e))
        (web / "evil.json").write_text(json.dumps({"version": "9.0", "zip": "http://example.invalid/a.zip",
                                                   "sha256": "0" * 64}), encoding="utf-8")
        e = upd.check(f"{base}/evil.json")
        ok(not e["ok"] and "недопустимый адрес архива" in e["error"] and e["zip"] == "",
           "check(): адрес архива не https отклонён", str(e))
        man = json.loads((web / "update.json").read_text(encoding="utf-8"))
        (web / "rel.json").write_text(json.dumps(dict(man, zip=f"{TOP}.zip"), ensure_ascii=False), encoding="utf-8")
        rel = upd.check(f"{base}/rel.json")
        ok(rel["ok"] and rel["zip"] == info["zip"], "check(): имя архива рядом с описанием", str(rel))

        def refused_online(name: str, bad: dict, text: str) -> None:
            res = upd.apply_online(bad, app, timeout=10)
            junk = [p.name for p in (app / "data" / "update").glob("*") if not p.name.startswith("backup-")]
            ok(not res["ok"] and text in res["error"] and snap(app) == before and not junk,
               f"apply_online: {name}", f"{res} | {junk}")

        refused_online("без подписи", dict(info, sig=""), "не подписано")
        refused_online("битая подпись", dict(info, sig="AAAA"), "не подписано")
        refused_online("подпись от другой версии", dict(info, latest=v_newer), "не подписано")
        refused_online("неверная sha256", dict(info, sha256="0" * 64), "не подписано")
        shutil.copyfile(z0, web / "other.zip")
        refused_online("архив подменён (подпись верна, файл другой)", dict(info, zip=f"{base}/other.zip"), "контрольная сумма")
        res = upd.apply_zip(z1, app, expect="99.0.0")
        ok(not res["ok"] and "в описании 99.0.0" in res["error"] and snap(app) == before,
           "apply_zip: версия архива не та, что в подписанном описании", str(res))
        refused_online("без sha256", dict(info, sha256=""), "нет контрольной суммы")
        refused_online("без ссылки", dict(info, zip=""), "нет ссылки")
        refused_online("адрес не https", dict(info, zip="http://example.invalid/a.zip"), "недопустимый адрес")
        refused_online("404", dict(info, zip=f"{base}/nope.zip"), "404")
        res = upd.apply_online(info, app, timeout=10)
        junk = [p.name for p in (app / "data" / "update").glob("*") if not p.name.startswith("backup-")]
        ok(res["ok"] and res["version"] == v_new and res["previous"] == v_old and res["deps_changed"] is True
           and upd.current(app)["version"] == v_new and not junk
           and {k: v for k, v in snap(app).items() if k.startswith(("data/", ".venv/"))} == data_before,
           "apply_online ставит новую версию", f"{res} | {junk}")
        res = upd.apply_online(info, app, timeout=10)
        ok(not res["ok"] and "уже стоит версия" in res["error"], "apply_online: повтор отклонён", str(res))
        # следующая версия поверх: откат должен вернуть именно предыдущую (v_new), а не первую
        after1 = snap(app)
        res = upd.apply_zip(make_zip(zips / "newer.zip", app2, v_newer), app)
        ok(res["ok"] and res["version"] == v_newer and Path(res["backup"]).name == f"backup-{v_new}",
           "вторая версия поверх первой", str(res))
        res = upd.rollback(app)
        ok(res["ok"] and res["version"] == v_new and snap(app) == after1, "rollback берёт самую свежую копию",
           f"{res} | {diff(after1, snap(app))}")
    finally:
        srv.shutdown()
        srv.server_close()

    # ---- библиотеки: без .venv — понятный отказ (сам pip здесь не запускается: ему нужна сеть) ----
    good, text = upd.install_deps(work / "broken")
    ok(good is False and ".venv" in text, "install_deps без .venv — отказ с текстом", text)

    failed = [name for good, name in results if not good]
    print()
    if failed:
        print(f"FAILED {len(failed)} из {len(results)}: " + "; ".join(failed))
        return 1
    print(f"ALL OK ({len(results)} проверок)")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    sys.exit(main())
