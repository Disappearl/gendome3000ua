// Пробные данные — только для просмотра страницы в браузере (index.html?mock).
(function () {
  const now = Date.now() / 1000, H = 3600, D = 86400;
  let seed = 7; const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  const dayStart = t => { const d = new Date(t * 1000); d.setHours(0, 0, 0, 0); return d.getTime() / 1000; };
  const outages = [];
  for (let i = 12; i >= 0; i--) {
    const base = dayStart(now) - i * D, n = rnd() < .25 ? 0 : 1 + Math.floor(rnd() * 3);
    for (let k = 0; k < n; k++) {
      const s = base + (2 + k * 7 + rnd() * 5) * H, e = s + (0.5 + rnd() * 3.5) * H;
      if (e > now) continue;
      const a = 70 + Math.floor(rnd() * 30);
      outages.push({ start: s, end: e, soc_start: a, soc_end: a - Math.round((e - s) / H * 9), kwh: +((e - s) / H * 0.19).toFixed(2), note: "" });
    }
  }
  outages.push({ start: now - 47 * 60, end: null, soc_start: 88, soc_end: null, kwh: 0.15, note: "идёт сейчас" });
  const hist = [];
  let soc = 80;
  for (let t = now - 7 * D; t <= now; t += 60) {
    const off = outages.some(o => t >= o.start && t <= (o.end ?? now));
    const out = 160 + 60 * Math.sin(t / 5000) + rnd() * 25;
    soc = off ? Math.max(5, soc - out / 60 / 30) : Math.min(100, soc + (soc < 100 ? 0.4 : 0));
    const inp = off ? 0 : out + (soc < 100 ? 1300 : 0);
    hist.push([t, Math.round(soc), Math.round(inp), Math.round(out), off ? 0 : 1, off ? null : Math.round(226 + 6 * Math.sin(t / 5000) - (Math.abs(t - (now - 3 * H)) < 900 ? 40 : 0))]);
  }
  const hours = [];
  for (let t = dayStart(now) - 20 * D; t < now; t += H) {
    const off = outages.filter(o => o.start < t + H && (o.end ?? now) > t).reduce((s, o) => s + Math.min(o.end ?? now, t + H) - Math.max(o.start, t), 0) / H;
    const out = 150 + 80 * rnd() + (new Date(t * 1000).getHours() > 18 ? 90 : 0);
    hours.push({ t, out, grid: out * (1 - off) + 300 * rnd(), batt: out * off, peak: out * 1.6, current: t + H > now });
  }
  let S = { notify: true, sound: true, low_warn: 20, hibernate: true, hibernate_at: 10, hibernate_delay: 60, tg: true, tg_token: "123:abc", tg_chat: "5551234", alerts: true, alert_load: 90, alert_temp: 45, alert_volt_low: 200, alert_volt_high: 250, tg_commands: true, tg_daily: true, tg_daily_hour: 21, tariff: 4.32, group: "2.1", sched_warn: 30, act_power_saver: false, act_brightness: 0, act_close: "", act_cmd_off: "", act_cmd_on: "", sched_source: "oem", tg_quiet: true, tg_quiet_from: 23, tg_quiet_to: 7, tg_monthly: true, sched_shift: 1, tg_sched_card: true, sched_groups: "4.1", offset_x: 0 };
  const P = v => Promise.resolve(v);
  window.MOCK_API = {
    live: () => P(location.search.includes("fault") ? { online: true, soc: 70, input_w: 900, output_w: 180, grid: true, grid_v: 182, faults: ["Пониженное напряжение на входе переменного тока (в сети 182 В)"], cells: [], loads: [] } : location.search.includes("grid") ? { online: true, status: "", soc: 62, input_w: 1400, output_w: 180, minutes: 95, charging: true, grid: true, solar_w: 0,
      grid_v: 230, grid_hz: 50, batt_v: 53.2, batt_w: 1200, temp_batt: 30, temp_cell_lo: 29, temp_cell_hi: 32, temp_inv: 47, cell_min: 3404, cell_max: 3411, out_ac: 180, out_dc: 0, out_usb: 0, ago: 4,
      left_min: 470, avg_w: 180, next_off: now + 0.8 * H, off_end: now + 4.8 * H, off_soc: 78, charge_margin: -15, back_at: null, margin_min: null, loads: [],
      cells: [3404, 3406, 3405, 3411, 3407, 3405, 3406, 3408, 3404, 3405, 3407, 3409, 3406, 3405, 3404, 3406] } : { online: true, status: "", soc: 88, input_w: 0, output_w: 184, minutes: 572, charging: false, grid: false, solar_w: 0,
      grid_v: null, grid_hz: null, batt_v: 54.1, batt_w: 190, temp_batt: 30, temp_cell_lo: 29, temp_cell_hi: 32, temp_inv: 47,
      cell_min: 3404, cell_max: 3411, out_ac: 184, out_dc: 0, out_usb: 0, ago: 4, left_min: 590, avg_w: 190, next_off: null, back_at: now + 2.5 * H, margin_min: -40, loads: [{ t: now - 600, w: 900 }],
      cells: [3404, 3406, 3405, 3411, 3407, 3405, 3406, 3408, 3404, 3405, 3407, 3409, 3406, 3405, 3404, 3406] }),
    history: h => P({ now, since: now - h * H, rows: hist.filter(r => r[0] >= now - h * H), outages }),
    outages: () => P({ now, folder: "C:\\Users\\user\\Documents\\Станция Gendome", items: outages, first: now - 11.5 * D, weeks: [
      { monday: "2026-11-30", partial: true, off_s: 9.5 * H, count: 4, longest_s: 3.5 * H, plan_s: 12 * H, outside: 1, outside_s: 0.7 * H, start_delay: 4, end_delay: -12, missed: 0, planned: 3 },
      { monday: "2026-11-23", partial: false, off_s: 21 * H, count: 9, longest_s: 4 * H, plan_s: 24 * H, outside: 0, outside_s: 0.2 * H, start_delay: 1, end_delay: 18, missed: 1, planned: 8 },
      { monday: "2026-11-16", partial: true, off_s: 6 * H, count: 2, longest_s: 4 * H, plan_s: null, outside: 0, outside_s: 0, start_delay: null, end_delay: null, missed: 0, planned: 0 }],
      sched: Object.fromEntries([0, 1, 2, 3, 4, 5].map(i => { const x = new Date((now - i * D) * 1000); return [`${x.getFullYear()}-${String(x.getMonth() + 1).padStart(2, "0")}-${String(x.getDate()).padStart(2, "0")}`, [[180, 420], [600, 840]]]; })) }),
    usage: () => P({ now, hours, folder: "", load_step: 300, loads: [{ start: now - 5 * H, end: now - 4.8 * H, w: 1850, wh: 370 }, { start: now - 2 * H, end: now - 1.2 * H, w: 620, wh: 496 }, { start: now - 30 * H, end: now - 29.5 * H, w: 2100, wh: 1050 }] }),
    schedule_refresh: () => P({ ok: true, days: [] }),
    settings_get: () => P({ ...S }), settings_save: d => { S = { ...S, ...d }; return P(true); }, ble_set: off => { S.ble_off = !!off; return P(S.ble_off); }, faults: () => P([{ text: "Пониженное напряжение на входе переменного тока (в сети 182 В)", t: now - 600, end: null }, { text: "Нагрузка близка к пределу", t: now - 30 * H, end: now - 30 * H + 240 }]),
    tg_find: () => P({ chats: [{ id: "5551234", name: "Тест (@test)" }, { id: "777", name: "Чужой" }], error: "" }), tg_test: () => P({ ok: true, error: "" }),
    demo_toast: () => P(true), open_folder: () => P(true), pending_tab: () => P(null),
    battery: () => P({ points: [1, 2, 3, 4, 5].map(i => ({ t: now - (6 - i) * 2 * D, used: 8 + i * 3, wh: (8 + i * 3) * (22 - i * .2), whpp: 22 - i * .2 })), whpp: 21.4, n: 5, usable_kwh: 2.14, health: { pct: 96, first_kwh: 2.16, last_kwh: 2.08, n: 5 } }),
    schedule_get: () => P({ available: true, shift: 1, source: "oem", sources: [["oem", "Одесская область (ДТЭК)"]], group: "2.1", groups: ["1.1", "1.2", "2.1", "2.2", "3.1", "3.2", "4.1", "4.2", "5.1", "5.2", "6.1", "6.2"], now,
      days: [{ date: "", label: "Сегодня", known: true, intervals: [[480, 720], [1110, 1350]], updated: null, text: "08:00–12:00, 18:30–22:30" },
             { date: "", label: "Завтра", known: false, intervals: null, updated: null, text: "" }] }),
    schedule_upload: (u, day) => P(day ? { ok: true, label: "завтра" } : { ok: false, need_date: true }),
    actions_info: () => P({ available: true, power: true, brightness: 70 }),
    update_info: () => P({ available: true, version: "1.1.0", online: true }),
    update_check: () => P({ ok: true, newer: true, latest: "1.2.0", notes: "Что нового: пример" }),
    update_online: () => P({ ok: true, version: "1.2.0" }), update_from_file: () => P({ ok: false, cancel: true }), restart_window: () => P(true),
  };
})();
