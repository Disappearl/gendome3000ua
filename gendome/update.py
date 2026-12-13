"""Версия программы и обновление: из архива на диске или по адресу из version.json.

Архив — тот же «Станция Gendome.zip», что раздаётся для установки (собирает tools/make_release.py).
Обновление меняет только файлы программы; data/ и .venv не трогает. Перед заменой новые файлы
распаковываются в data/update/staging-<версия>/ и проверяются, старые копируются в
data/update/backup-<версия>/ — из неё же работает откат.
Наружу ничего не бросает: ошибки возвращаются коротким текстом в поле "error".

Обновление по сети ставится, только если описание подписано ключом автора (Ed25519, поле "sig"):
без подписи тот, кто получил бы доступ к месту раздачи, мог бы прислать свой код. Ключ лежит только
у автора (tools/make_release.py, --key), здесь — его открытая половина.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import py_compile
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
VERSION_FILE = "gendome/version.json"
MAIN_FILE = "gendome_bar.pyw"
DEFAULT_VERSION = "0.0.0"         # файла версии нет или он испорчен — любой архив считается новее
MAX_UNPACKED = 50 * 1024 * 1024   # предел распакованного размера архива (защита от «бомб»)
MAX_DOWNLOAD = 50 * 1024 * 1024   # предел размера скачиваемого архива
MAX_ENTRIES = 5000                # записей в архиве
MAX_MANIFEST = 64 * 1024          # описание обновления — маленький JSON
ROOT_FILES = (MAIN_FILE, "requirements.txt", "README.md")
LOCAL_HOSTS = ("127.0.0.1", "localhost")
BACKUP_INFO = "_backup.json"      # что лежит в папке копии: версии, заменённые и добавленные файлы
TMP_SUFFIX = ".upd-tmp"
AGENT = "GendomeUpdate/1"
PUBKEY = "mduWA/GhR/2DGrZroYy4SaEI2Y6obdFm+1QAO3s9hkc="   # открытый ключ подписи обновлений (Ed25519, 32 байта)

_busy = threading.Lock()          # одновременно идёт только одно обновление или откат


class UpdateError(Exception):
    """Ошибка с готовым текстом для пользователя."""


# ---------- версия ----------

def current(root: Path | None = None) -> dict:
    """Версия и адрес обновлений из gendome/version.json; при любой беде — значения по умолчанию."""
    out = {"version": DEFAULT_VERSION, "update_url": ""}
    try:
        raw = json.loads(((root or ROOT) / VERSION_FILE).read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict):
            if str(raw.get("version") or "").strip():
                out["version"] = str(raw["version"]).strip()
            out["update_url"] = str(raw.get("update_url") or "").strip()
    except Exception:
        pass
    return out


def _parts(v) -> list[int]:
    """«1.2.10» -> [1, 2, 10]; мусор в части считается нулём, «v» в начале пропускается."""
    out = []
    for part in str(v or "").strip().lstrip("vV").split("."):
        m = re.match(r"\s*(\d+)", part)
        out.append(int(m.group(1)) if m else 0)
    while len(out) > 1 and out[-1] == 0:
        out.pop()
    return out


def newer(a: str, b: str) -> bool:
    """True, если версия a старше (больше) версии b."""
    try:
        return _parts(a) > _parts(b)
    except Exception:
        return False


# ---------- подпись ----------

def signed_text(version: str, sha256: str) -> bytes:
    """Что подписывается: версия и контрольная сумма архива."""
    return f"gendome-update\n{str(version).strip()}\n{str(sha256).strip().lower()}\n".encode("utf-8")


def verify(version: str, sha256: str, sig: str, pubkey: str | None = None) -> bool:
    """Подпись описания обновления сделана ключом автора."""
    try:
        from Crypto.Signature import eddsa
        key = eddsa.import_public_key(base64.b64decode(pubkey or PUBKEY, validate=True))
        eddsa.new(key, "rfc8032").verify(signed_text(version, sha256), base64.b64decode(str(sig), validate=True))
        return True
    except Exception:  # noqa: BLE001 — любая беда с подписью = не подписано
        return False


# ---------- сеть ----------

def _url_ok(url: str) -> bool:
    """Годятся только https:// и, для проверок, http://127.0.0.1 и http://localhost."""
    try:
        u = urllib.parse.urlsplit(url)
        host = (u.hostname or "").lower()
    except Exception:
        return False
    if u.scheme == "https":
        return bool(host)
    return u.scheme == "http" and host in LOCAL_HOSTS


def _ascii_url(url: str) -> str:
    """Русские буквы и пробелы в пути — в %XX (уже закодированное не трогаем)."""
    u = urllib.parse.urlsplit(url.strip())
    return urllib.parse.urlunsplit((u.scheme, u.netloc, urllib.parse.quote(u.path, safe="/%:@!$&'()*+,;=~-._"),
                                    urllib.parse.quote(u.query, safe="=&%:@!$'()*+,;/?~-._"), ""))


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Переадресация — только на такой же допустимый адрес."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _url_ok(newurl):
            raise urllib.error.URLError("переадресация на недопустимый адрес")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url: str, timeout: float):
    handlers: list = [_SafeRedirect()]
    if (urllib.parse.urlsplit(url).hostname or "").lower() in LOCAL_HOSTS:
        handlers.append(urllib.request.ProxyHandler({}))      # свой компьютер — мимо системного прокси
    req = urllib.request.Request(url, headers={"User-Agent": AGENT, "Cache-Control": "no-cache"})
    return urllib.request.build_opener(*handlers).open(req, timeout=timeout)


def _net_error(e: Exception) -> str:
    if isinstance(e, UpdateError):
        return str(e)
    if isinstance(e, urllib.error.HTTPError):
        return f"сервер обновлений ответил ошибкой {e.code}"
    if isinstance(e, TimeoutError) or "timed out" in str(e).lower():
        return "сервер обновлений не ответил вовремя"
    return "нет связи с сервером обновлений"


def check(url: str | None = None, timeout: float = 10) -> dict:
    """Читает описание обновления {"version", "zip", "sha256", "notes"} и сравнивает с установленной версией."""
    cur = current()
    out = {"ok": False, "current": cur["version"], "latest": "", "newer": False,
           "notes": "", "zip": "", "sha256": "", "sig": "", "error": ""}
    try:
        url = (cur["update_url"] if url is None else str(url)).strip()
        if not url:
            raise UpdateError("адрес обновлений не задан")
        url = _ascii_url(url)
        if not _url_ok(url):
            raise UpdateError("недопустимый адрес обновлений (нужен https://)")
        with _open(url, timeout) as r:
            raw = r.read(MAX_MANIFEST + 1)
        if len(raw) > MAX_MANIFEST:
            raise UpdateError("описание обновления слишком большое")
        try:
            info = json.loads(raw.decode("utf-8-sig"))
        except Exception:
            raise UpdateError("описание обновления не читается") from None
        if not isinstance(info, dict) or not str(info.get("version") or "").strip():
            raise UpdateError("в описании обновления нет версии")
        out["latest"] = str(info["version"]).strip()
        out["notes"] = str(info.get("notes") or "")
        out["sha256"] = str(info.get("sha256") or "").strip().lower()
        out["sig"] = str(info.get("sig") or "").strip()
        z = str(info.get("zip") or "").strip()
        if z:
            z = _ascii_url(urllib.parse.urljoin(url, z))      # можно имя файла рядом с описанием
            if not _url_ok(z):
                raise UpdateError("недопустимый адрес архива в описании обновления")
            out["zip"] = z
        out["newer"] = newer(out["latest"], out["current"])
        out["ok"] = True
    except Exception as e:
        out["error"] = _net_error(e)
        if not isinstance(e, UpdateError):
            log.warning("проверка обновления: %s", e)
    return out


# ---------- файлы ----------

def _safe_tag(v: str) -> str:
    """Версия как часть имени папки: только буквы, цифры, точка, дефис."""
    return re.sub(r"[^0-9A-Za-z._-]", "_", str(v)).strip(".")[:40] or "x"


def _wanted(rel: str) -> bool:
    """Относится ли файл (путь внутри папки программы, через «/») к тому, что ставит обновление."""
    p = rel.split("/")
    if "__pycache__" in p or rel.endswith(TMP_SUFFIX):
        return False
    if len(p) == 1:
        return rel in ROOT_FILES or rel.lower().endswith(".bat")
    if p[0] == "tools":
        return len(p) == 2 and p[1].lower().endswith(".ps1")
    return p[0] == "gendome"


def _check_name(name: str) -> None:
    """Запись архива не должна вести за пределы папки: без абсолютных путей, «..» и букв дисков."""
    if not name or "\x00" in name or "\\" in name or ":" in name or name.startswith("/"):
        raise UpdateError("в архиве недопустимый путь — обновление отменено")
    parts = [x for x in name.split("/") if x != ""]
    if any(x in ("..", ".") or x != x.strip() or x.endswith(".") for x in parts):
        raise UpdateError("в архиве недопустимый путь — обновление отменено")


def _zip_name(zi: zipfile.ZipInfo) -> str:
    """Имя записи; без отметки UTF-8 русские имена записаны в кодировке DOS — возвращаем их к читаемому виду."""
    name = zi.filename
    if not zi.flag_bits & 0x800 and not name.isascii():
        try:
            raw = name.encode("cp437")
            try:
                name = raw.decode("utf-8")
            except UnicodeDecodeError:
                name = raw.decode("cp866")
        except Exception:
            pass
    return name


def _scan(z: zipfile.ZipFile) -> tuple[dict[str, zipfile.ZipInfo], str]:
    """Проверяет все записи архива и возвращает {путь внутри программы: запись} и версию из архива."""
    infos = z.infolist()
    if len(infos) > MAX_ENTRIES:
        raise UpdateError("в архиве слишком много файлов")
    files: dict[str, zipfile.ZipInfo] = {}
    total = 0
    for zi in infos:
        name = _zip_name(zi)
        _check_name(name)
        total += zi.file_size
        if total > MAX_UNPACKED:
            raise UpdateError("архив слишком большой")
        if not zi.is_dir():
            files[name] = zi
    if MAIN_FILE in files and VERSION_FILE in files:
        prefix = ""
    else:
        tops = sorted({n.split("/", 1)[0] for n in files if "/" in n})
        found = [t for t in tops if f"{t}/{MAIN_FILE}" in files and f"{t}/{VERSION_FILE}" in files]
        if len(found) != 1:
            raise UpdateError("это не архив «Станция Gendome»")
        prefix = found[0] + "/"
    wanted = {n[len(prefix):]: zi for n, zi in files.items()
              if n.startswith(prefix) and _wanted(n[len(prefix):])}
    low = [n.lower() for n in wanted]
    if len(set(low)) != len(low):
        raise UpdateError("в архиве повторяются имена файлов")
    try:
        ver = json.loads(z.read(wanted[VERSION_FILE]).decode("utf-8-sig"))
        version = str(ver["version"]).strip()
    except Exception:
        raise UpdateError("в архиве испорчен файл версии") from None
    if not version:
        raise UpdateError("в архиве испорчен файл версии")
    return wanted, version


def _replace(src: Path, dst: Path) -> None:
    """os.replace с парой повторов: файл мог быть на миг занят антивирусом или читателем."""
    for attempt in range(4):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == 3:
                raise
            time.sleep(0.25)


def _put(src: Path, dst: Path) -> None:
    """Копирует файл через временный рядом и подмену — читатель не увидит половину файла."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + TMP_SUFFIX)
    try:
        shutil.copyfile(src, tmp)
        _replace(tmp, dst)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _same(a: Path, b: Path) -> bool:
    try:
        return a.stat().st_size == b.stat().st_size and a.read_bytes() == b.read_bytes()
    except OSError:
        return False


def _app_files(root: Path) -> list[str]:
    """Файлы пакета gendome/ в установленной программе (без __pycache__ и временных)."""
    out = []
    base = root / "gendome"
    for dirpath, dirs, names in os.walk(base):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for n in names:
            rel = (Path(dirpath) / n).relative_to(root).as_posix()
            if _wanted(rel):
                out.append(rel)
    return out


def _prune(root: Path) -> None:
    """Убирает опустевшие папки внутри gendome/."""
    base = root / "gendome"
    for dirpath, _dirs, _names in os.walk(base, topdown=False):
        p = Path(dirpath)
        if p != base and p.name != "__pycache__":
            try:
                p.rmdir()                # непустая не удалится — так и надо
            except OSError:
                pass


def _req_text(path: Path) -> str:
    try:
        return "\n".join(path.read_text(encoding="utf-8-sig", errors="replace").split())
    except OSError:
        return ""


def _result(previous: str = "") -> dict:
    return {"ok": False, "version": "", "previous": previous, "deps_changed": False, "backup": "", "error": ""}


def _fail(out: dict, e: Exception, what: str) -> dict:
    if isinstance(e, UpdateError):
        out["error"] = str(e)
    elif isinstance(e, zipfile.BadZipFile):
        out["error"] = "архив повреждён или это не zip"
    elif isinstance(e, PermissionError):
        out["error"] = f"{what}: нет доступа к файлу ({Path(e.filename).name if e.filename else 'занят'})"
    elif isinstance(e, FileNotFoundError):
        out["error"] = f"{what}: файл не найден"
    else:
        out["error"] = f"{what}: {type(e).__name__}"
        log.exception("%s", what)
    out["ok"] = False
    return out


def _restore(backup: Path, root: Path) -> None:
    """Возвращает файлы из папки копии и убирает то, что обновление добавило."""
    info = json.loads((backup / BACKUP_INFO).read_text(encoding="utf-8"))
    files = [str(x) for x in info.get("files", [])]
    added = [str(x) for x in info.get("added", [])]
    for rel in files + added:
        _check_name(rel)
        if not _wanted(rel):
            raise UpdateError("копия для отката испорчена")
    for rel in files:
        if not (backup / rel).is_file():
            raise UpdateError("копия для отката неполная")
    for rel in files:
        if not _same(backup / rel, root / rel):
            _put(backup / rel, root / rel)
    for rel in added:
        if rel.startswith("gendome/"):          # вне пакета ничего не удаляем
            try:
                (root / rel).unlink()
            except FileNotFoundError:
                pass
    _prune(root)


def apply_zip(path: Path, root: Path | None = None, *, force: bool = False, expect: str | None = None) -> dict:
    """Ставит обновление из архива на диске. force=True — поставить и такую же или более старую версию.
    expect — версия из подписанного описания: архив с другой версией не ставится."""
    root = Path(root) if root is not None else ROOT
    out = _result(current(root)["version"])
    if not _busy.acquire(blocking=False):
        out["error"] = "обновление уже идёт"
        return out
    staging = None
    try:
        try:
            upd = root / "data" / "update"
            with zipfile.ZipFile(Path(path)) as z:
                wanted, version = _scan(z)
                if expect is not None and version != str(expect).strip():
                    raise UpdateError(f"в архиве версия {version}, а в описании {expect} — обновление отменено")
                if not force and not newer(version, out["previous"]):
                    if _parts(version) == _parts(out["previous"]):
                        raise UpdateError(f"уже стоит версия {out['previous']}")
                    raise UpdateError(f"уже стоит версия {out['previous']}, в архиве более старая {version}")
                # 1. распаковка во временную папку и проверка
                staging = upd / f"staging-{_safe_tag(version)}"
                if staging.exists():
                    shutil.rmtree(staging)
                staging.mkdir(parents=True)
                done = 0
                for rel, zi in wanted.items():
                    dst = staging / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    with z.open(zi) as src, open(dst, "wb") as f:
                        while chunk := src.read(1 << 16):
                            done += len(chunk)
                            if done > MAX_UNPACKED:
                                raise UpdateError("архив слишком большой")
                            f.write(chunk)
        except (UpdateError, zipfile.BadZipFile, OSError) as e:
            return _fail(out, e, "не удалось прочитать архив")
        except Exception as e:           # повреждённые данные внутри zip: zlib.error, EOFError и т. п.
            log.warning("архив обновления: %r", e)
            out["error"] = "архив повреждён"
            return out
        try:
            pyc = staging / ("check.pyc" + TMP_SUFFIX)
            for rel in wanted:
                if rel.endswith((".py", ".pyw")):
                    try:
                        py_compile.compile(str(staging / rel), cfile=str(pyc), dfile=rel, doraise=True)
                    except Exception:
                        raise UpdateError(f"в архиве ошибка в файле {rel} — обновление отменено") from None
            if pyc.exists():
                pyc.unlink()
            # 2. что меняется
            change = [rel for rel in wanted if not _same(staging / rel, root / rel)]
            added = [rel for rel in change if not (root / rel).exists()]
            names = {rel.lower() for rel in wanted}      # в Windows регистр имени файла не различается
            remove = [rel for rel in _app_files(root) if rel.lower() not in names]
            keep = [rel for rel in change if rel not in added] + remove
            # 3. копия старого
            backup = upd / f"backup-{_safe_tag(out['previous'])}"
            if backup.exists():
                shutil.rmtree(backup)
            backup.mkdir(parents=True)
            for rel in keep:
                (backup / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(root / rel, backup / rel)
            (backup / BACKUP_INFO).write_text(json.dumps(
                {"version": out["previous"], "to": version, "time": time.time(), "files": keep, "added": added},
                ensure_ascii=False, indent=1), encoding="utf-8")
            out["backup"] = str(backup)
            old_req = _req_text(root / "requirements.txt")
        except Exception as e:
            return _fail(out, e, "не удалось подготовить обновление")
        # 4. замена; файл версии — последним: пока он старый, обновление считается не поставленным
        try:
            for rel in sorted(change, key=lambda r: r == VERSION_FILE):
                _put(staging / rel, root / rel)
            for rel in remove:
                (root / rel).unlink()
            _prune(root)
        except Exception as e:
            _fail(out, e, "не удалось заменить файлы")
            try:
                _restore(backup, root)
                out["error"] += "; прежняя версия возвращена"
            except Exception:
                log.exception("откат после сбоя обновления")
                out["error"] += f"; вернуть прежнюю версию не удалось, копия лежит в {backup}"
            return out
        out["version"] = version
        out["deps_changed"] = _req_text(root / "requirements.txt") != old_req
        out["ok"] = True
        log.info("обновление %s -> %s: заменено %d, удалено %d", out["previous"], version, len(change), len(remove))
        return out
    except Exception as e:               # сюда попадать не должно
        return _fail(out, e, "обновление не удалось")
    finally:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
        _busy.release()


def rollback(root: Path | None = None) -> dict:
    """Возвращает прежнюю версию из самой свежей копии в data/update/."""
    root = Path(root) if root is not None else ROOT
    out = _result(current(root)["version"])
    if not _busy.acquire(blocking=False):
        out["error"] = "обновление уже идёт"
        return out
    try:
        best, when = None, -1.0
        for d in (root / "data" / "update").glob("backup-*"):
            try:
                t = float(json.loads((d / BACKUP_INFO).read_text(encoding="utf-8")).get("time") or 0)
            except Exception:
                continue
            if t > when:
                best, when = d, t
        if best is None:
            raise UpdateError("нет сохранённой прежней версии")
        old_req = _req_text(root / "requirements.txt")
        _restore(best, root)
        out["version"] = current(root)["version"]
        out["deps_changed"] = _req_text(root / "requirements.txt") != old_req
        out["backup"] = str(best)
        out["ok"] = True
        log.info("откат %s -> %s", out["previous"], out["version"])
    except Exception as e:
        _fail(out, e, "не удалось вернуть прежнюю версию")
    finally:
        _busy.release()
    return out


def apply_online(info: dict, root: Path | None = None, timeout: float = 60, *, force: bool = False) -> dict:
    """Скачивает архив из info["zip"] в data/update/, сверяет sha256 (обязателен) и ставит его."""
    root = Path(root) if root is not None else ROOT
    out = _result(current(root)["version"])
    tmp = None
    try:
        url = str((info or {}).get("zip") or "").strip()
        want = str((info or {}).get("sha256") or "").strip().lower()
        if not url:
            raise UpdateError("в описании обновления нет ссылки на архив")
        url = _ascii_url(url)
        if not _url_ok(url):
            raise UpdateError("недопустимый адрес архива (нужен https://)")
        if not re.fullmatch(r"[0-9a-f]{64}", want):
            raise UpdateError("в описании обновления нет контрольной суммы архива")
        version = str((info or {}).get("latest") or (info or {}).get("version") or "").strip()
        if not verify(version, want, str((info or {}).get("sig") or "")):
            raise UpdateError("обновление не подписано автором — не ставлю")
        upd = root / "data" / "update"
        upd.mkdir(parents=True, exist_ok=True)
        tmp = upd / f"download-{os.getpid()}-{threading.get_ident()}.zip"
        digest = hashlib.sha256()
        size = 0
        try:
            with _open(url, timeout) as r, open(tmp, "wb") as f:
                while chunk := r.read(1 << 16):
                    size += len(chunk)
                    if size > MAX_DOWNLOAD:
                        raise UpdateError("архив обновления слишком большой")
                    digest.update(chunk)
                    f.write(chunk)
        except UpdateError:
            raise
        except OSError as e:
            if e.filename and not isinstance(e, urllib.error.URLError):
                raise                    # беда с файлом на диске, а не со связью
            raise UpdateError(_net_error(e)) from None
        except Exception as e:           # обрыв посреди скачивания (http.client.IncompleteRead и т. п.)
            log.warning("скачивание обновления: %r", e)
            raise UpdateError("скачивание оборвалось") from None
        if digest.hexdigest() != want:
            raise UpdateError("контрольная сумма архива не совпала — обновление отменено")
        return apply_zip(tmp, root, force=force, expect=version)
    except Exception as e:
        return _fail(out, e, "не удалось скачать обновление")
    finally:
        if tmp is not None:
            try:
                tmp.unlink()
            except OSError:
                pass


def install_deps(root: Path | None = None, timeout: float = 600) -> tuple[bool, str]:
    """Доставляет библиотеки из requirements.txt в .venv программы, без окна. -> (успех, хвост вывода pip)."""
    root = Path(root) if root is not None else ROOT
    try:
        py = root / ".venv" / "Scripts" / "python.exe"
        if not py.is_file():
            return False, "не найдено окружение .venv — запусти «Установить.bat»"
        if not (root / "requirements.txt").is_file():
            return False, "не найден requirements.txt"
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        r = subprocess.run(
            [str(py), "-m", "pip", "install", "--disable-pip-version-check", "-q", "-r", "requirements.txt"],
            cwd=str(root), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        lines = [x.rstrip() for x in r.stdout.decode("utf-8", errors="replace").splitlines() if x.strip()]
        return r.returncode == 0, "\n".join(lines[-15:])
    except subprocess.TimeoutExpired:
        return False, "установка библиотек не уложилась в отведённое время"
    except Exception as e:
        log.exception("установка библиотек")
        return False, f"не удалось запустить установку библиотек: {type(e).__name__}"
