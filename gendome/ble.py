"""Подключение к станции и поток регистров. Только чтение: в станцию ничего не пишется."""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Callable

from bleak import BleakClient, BleakScanner

from .protocol import NAME_PREFIX, NOTIFY_UUID, Assembler, parse_registers

log = logging.getLogger(__name__)
SILENCE_SEC = 45        # столько без посылок в одном подключении — переподключаемся
PAUSED = "Отключено от станции — к ней можно подключиться с телефона"
NO_DATA_HINT = ("Станция на связи, но не присылает данные. Открой приложение Gendome на телефоне, "
                "дождись показаний и закрой его — после этого данные пойдут сюда")


class NoData(RuntimeError):
    """Подключились, но станция не шлёт показаний (только приветственную посылку)."""


class Station:
    """Держит соединение, собирает регистры в self.regs, при обрыве переподключается.

    remember — файл, где запоминается адрес своей станции: вторая Gendome поблизости (у соседа)
    не должна подменить показания. «Переподключить» (kick(forget=True)) забывает адрес и ищет заново.
    """

    def __init__(self, address: str | None = None,
                 on_update: Callable[[dict[int, int]], None] | None = None,
                 on_status: Callable[[str], None] | None = None,
                 remember: Path | None = None):
        self.remember = remember
        self.address = address or self._recall()
        self.name: str | None = None
        self.regs: dict[int, int] = {}
        self.updated_at: float = 0.0
        self.on_update = on_update or (lambda r: None)
        self.on_status = on_status or (lambda s: None)
        self._stop = asyncio.Event()
        self._kick = asyncio.Event()
        self._memorized: str | None = None
        self.no_data = 0               # подряд подключений без показаний
        self.paused = False            # отключились сами: станцию не ищем и не держим

    def _recall(self) -> str | None:
        try:
            return self.remember.read_text(encoding="utf-8").strip() or None if self.remember else None
        except OSError:
            return None

    def _memorize(self, addr: str) -> None:
        if not self.remember or self._memorized == addr:
            return
        self._memorized = addr
        try:
            if self._recall() != addr:
                self.remember.parent.mkdir(parents=True, exist_ok=True)
                self.remember.write_text(addr, encoding="utf-8")
        except OSError:
            pass

    async def _find(self) -> str | None:
        self.on_status("Ищу станцию…")
        found = await BleakScanner.discover(timeout=8.0, return_adv=True)
        best, best_rssi, others = None, -999, 0
        for dev, adv in found.values():
            name = adv.local_name or dev.name or ""
            if not name.startswith(NAME_PREFIX):
                continue
            if self.address is not None and dev.address != self.address:
                others += 1
                continue
            rssi = adv.rssi if adv.rssi is not None else -200
            if best is None or rssi > best_rssi:       # несколько станций — берём ту, что ближе
                best, best_rssi, self.name = dev.address, rssi, name
        if best is None and others:
            log.info("other Gendome stations nearby: %d, waiting for the remembered one", others)
        return best

    def stop(self) -> None:
        self._stop.set()
        self._kick.set()

    def pause(self, on: bool) -> None:
        """Отключиться от станции (и не подключаться, пока не попросят) или подключиться снова."""
        if on == self.paused:
            return
        self.paused = on
        self.regs.clear()
        self.updated_at = 0.0
        self._kick.set()

    def kick(self, forget: bool = False) -> None:
        """Разорвать текущее подключение и подключиться заново (вызывать из петли asyncio)."""
        if forget:
            self.address = None
            if self.remember:
                try:
                    self.remember.unlink(missing_ok=True)
                except OSError:
                    pass
        self.regs.clear()
        self.updated_at = 0.0
        self._kick.set()

    async def run(self) -> None:
        delay = 3.0
        while not self._stop.is_set():
            kicked = False
            try:
                self._kick.clear()
                if self.paused:
                    self.on_status(PAUSED)
                    await self._kick.wait()           # ждём «подключиться» или выход
                    continue
                addr = await self._find()
                if self.paused or self._stop.is_set():
                    continue
                if addr is None:
                    self.on_status("Станция не найдена — включён ли Bluetooth на станции и на ПК?")
                    await self._sleep(10)
                    continue
                self.address = addr
                await self._session(addr)
                kicked = self._kick.is_set()
                delay = 3.0
            except NoData:
                self.no_data += 1
                log.warning("connected, but no data from the station (%d in a row)", self.no_data)
                self.on_status(NO_DATA_HINT)
                # не держим станцию занятой: телефону нужно окно, чтобы подключиться
                await self._sleep(20 if self.no_data < 3 else 60)
                continue
            except (Exception, asyncio.CancelledError) as e:  # noqa: BLE001 — WinRT бросает и CancelledError
                log.warning("ble error: %r", e)
                self.on_status(f"Связь потеряна: {e}" if str(e) else "Связь потеряна")
            if kicked:
                continue
            await self._sleep(delay)
            delay = min(delay * 2, 30)

    async def _sleep(self, sec: float) -> None:
        """Ждёт sec секунд; раньше — если просят остановиться или переподключиться."""
        try:
            await asyncio.wait_for(self._kick.wait(), sec)
        except asyncio.TimeoutError:
            pass

    async def _session(self, addr: str) -> None:
        asm = Assembler()
        disconnected = asyncio.Event()
        last_rx = time.time()          # своё на каждое подключение: старое молчание не рвёт новое
        got = False

        def on_notify(_char, data: bytearray) -> None:
            nonlocal last_rx, got
            try:
                msg = asm.feed(bytes(data))
                if msg is None:
                    return
                regs = parse_registers(msg)
            except Exception:  # noqa: BLE001 — битая посылка не должна ронять подключение
                log.exception("bad packet")
                return
            if regs:
                got = True
                self.no_data = 0
                last_rx = time.time()
                self.regs.update(regs)
                self.updated_at = last_rx
                self._memorize(addr)
                self.on_update(dict(self.regs))

        self.on_status("Подключаюсь…")
        async with BleakClient(addr, timeout=20.0,
                               disconnected_callback=lambda _c: disconnected.set()) as client:
            await client.start_notify(NOTIFY_UUID, on_notify)
            self.on_status(f"Подключено: {self.name or addr}")
            while not self._kick.is_set() and not disconnected.is_set():
                await self._sleep(1)
                if time.time() - last_rx > SILENCE_SEC:
                    if not got:
                        raise NoData()
                    raise RuntimeError("станция перестала присылать данные")
            if client.is_connected:
                try:
                    await client.stop_notify(NOTIFY_UUID)
                except Exception:  # noqa: BLE001
                    pass
