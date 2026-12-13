"""Сообщения в Telegram через своего бота пользователя (sendMessage, sendPhoto, getUpdates, getFile)."""
from __future__ import annotations

import json
import logging
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid

log = logging.getLogger(__name__)
API = "https://api.telegram.org/bot{token}/{method}"


def _call(token: str, method: str, params: dict | None = None, timeout: float = 15) -> dict:
    token = token.strip()
    if not re.fullmatch(r"\d+:[\w-]+", token):     # иначе токен попал бы в текст ошибки и в журнал
        raise ValueError("токен бота выглядит неправильно — скопируй его у @BotFather целиком")
    data = urllib.parse.urlencode(params or {}).encode()
    req = urllib.request.Request(API.format(token=token, method=method), data=data)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _error(e: Exception) -> str:
    if isinstance(e, urllib.error.HTTPError):
        try:
            return json.loads(e.read().decode("utf-8")).get("description") or f"ошибка {e.code}"
        except Exception:  # noqa: BLE001
            return f"ошибка {e.code}"
    if isinstance(e, (urllib.error.URLError, TimeoutError, OSError)):
        return "нет связи с Telegram"
    return str(e)


# Кнопки под полем ввода: то же, что команды, только нажимать удобнее.
BUTTONS = [["🔋 Статус", "📅 График"], ["📊 Сегодня", "📈 Заряд за сутки"], ["📆 Неделя", "🗓 Месяц", "🔌 Включения"]]
KEYBOARD = json.dumps({"keyboard": BUTTONS, "resize_keyboard": True, "is_persistent": True}, ensure_ascii=False)


def send(token: str, chat: str, text: str, timeout: float = 15, *, silent: bool = False,
         keyboard: bool = False) -> tuple[bool, str]:
    try:
        params = {"chat_id": str(chat).strip(), "text": text}
        if silent:
            params["disable_notification"] = "true"
        if keyboard:
            params["reply_markup"] = KEYBOARD
        r = _call(token, "sendMessage", params, timeout)
        return bool(r.get("ok")), r.get("description", "")
    except Exception as e:  # noqa: BLE001
        return False, _error(e)


def send_photo(token: str, chat: str, png: bytes, caption: str = "", timeout: float = 30, *,
               silent: bool = False) -> tuple[bool, str]:
    """Картинка (PNG) в чат."""
    token = token.strip()
    if not re.fullmatch(r"\d+:[\w-]+", token):
        return False, "токен бота выглядит неправильно"
    bound = "----gendome" + uuid.uuid4().hex
    nl = "\r\n"
    parts = []
    for k, v in (("chat_id", str(chat).strip()), ("caption", caption[:1024]),
                 ("disable_notification", "true" if silent else "")):
        if v:
            parts.append(f'--{bound}{nl}Content-Disposition: form-data; name="{k}"{nl}{nl}{v}{nl}'.encode())
    parts.append(f'--{bound}{nl}Content-Disposition: form-data; name="photo"; filename="chart.png"{nl}'
                 f'Content-Type: image/png{nl}{nl}'.encode() + png + f"{nl}--{bound}--{nl}".encode())
    req = urllib.request.Request(API.format(token=token, method="sendPhoto"), data=b"".join(parts),
                                 headers={"Content-Type": f"multipart/form-data; boundary={bound}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            r = json.loads(resp.read().decode("utf-8"))
        return bool(r.get("ok")), r.get("description", "")
    except Exception as e:  # noqa: BLE001
        return False, _error(e)


def send_photo_async(token: str, chat: str, png: bytes, caption: str = "", silent: bool = False) -> None:
    def run():
        ok, err = send_photo(token, chat, png, caption, silent=silent)
        if not ok:
            log.warning("telegram photo: %s", err)
    threading.Thread(target=run, daemon=True).start()


def send_async(token: str, chat: str, text: str, silent: bool = False) -> None:
    def run():
        ok, err = send(token, chat, text, silent=silent)
        if not ok:
            log.warning("telegram: %s", err)
    threading.Thread(target=run, daemon=True).start()


def chat_label(chat: dict) -> str:
    """Как показать чат человеку: имя, @ник, для групп — «группа»."""
    name = " ".join(x for x in (chat.get("first_name"), chat.get("last_name")) if x) or chat.get("title") or ""
    if chat.get("username"):
        name = f"{name} (@{chat['username']})" if name else "@" + chat["username"]
    if chat.get("type") in ("group", "supergroup", "channel"):
        name = f"группа «{name}»" if name else "группа"
    return name or "без имени"


def find_chats(token: str) -> tuple[list[tuple[str, str]], str]:
    """Все чаты, которые писали боту (новые первыми): [(id, как показать)], ошибка."""
    try:
        r = _call(token, "getUpdates")
    except Exception as e:  # noqa: BLE001
        return [], _error(e)
    if not r.get("ok"):
        return [], r.get("description", "ошибка")
    out: list[tuple[str, str]] = []
    for upd in reversed(r.get("result", [])):
        msg = upd.get("message") or upd.get("edited_message") or {}
        chat = msg.get("chat") or {}
        if "id" in chat and str(chat["id"]) not in (c for c, _ in out):
            out.append((str(chat["id"]), chat_label(chat)))
    return out, ""


# ---------------------------------------------------------------- приём команд и картинок
FILE_API = "https://api.telegram.org/file/bot{token}/{path}"
MAX_PHOTO = 8 * 1024 * 1024
COMMAND_AGE = 180            # команды старше трёх минут не выполняем (накопились, пока ПК был выключен)


def download(token: str, file_id: str, timeout: float = 20) -> bytes:
    """Файл, присланный боту (картинка графика)."""
    info = _call(token, "getFile", {"file_id": file_id}, timeout)
    path = info["result"]["file_path"]
    with urllib.request.urlopen(FILE_API.format(token=token.strip(), path=urllib.parse.quote(path)),
                                timeout=timeout) as resp:
        return resp.read(MAX_PHOTO + 1)[:MAX_PHOTO]


class Poller(threading.Thread):
    """Слушает бота (долгий опрос getUpdates — один запрос раз в ~25 с) и отвечает только своему чату.

    settings() -> (включено, токен, чат); on_text(текст) -> ответ | (PNG, подпись) | None; on_photo(байты, подпись) -> ответ | None;
    remember(чат, имя) — кто писал боту последним (для кнопки «Найти мой чат», пока опрос занят этим потоком).
    """

    def __init__(self, settings, on_text, on_photo, remember=None):
        super().__init__(daemon=True)
        self.settings, self.on_text, self.on_photo, self.remember = settings, on_text, on_photo, remember
        self._halt = threading.Event()
        self._offset: int | None = None
        self._token = ""

    def stop(self) -> None:
        self._halt.set()

    def run(self) -> None:
        import time
        wait = 5.0
        while not self._halt.is_set():
            try:
                on, token, chat = self.settings()
                if not (on and token and chat):
                    self._halt.wait(5)
                    continue
                if token != self._token:           # сменили бота — начинаем с чистого листа
                    self._token, self._offset = token, None
                params = {"timeout": 25, "allowed_updates": json.dumps(["message"])}
                if self._offset is not None:
                    params["offset"] = self._offset
                r = _call(token, "getUpdates", params, timeout=40)
                wait = 5.0
                for upd in r.get("result", []):
                    self._offset = upd["update_id"] + 1
                    try:
                        self._handle(token, str(chat).strip(), upd.get("message") or {}, time.time())
                    except Exception:  # noqa: BLE001 — одно кривое сообщение не останавливает опрос
                        log.exception("telegram message")
            except urllib.error.HTTPError as e:
                # 409 — бота опрашивает кто-то ещё (кнопка «Найти мой чат»), 401 — токен неверный
                self._halt.wait({409: 5, 401: 300, 404: 300}.get(e.code, wait))
            except Exception as e:  # noqa: BLE001 — нет сети и т. п.
                log.debug("telegram poll: %s", _error(e))
                self._halt.wait(wait)
                wait = min(wait * 2, 120)

    def _handle(self, token: str, chat: str, msg: dict, now: float) -> None:
        who = msg.get("chat") or {}
        if "id" not in who:
            return
        if self.remember:
            self.remember(str(who["id"]), chat_label(who))
        if str(who["id"]) != chat:                 # чужим не отвечаем
            return
        age = now - float(msg.get("date") or now)
        reply = None
        photo = msg.get("photo")
        doc = msg.get("document") or {}
        if photo or str(doc.get("mime_type", "")).startswith("image/"):
            size = (photo[-1].get("file_size") if photo else doc.get("file_size")) or 0
            if size > MAX_PHOTO:
                reply = "Картинка слишком большая."
            else:
                data = download(token, photo[-1]["file_id"] if photo else doc["file_id"])
                reply = self.on_photo(data, msg.get("caption") or "")
        elif msg.get("text") and age <= COMMAND_AGE:
            reply = self.on_text(msg["text"].strip())
        if isinstance(reply, tuple):               # (PNG, подпись) — ответ картинкой
            ok, err = send_photo(token, chat, reply[0], reply[1])
            if not ok:
                log.warning("telegram photo: %s", err)
        elif reply:
            ok, err = send(token, chat, reply, keyboard=True)
            if not ok:
                log.warning("telegram reply: %s", err)
