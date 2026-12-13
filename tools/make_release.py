"""Сборка выпуска: release/Станция Gendome.zip и release/update.json (описание для обновления по сети).

    python tools/make_release.py [--notes "что нового"] [--zip-url https://…/Станция%20Gendome.zip]
                                 [--root ПАПКА_ПРОЕКТА] [--out ПАПКА_ВЫПУСКА]

В архив идёт одна папка «Станция Gendome/» с файлами программы; data, .venv, ярлыки, журналы и
__pycache__ не попадают. Версия берётся из gendome/version.json. Нет нужного файла или в коде
ошибка — сборка останавливается, старый архив остаётся как был.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import zipfile
from pathlib import Path

TOP = "Станция Gendome"
ZIP_NAME = "Станция Gendome.zip"
MANIFEST = "update.json"
# без этих файлов выпуск не собирается
REQUIRED = ["gendome_bar.pyw", "requirements.txt", "README.md", "Установить.bat", "Удалить.bat",
            "tools/install.ps1", "tools/uninstall.ps1",
            "gendome/__init__.py", "gendome/version.json", "gendome/update.py", "gendome/web/index.html"]
ROOT_SET = REQUIRED[:7]
SKIP_DIRS = {"__pycache__"}
SKIP_SUFFIX = (".pyc", ".pyo", ".lnk", ".log", ".tmp", ".bak", ".upd-tmp")


def collect(root: Path) -> list[str]:
    """Список файлов выпуска (пути через «/» от корня проекта)."""
    missing = [rel for rel in REQUIRED if not (root / rel).is_file()]
    if missing:
        raise SystemExit("ОШИБКА: не хватает файлов выпуска: " + ", ".join(missing))
    files = list(ROOT_SET)
    for dirpath, dirs, names in os.walk(root / "gendome"):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for n in sorted(names):
            if not n.lower().endswith(SKIP_SUFFIX):
                files.append((Path(dirpath) / n).relative_to(root).as_posix())
    return files


def check_code(root: Path, files: list[str]) -> None:
    """Каждый .py/.pyw должен хотя бы разбираться: с ошибкой обновление у пользователя не встанет."""
    for rel in files:
        if rel.endswith((".py", ".pyw")):
            try:
                compile((root / rel).read_bytes(), rel, "exec", dont_inherit=True)
            except (SyntaxError, ValueError) as e:
                raise SystemExit(f"ОШИБКА: {rel} не разбирается: {e}") from None


def read_version(root: Path) -> str:
    try:
        version = str(json.loads((root / "gendome/version.json").read_text(encoding="utf-8-sig"))["version"]).strip()
    except Exception as e:
        raise SystemExit(f"ОШИБКА: gendome/version.json не читается: {e}") from None
    if not version or not all(p.isdigit() for p in version.split(".")):
        raise SystemExit(f"ОШИБКА: версия должна быть вида 1.2.3, а в gendome/version.json — «{version}»")
    return version


DEFAULT_KEY = Path.home() / ".gendome" / "release-key.txt"


def load_key(path: Path):
    """Закрытый ключ подписи (32 байта в base64; строки с # — пояснения)."""
    import base64
    from Crypto.Signature import eddsa
    try:
        lines = [x.strip() for x in Path(path).read_text(encoding="utf-8").splitlines()]
        seed = base64.b64decode(next(x for x in lines if x and not x.startswith("#")), validate=True)
        key = eddsa.import_private_key(seed)
    except (OSError, StopIteration, ValueError) as e:
        raise SystemExit(f"ОШИБКА: ключ подписи {path} не читается ({type(e).__name__}). "
                         "Без подписи друзья не смогут обновиться по сети.") from None
    return key


def build(root: Path, out: Path, zip_url: str = "", notes: str = "", key=None) -> tuple[Path, Path, dict]:
    files = collect(root)
    check_code(root, files)
    version = read_version(root)
    out.mkdir(parents=True, exist_ok=True)
    target = out / ZIP_NAME
    tmp = out / (ZIP_NAME + ".tmp")
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
            for rel in files:
                z.write(root / rel, f"{TOP}/{rel}")
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink()
    manifest = {"version": version, "zip": zip_url, "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
                "notes": notes}
    if key is not None:
        import base64
        import re
        from Crypto.Signature import eddsa
        pub = base64.b64encode(key.public_key().export_key(format="raw")).decode()
        m = re.search(r'^PUBKEY = "([^"]+)"', (root / "gendome" / "update.py").read_text(encoding="utf-8"), re.M)
        if not m or m.group(1) != pub:
            target.unlink()
            raise SystemExit("ОШИБКА: ключ подписи не подходит к PUBKEY в gendome/update.py — выпуск не собран")
        sys.path.insert(0, str(root))
        from gendome.update import signed_text
        manifest["sig"] = base64.b64encode(eddsa.new(key, "rfc8032").sign(signed_text(version, manifest["sha256"]))).decode()
    mpath = out / MANIFEST
    mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return target, mpath, manifest


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="Сборка выпуска «Станция Gendome»")
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent, help="папка проекта")
    ap.add_argument("--out", type=Path, default=None, help="куда класть (по умолчанию <проект>/release)")
    ap.add_argument("--zip-url", default="", help="адрес, по которому архив будет лежать в сети")
    ap.add_argument("--notes", default="", help="что нового — покажется перед обновлением")
    ap.add_argument("--key", type=Path, default=DEFAULT_KEY, help=f"закрытый ключ подписи (по умолчанию {DEFAULT_KEY})")
    a = ap.parse_args()
    root = a.root.resolve()
    out = (a.out or root / "release").resolve()
    url = a.zip_url.strip()
    if url and not url.lower().startswith(("https://", "http://127.0.0.1", "http://localhost")):
        raise SystemExit("ОШИБКА: --zip-url должен начинаться с https://")
    key = load_key(a.key)
    target, mpath, manifest = build(root, out, url, a.notes, key)
    with zipfile.ZipFile(target) as z:
        count = len(z.namelist())
    print(f"Версия {manifest['version']}")
    print(f"Архив:    {target}  ({count} файлов, {target.stat().st_size} байт)")
    print(f"Описание: {mpath}")
    print(f"sha256:   {manifest['sha256']}")
    print("Подпись:  есть")
    print("Адрес архива в описании: " + (manifest["zip"] or "пусто (задаётся ключом --zip-url)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
