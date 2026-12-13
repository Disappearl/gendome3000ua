"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const DAY = 86400, HOUR = 3600;
let API = null;

// ---------------------------------------------------------------- форматирование
const pad2 = n => String(n).padStart(2, "0");
const fmtMin = m => { if (!m) return "—"; const h = Math.floor(m / 60), mm = m % 60; return h ? `${h} ч ${pad2(mm)} м` : `${mm} м`; };
const fmtDur = s => { s = Math.max(0, Math.round(s)); const m = Math.floor(s / 60), h = Math.floor(m / 60);
  if (h >= 100) return `${h} ч`; if (h) return `${h} ч ${pad2(m % 60)} м`; return m ? `${m} м` : `${s} с`; };
const kwh = wh => (wh / 1000).toLocaleString("ru-RU", { minimumFractionDigits: wh < 10000 ? 2 : 1, maximumFractionDigits: wh < 10000 ? 2 : 1 });
const W = v => v == null ? "—" : `${Math.round(v)} W`;
const hm = t => { const d = new Date(t * 1000); return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`; };
const WD = ["вс", "пн", "вт", "ср", "чт", "пт", "сб"];
const dm = t => { const d = new Date(t * 1000); return `${pad2(d.getDate())}.${pad2(d.getMonth() + 1)}`; };
const dayStart = t => { const d = new Date(t * 1000); d.setHours(0, 0, 0, 0); return d.getTime() / 1000; };
const dayKey = t => dayStart(t);
// сутки по календарю, а не «минус 86400 с»: в день перевода часов в сутках 23 или 25 часов
const dayAdd = (t, n) => { const d = new Date(t * 1000); d.setDate(d.getDate() + n); return d.getTime() / 1000; };
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
function niceMax(v, min) { v = Math.max(v, min); const p = Math.pow(10, Math.floor(Math.log10(v))); for (const m of [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10]) if (m * p >= v) return m * p; return 10 * p; }
const tip = $("#tip");
function showTip(html, x, y) {
  tip.innerHTML = html; tip.style.opacity = 1;
  const r = tip.getBoundingClientRect();
  let left = x + 14, top = y - r.height - 12;
  if (left + r.width > innerWidth - 8) left = x - r.width - 14;
  if (top < 8) top = y + 16;
  tip.style.left = left + "px"; tip.style.top = top + "px";
}
const hideTip = () => tip.style.opacity = 0;

// ---------------------------------------------------------------- вкладки
let current = "overview";
function show(tab) {
  if (!$("#tab-" + tab)) tab = "overview";
  current = tab;
  $$(".tab").forEach(s => s.classList.toggle("on", s.id === "tab-" + tab));
  $$("nav a").forEach(a => a.classList.toggle("on", a.dataset.tab === tab));
  if (location.hash !== "#" + tab) history.replaceState(null, "", "#" + tab);
  loadTab();
}
window.addEventListener("hashchange", () => show(location.hash.slice(1)));
function loadTab() {
  if (!API) return;
  if (current === "overview") loadOverviewChart();
  if (current === "outages") loadOutages();
  if (current === "usage") loadUsage();
  if (current === "battery") loadBattery();
  if (current === "settings") loadSettings();
}

// ---------------------------------------------------------------- обзор: живые данные
let LIVE = {};
async function loadFaults() {
  if (!API.faults) return;
  const list = await API.faults();
  $("#faults-card").hidden = !list.length;
  const t = s => new Date(s * 1000).toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
  const hm = s => new Date(s * 1000).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
  $("#faults-list").innerHTML = list.map(f => `<div class="fault-row${f.end ? "" : " on"}"><span class="when">${t(f.t)}${f.end ? "–" + hm(f.end) : " · сейчас"}</span><span class="txt">${esc(f.text)}</span></div>`).join("");
}
async function refreshLive() {
  const d = await API.live();
  const conn = $("#conn");
  conn.className = "conn " + (d.paused ? "paused" : d.online ? "ok" : "bad");
  const cb = $("#conn-btn");
  cb.textContent = d.paused ? "Подключиться к станции" : "Отключиться от станции";
  cb.onclick = async () => { cb.disabled = true; await API.ble_set(!d.paused); S.ble_off = !d.paused; cb.disabled = false; refreshLive && refreshLive(); };
  $("#conn-text").textContent = d.online ? (d.ago != null && d.ago > 30 ? `Обновлено ${d.ago} с назад` : "Станция на связи") : (d.status || "Нет связи");
  const fb = $("#fault-bar"), fl = d.faults || [];
  fb.hidden = !fl.length;
  if (fl.length) fb.innerHTML = `<b>Станция сообщает:</b>${fl.map(esc).join("; ")}`;
  if (fl.join() !== refreshLive._f) { refreshLive._f = fl.join(); loadFaults(); }
  const hero = $(".hero");
  const soc = d.soc ?? 0;
  $("#soc").textContent = d.soc != null ? `${d.soc}%` : "—";
  $("#ring").style.strokeDashoffset = 314.16 * (1 - soc / 100);
  hero.classList.toggle("off", d.grid === false);
  hero.classList.toggle("low", d.grid === false && soc <= 20);
  const pill = $("#grid-pill");
  pill.className = "pill " + (d.grid ? "on" : d.grid === false ? "off" : "");
  $("#grid-text").textContent = !d.online ? "Нет данных" : d.grid ? "Свет есть" : "Света нет";
  if (!d.online) { $("#state-title").textContent = "Нет связи со станцией"; $("#state-sub").textContent = d.status || ""; }
  else if (d.grid === false) {
    const m = d.left_min || d.minutes;
    $("#state-title").textContent = "Работает от батареи";
    $("#state-sub").textContent = (m ? `Хватит примерно до ${hm(Date.now() / 1000 + m * 60)} (${fmtMin(m)})` : "Время работы считается…") +
      (d.back_at ? ` · по графику свет дадут около ${hm(d.back_at)}` : "") +
      (d.margin_min == null ? "" : d.margin_min >= 0 ? ` · до включения хватит, запас ${fmtMin(d.margin_min) === "—" ? "впритык" : fmtMin(d.margin_min)}`
        : ` · до включения НЕ хватит ${fmtMin(-d.margin_min)}`);
    $("#state-sub").classList.toggle("red", d.margin_min != null && d.margin_min < 0);
  } else {
    const cm = d.charge_margin, charge = d.off_soc != null && cm != null
      ? ` · к нему будет ${d.off_soc} % — ${cm > 0 ? `хватит, запас ${fmtMin(cm)}` : cm === 0 ? "хватит впритык" : `не хватит ${fmtMin(-cm)}`}` : "";
    const extra = (d.next_off ? `По графику отключат в ${hm(d.next_off)}${dayStart(d.next_off) > dayStart(Date.now() / 1000) ? " завтра" : ""}${d.off_end ? ` до ${hm(d.off_end)}` : ""}${charge}` : "") +
      (d.left_min && !charge ? `${d.next_off ? " · " : "Если свет пропадёт — "}запаса на ${fmtMin(d.left_min)}` : "");
    $("#state-sub").classList.toggle("red", cm != null && cm < 0);
    if (d.charging && d.minutes) { $("#state-title").textContent = "Заряжается"; $("#state-sub").textContent = `До 100 % — ${fmtMin(d.minutes)}${extra ? " · " + extra : ""}`; }
    else { $("#state-title").textContent = soc >= 99 ? "Заряжена" : "От сети"; $("#state-sub").textContent = extra || "Нагрузка идёт напрямую от сети"; }
  }
  LIVE = d;
  if (current === "battery") drawCells();
  $("#in-w").textContent = W(d.input_w);
  $("#out-w").textContent = W(d.output_w);
  $("#batt-w").textContent = d.batt_w == null ? "—" : `${d.charging ? "+" : "−"}${d.batt_w} W`;
  $("#batt-w").className = "val " + (d.charging ? "green" : d.grid === false ? "amber" : "");
  $("#st-grid").innerHTML = d.grid ? (d.grid_v ? `${d.grid_v}<small>В</small>` : "есть") : d.grid === false ? "нет" : "—";
  $("#st-grid-sub").textContent = d.grid && d.grid_hz ? `${d.grid_hz} Гц` : d.grid === false ? "работает батарея" : " ";
  $("#st-out").innerHTML = d.out_ac != null ? `${d.out_ac}<small>W AC</small>` : "—";
  $("#st-out-sub").textContent = `DC ${d.out_dc ?? 0} W · USB ${d.out_usb ?? 0} W${d.solar_w ? ` · солнце ${d.solar_w} W` : ""}`;
  $("#st-temp").innerHTML = d.temp_batt != null ? `${Math.round(d.temp_batt)}<small>°C</small>` : "—";
  $("#st-temp-sub").textContent = d.temp_inv != null ? `батарея · инвертор ${Math.round(d.temp_inv)} °C` : " ";
  $("#st-cells").innerHTML = d.cell_min ? `${d.cell_max - d.cell_min}<small>мВ</small>` : "—";
  $("#st-cells-sub").textContent = d.cell_min ? `разброс · ${(d.cell_min / 1000).toFixed(3)}–${(d.cell_max / 1000).toFixed(3)} В` : " ";
  $("#ov-sub").textContent = d.online && d.batt_v ? `Батарея ${d.batt_v} В · ${d.temp_cell_lo != null ? `ячейки ${Math.round(d.temp_cell_lo)}–${Math.round(d.temp_cell_hi)} °C` : ""}` : "Текущее состояние станции";
}

// ---------------------------------------------------------------- обзор: график
let ovHours = 24;
$$("#ov-range button").forEach(b => b.onclick = () => {
  $$("#ov-range button").forEach(x => x.classList.toggle("on", x === b));
  ovHours = +b.dataset.h; loadOverviewChart();
});
async function loadOverviewChart() {
  const d = await API.history(ovHours);
  lineChart($("#ov-chart"), d.since, d.now, d.rows, d.outages);
}

function timeTicks(t0, t1) {
  const span = t1 - t0, out = [];
  const step = span <= 2 * HOUR ? 15 * 60 : span <= 8 * HOUR ? HOUR : span <= 30 * HOUR ? 3 * HOUR : DAY;
  if (step >= DAY) { for (let t = dayAdd(dayStart(t0), 1); t <= t1; t = dayAdd(t, 1)) out.push([t, `${WD[new Date(t * 1000).getDay()]} ${dm(t)}`]); return out; }
  let t = Math.ceil(t0 / step) * step;
  if (step === 3 * HOUR) { const d = new Date(t0 * 1000); d.setMinutes(0, 0, 0); d.setHours(d.getHours() + 1); t = d.getTime() / 1000;
    while (new Date(t * 1000).getHours() % 3) t += HOUR; }
  for (; t <= t1; t += step) out.push([t, hm(t)]);
  return out;
}

function lineChart(el, t0, t1, rows, outages) {
  const w = el.clientWidth, h = el.clientHeight;
  if (!rows.length) { el.innerHTML = `<div class="empty">Пока нет точек за этот период.<br>Полоска записывает их раз в минуту.</div>`; return; }
  const hasV = rows.some(r => r[5]);
  const VH = hasV ? 74 : 0, VG = hasV ? 22 : 0;          // полоса напряжения сети под основным графиком
  const L = 44, R = 56, T = 10, B = 28, pw = w - L - R, ph = h - T - B - VH - VG;
  // прореживание: не больше ~2 точек на пиксель
  let pts = rows;
  const maxPts = Math.max(200, pw * 1.5);
  if (rows.length > maxPts) {
    const bucket = (t1 - t0) / maxPts, acc = new Map();
    for (const r of rows) { const k = Math.floor((r[0] - t0) / bucket); const a = acc.get(k) || [r[0], 0, 0, 0, 0, null, null];
      a[1] += r[1] ?? 0; a[2] += r[2] ?? 0; a[3] += r[3] ?? 0; a[4]++; a[5] = r[4];
      if (r[5]) a[6] = a[6] == null ? r[5] : Math.min(a[6], r[5]); acc.set(k, a); }
    pts = [...acc.values()].map(a => [a[0], a[1] / a[4], a[2] / a[4], a[3] / a[4], a[5], a[6]]);
  }
  const pmax = niceMax(Math.max(...pts.map(r => Math.max(r[2] ?? 0, r[3] ?? 0))), 500);
  const x = t => L + (t - t0) / (t1 - t0) * pw;
  const ys = v => T + ph - v / 100 * ph, yp = v => T + ph - Math.min(v, pmax) / pmax * ph;
  const vs = pts.map(r => r[5]).filter(Boolean);
  const vlo = Math.min(200, Math.floor((Math.min(...vs) - 5) / 10) * 10), vhi = Math.max(250, Math.ceil((Math.max(...vs) + 5) / 10) * 10);
  const VT = T + ph + VG, yv = v => VT + VH - (Math.min(Math.max(v, vlo), vhi) - vlo) / (vhi - vlo) * VH;
  const gap = Math.max(10 * 60, (t1 - t0) / maxPts * 3);
  const path = (idx, yf) => { let s = "", prev = null;
    for (const r of pts) { if (r[idx] == null) { prev = null; continue; }
      s += (prev == null || r[0] - prev > gap ? "M" : "L") + x(r[0]).toFixed(1) + "," + yf(r[idx]).toFixed(1); prev = r[0]; }
    return s; };
  let svg = `<svg viewBox="0 0 ${w} ${h}"><defs><linearGradient id="socArea" x1="0" y1="0" x2="0" y2="1">
    <stop offset="0" stop-color="#5ed682" stop-opacity=".2"/><stop offset="1" stop-color="#5ed682" stop-opacity="0"/></linearGradient></defs>`;
  for (const o of outages) { const a = Math.max(o.start, t0), b = Math.min(o.end ?? t1, t1);
    if (b > a) svg += `<rect x="${x(a)}" y="${T}" width="${Math.max(2, x(b) - x(a))}" height="${ph}" fill="#ffb84d" fill-opacity=".1" stroke="#ffb84d" stroke-opacity=".25"/>`; }
  for (let i = 0; i <= 4; i++) { const y = T + ph - i * ph / 4;
    svg += `<line class="gridline" x1="${L}" x2="${L + pw}" y1="${y}" y2="${y}"/>
      <text x="${L - 8}" y="${y + 4}" text-anchor="end">${i * 25}%</text>
      <text x="${L + pw + 8}" y="${y + 4}">${Math.round(pmax * i / 4)}${i === 4 ? " W" : ""}</text>`; }
  for (const [t, lab] of timeTicks(t0, t1)) svg += `<text x="${x(t)}" y="${h - 8}" text-anchor="middle">${lab}</text>`;
  if (hasV) {
    for (const v of [vlo, 230, vhi]) svg += `<line class="gridline" x1="${L}" x2="${L + pw}" y1="${yv(v)}" y2="${yv(v)}"${v === 230 ? ' stroke-dasharray="4 4"' : ""}/>
      <text x="${L + pw + 8}" y="${yv(v) + 4}">${v}${v === vhi ? " В" : ""}</text>`;
    for (const v of [207, 253]) if (v > vlo && v < vhi) svg += `<line x1="${L}" x2="${L + pw}" y1="${yv(v)}" y2="${yv(v)}" stroke="#ff6b5e" stroke-opacity=".35" stroke-dasharray="2 4"/>`;
    svg += `<text x="${L - 8}" y="${VT + VH / 2 + 4}" text-anchor="end">Сеть</text>`;
    svg += `<path d="${path(5, yv)}" stroke="var(--violet)" stroke-width="1.6"/>`;
  }
  // площадь заряда
  let area = "", seg = [];
  const flush = () => { if (seg.length > 1) area += `M${x(seg[0][0])},${T + ph}` + seg.map(r => `L${x(r[0]).toFixed(1)},${ys(r[1]).toFixed(1)}`).join("") + `L${x(seg[seg.length - 1][0])},${T + ph}Z`; seg = []; };
  let prev = null;
  for (const r of pts) { if (r[1] == null || (prev != null && r[0] - prev > gap)) flush(); if (r[1] != null) seg.push(r); prev = r[0]; }
  flush();
  svg += `<path d="${area}" fill="url(#socArea)" stroke="none"/>`;
  svg += `<path d="${path(3, yp)}" stroke="var(--blue)" stroke-width="1.6" stroke-opacity=".9"/>`;
  svg += `<path d="${path(2, yp)}" stroke="var(--amber)" stroke-width="1.6" stroke-opacity=".9"/>`;
  svg += `<path d="${path(1, ys)}" stroke="var(--green)" stroke-width="2.2"/>`;
  svg += `<g id="hover" style="display:none"><line id="hv-line" y1="${T}" y2="${T + ph}" stroke="#fff" stroke-opacity=".25"/>
    <circle id="hv-s" r="4" fill="var(--green)" stroke="#141414" stroke-width="2"/><circle id="hv-i" r="3.5" fill="var(--amber)" stroke="#141414" stroke-width="2"/>
    <circle id="hv-o" r="3.5" fill="var(--blue)" stroke="#141414" stroke-width="2"/>
    ${hasV ? `<line id="hv-vline" y1="${VT}" y2="${VT + VH}" stroke="#fff" stroke-opacity=".25"/><circle id="hv-v" r="3.5" fill="var(--violet)" stroke="#141414" stroke-width="2"/>` : ""}</g>
    <rect x="${L}" y="${T}" width="${pw}" height="${ph + VG + VH}" fill="transparent" id="hv-area"/></svg>`;
  el.innerHTML = svg;
  const area_ = $("#hv-area", el), g = $("#hover", el);
  area_.onmousemove = e => {
    const bb = el.getBoundingClientRect(), t = t0 + (e.clientX - bb.left - L) / pw * (t1 - t0);
    let lo = 0, hi = pts.length - 1;
    while (hi - lo > 1) { const m = (lo + hi) >> 1; if (pts[m][0] < t) lo = m; else hi = m; }
    const r = Math.abs(pts[lo][0] - t) < Math.abs(pts[hi][0] - t) ? pts[lo] : pts[hi];
    const X = x(r[0]);
    g.style.display = ""; $("#hv-line", el).setAttribute("x1", X); $("#hv-line", el).setAttribute("x2", X);
    if (hasV) { $("#hv-vline", el).setAttribute("x1", X); $("#hv-vline", el).setAttribute("x2", X); }
    for (const [id, idx, f] of [["hv-s", 1, ys], ["hv-i", 2, yp], ["hv-o", 3, yp], ...(hasV ? [["hv-v", 5, yv]] : [])]) {
      const c = $("#" + id, el); if (r[idx] == null) { c.style.display = "none"; continue; }
      c.style.display = ""; c.setAttribute("cx", X); c.setAttribute("cy", f(r[idx])); }
    const off = outages.some(o => r[0] >= o.start && r[0] <= (o.end ?? t1));
    showTip(`<div class="t">${ovHours > 30 ? dm(r[0]) + " " : ""}${hm(r[0])}${off ? " · без света" : ""}</div>
      <div><i style="background:var(--green)"></i>Заряд <b>${r[1] == null ? "—" : Math.round(r[1]) + " %"}</b></div>
      <div><i style="background:var(--amber)"></i>Вход <b>${W(r[2])}</b></div>
      <div><i style="background:var(--blue)"></i>Выход <b>${W(r[3])}</b></div>
      ${hasV ? `<div><i style="background:var(--violet)"></i>Сеть <b>${r[5] ? Math.round(r[5]) + " В" : "—"}</b></div>` : ""}`, e.clientX, e.clientY);
  };
  area_.onmouseleave = () => { g.style.display = "none"; hideTip(); };
}

// ---------------------------------------------------------------- отключения
function clipDur(items, a, b, now) {
  let n = 0, s = 0;
  for (const o of items) { const x = Math.max(o.start, a), y = Math.min(o.end ?? now, b); if (y > x) { n++; s += y - x; } }
  return [n, s];
}
function statCard(label, val, sub, cls = "") {
  return `<div class="card stat"><span class="label">${label}</span><span class="val ${cls}">${val}</span><span class="muted">${sub}</span></div>`;
}
// Сверка с графиком: насколько вовремя выключают и включают, сколько отключений вне графика (за 14 дней).
function matchText(items, sched, now, isoDay, first) {
  const startD = [], endD = [];
  let outside = 0, counted = 0, missed = 0, planned = 0;
  const plans = [];                                   // плановые отрезки в секундах, склеенные через полночь
  for (const [day, iv] of Object.entries(sched)) { const [y, m, dd] = day.split("-").map(Number), base = new Date(y, m - 1, dd).getTime() / 1000;
    for (const [a, b] of iv) plans.push([base + a * 60, base + b * 60]); }
  plans.sort((x, y) => x[0] - y[0]);
  const merged = [];
  for (const p of plans) { const l = merged[merged.length - 1]; if (l && p[0] - l[1] <= 60) l[1] = Math.max(l[1], p[1]); else merged.push([...p]); }
  const since = Math.max(now - 14 * DAY, first ?? 0);   // до первых наблюдений сверять не с чем
  for (const o of items) {
    if (o.start < since || !sched[isoDay(o.start)]) continue;
    counted++;
    const end = o.end ?? now;
    const p = merged.find(p => Math.min(end, p[1]) - Math.max(o.start, p[0]) > 0);
    if (!p) { outside++; continue; }
    p.hit = true;
    if (Math.abs(o.start - p[0]) <= 2 * HOUR) startD.push((o.start - p[0]) / 60);
    if (o.end && Math.abs(o.end - p[1]) <= 2 * HOUR) endD.push((o.end - p[1]) / 60);
  }
  for (const p of merged) if (p[1] < now && p[0] >= since) { planned++; if (!p.hit) missed++; }
  if (!counted && !planned) return "Сверка с графиком появится после первых отключений.";
  const avg = a => a.reduce((s, v) => s + v, 0) / a.length;
  const say = (a, what) => { if (!a.length) return ""; const v = Math.round(avg(a));
    return `${what} в среднем ${Math.abs(v) < 2 ? "минута в минуту" : `на ${Math.abs(v)} мин ${v > 0 ? "позже" : "раньше"} графика`}`; };
  const parts = [say(startD, "выключают"), say(endD, "включают")].filter(Boolean);
  if (outside) parts.push(`вне графика отключений: ${outside}`);
  if (missed) parts.push(`по графику должны были отключить, но свет был: ${missed} из ${planned}`);
  return "Сверка с графиком за 14 дней: " + (parts.join("; ") || "совпадений пока нет") + ".";
}
async function loadOutages() {
  loadSchedule();
  const d = await API.outages(), now = d.now, items = d.items;
  const today = dayStart(now);
  const [n0, s0] = clipDur(items, today, now, now), [n7, s7] = clipDur(items, now - 7 * DAY, now, now),
    [n30, s30] = clipDur(items, now - 30 * DAY, now, now);
  const recent = items.filter(o => (o.end ?? now) >= now - 30 * DAY);
  const longest = recent.reduce((m, o) => (o.end ?? now) - o.start > ((m?.end ?? now) - (m?.start ?? now)) ? o : m, null);
  const word = n => n % 10 === 1 && n % 100 !== 11 ? "раз" : [2, 3, 4].includes(n % 10) && ![12, 13, 14].includes(n % 100) ? "раза" : "раз";
  $("#out-stats").innerHTML =
    statCard("Сегодня", n0 ? fmtDur(s0) : "без отключений", n0 ? `${n0} ${word(n0)}` : "свет был весь день", n0 ? "amber" : "green") +
    statCard("За 7 дней", n7 ? fmtDur(s7) : "0", n7 ? `${n7} ${word(n7)}, в среднем ${fmtDur(s7 / 7)} в день` : "отключений не было") +
    statCard("За 30 дней", n30 ? fmtDur(s30) : "0", n30 ? `${n30} ${word(n30)}` : "отключений не было") +
    statCard("Самое долгое", longest ? fmtDur((longest.end ?? now) - longest.start) : "—",
      longest ? `${dm(longest.start)}, ${hm(longest.start)}–${longest.end ? hm(longest.end) : "сейчас"}` : "за 30 дней");
  // таймлайн за 14 дней
  const days = 14, first = d.first ?? now, sched = d.sched || {};
  const isoDay = t => { const x = new Date(t * 1000); return `${x.getFullYear()}-${pad2(x.getMonth() + 1)}-${pad2(x.getDate())}`; };
  const hasPlan = Array.from({ length: days }, (_, i) => sched[isoDay(dayAdd(today, -i))]).some(Boolean);
  let html = `<div class="tl-axis"><div></div><div><span>00</span><span>06</span><span>12</span><span>18</span><span>24</span></div><div></div></div>`;
  for (let i = 0; i < days; i++) {
    const a = dayAdd(today, -i), b = dayAdd(a, 1), len = b - a;
    const segs = items.filter(o => o.start < b && (o.end ?? now) > a);
    const nodata = b <= dayStart(first);
    const [, sum] = clipDur(items, a, Math.min(b, now), now);
    const dd = new Date(a * 1000);
    const plan = sched[isoDay(a)] || null;
    html += `<div class="tl-row"><div class="tl-day"><b>${i === 0 ? "Сегодня" : i === 1 ? "Вчера" : dm(a)}</b>${i > 1 ? WD[dd.getDay()] : ""}</div><div class="tl-bar ${hasPlan ? "tall" : ""} ${nodata ? "nodata" : ""}">`;
    for (const [p0, p1] of plan || []) html += `<div class="tl-plan" style="left:${p0 / 14.4}%;width:${(p1 - p0) / 14.4}%" data-tip="По графику ${minHM(p0)}–${minHM(p1)}"></div>`;
    for (const o of segs) { const x = Math.max(o.start, a), y = Math.min(o.end ?? now, b);
      html += `<div class="tl-seg ${o.end ? "" : "live"}" style="left:${(x - a) / len * 100}%;width:${(y - x) / len * 100}%"
        data-tip="${hm(o.start)}–${o.end ? hm(o.end) : "сейчас"} · ${fmtDur((o.end ?? now) - o.start)}${o.soc_start != null && o.soc_end != null ? ` · ${o.soc_start} → ${o.soc_end} %` : ""}"></div>`; }
    if (i === 0) html += `<div class="tl-now" style="left:${(now - a) / len * 100}%"></div>`;
    html += `</div><div class="tl-sum ${sum ? "has" : ""}">${nodata ? "нет данных" : sum ? fmtDur(sum) : "—"}</div></div>`;
  }
  $("#out-timeline").innerHTML = html;
  $$("#out-timeline .tl-seg, #out-timeline .tl-plan").forEach(s => { s.onmousemove = e => showTip(s.dataset.tip, e.clientX, e.clientY); s.onmouseleave = hideTip; });
  $("#out-range").textContent = "последние 14 дней";
  $("#out-legend").hidden = !hasPlan;
  $("#out-match").textContent = hasPlan ? matchText(items, sched, now, isoDay, d.first) : "";
  // по неделям
  const weeks = d.weeks || [], hasW = weeks.some(w => w.plan_s != null);
  $("#out-weeks-card").hidden = !weeks.length;
  const dly = v => v == null ? "—" : Math.abs(v) < 2 ? "вовремя" : `${v > 0 ? "+" : "−"}${Math.abs(v)} мин`;
  const wk = w => { const a = new Date(w.monday + "T00:00"), b = new Date(a); b.setDate(b.getDate() + 6);
    return `${pad2(a.getDate())}.${pad2(a.getMonth() + 1)} – ${pad2(b.getDate())}.${pad2(b.getMonth() + 1)}`; };
  $("#out-weeks").innerHTML = `<tr><th>Неделя</th><th>Без света</th><th>Отключений</th>${hasW ? "<th>По графику</th><th>Вне графика</th><th>Выключают</th><th>Включают</th>" : ""}</tr>` +
    weeks.map((w, i) => `<tr class="${i === 0 && w.partial ? "live" : ""}"><td>${wk(w)}${i === 0 ? " (идёт)" : w.partial ? " (не целиком)" : ""}</td>
      <td>${w.off_s ? fmtDur(w.off_s) : "—"}</td><td>${w.count || "—"}</td>
      ${hasW ? `<td>${w.plan_s == null ? "нет графика" : w.plan_s ? fmtDur(w.plan_s) : "—"}</td>
      <td>${w.plan_s == null ? "" : w.outside_s >= 60 ? fmtDur(w.outside_s) + (w.outside ? ` (${w.outside} откл.)` : "") : "—"}</td>
      <td>${w.plan_s == null ? "" : dly(w.start_delay)}</td><td>${w.plan_s == null ? "" : dly(w.end_delay)}</td>` : ""}</tr>`).join("");
  // таблица
  const rows = [...items].reverse();
  $("#out-table").innerHTML = `<tr><th>Дата</th><th>Время</th><th>Длительность</th><th>Заряд</th><th>От батареи</th><th></th></tr>` +
    (rows.length ? rows.map(o => `<tr class="${o.end ? "" : "live"}"><td>${dm(o.start)}, ${WD[new Date(o.start * 1000).getDay()]}</td>
      <td>${hm(o.start)} – ${o.end ? hm(o.end) : "идёт"}</td><td>${fmtDur((o.end ?? now) - o.start)}</td>
      <td>${o.soc_start ?? "—"} → ${o.soc_end ?? (o.end ? "—" : "…")} %</td><td>${o.kwh != null ? o.kwh.toLocaleString("ru-RU") + " кВт·ч" : "—"}</td>
      <td class="note">${esc(o.note)}</td></tr>`).join("")
      : `<tr><td colspan="6" class="muted">Пока пусто — сюда попадёт каждое отключение, которое заметит полоска.</td></tr>`);
  $("#out-path").textContent = `Файл: ${d.folder}\\отключения.csv — открывается в Excel`;
}
$("#out-folder").onclick = () => API.open_folder();

// ---------------------------------------------------------------- график отключений
const minHM = m => `${pad2(Math.floor(m / 60))}:${pad2(m % 60)}`;
async function loadSchedule() {
  const card = $("#sched-card");
  if (!API.schedule_get) { card.hidden = true; return; }
  const d = await API.schedule_get();
  if (!d.available) { card.hidden = true; return; }
  const upd = d.days.map(x => x.updated).filter(Boolean).sort().pop();
  $("#sched-sub").textContent = (d.group ? `Группа ${d.group}` : "Группа не выбрана — укажи её в настройках") +
    (d.source ? " · берётся с сайта сам" : "") + (upd ? ` · обновлён ${upd.slice(8, 10)}.${upd.slice(5, 7)} в ${upd.slice(11)} (Украина)` : "") +
    (d.shift ? ` · часы показаны по ПК (${d.shift > 0 ? "+" : ""}${d.shift} ч к Украине)` : "");
  $("#sched-refresh").hidden = !d.source;
  const nowD = new Date(d.now * 1000), nowMin = nowD.getHours() * 60 + nowD.getMinutes();
  let html = `<div class="tl-axis sched"><div></div><div><span>00</span><span>06</span><span>12</span><span>18</span><span>24</span></div><div></div></div>`;
  d.days.forEach((day, i) => {
    const iv = day.intervals;
    html += `<div class="tl-row sched"><div class="tl-day"><b>${esc(day.label)}</b></div><div class="tl-bar sched ${iv ? "" : "unknown"}">`;
    for (const [a, b] of iv || []) html += `<div class="tl-seg" style="left:${a / 14.4}%;width:${(b - a) / 14.4}%" data-tip="${minHM(a)}–${minHM(b)} · ${fmtDur((b - a) * 60)}"></div>`;
    if (i === 0) html += `<div class="tl-now" style="left:${nowMin / 14.4}%"></div>`;
    html += `</div><div class="tl-sum">${iv ? esc(day.text) : day.known && !d.group ? "выбери группу" : "графика нет"}</div></div>`;
  });
  $("#sched-days").innerHTML = html;
  $$("#sched-days .tl-seg").forEach(s => { s.onmousemove = e => showTip(s.dataset.tip, e.clientX, e.clientY); s.onmouseleave = hideTip; });
}
const schedStatus = (t, cls = "muted") => { const s = $("#sched-status"); s.textContent = t; s.className = "small " + cls; };
async function schedSend(dataUrl, day) {
  schedStatus("Разбираю картинку…");
  let r;
  try { r = await API.schedule_upload(dataUrl, day || null); } catch (e) { r = { ok: false, error: "не получилось" }; }
  $("#sched-ask").hidden = !r.need_date;
  if (r.ok) { schedStatus(`Запомнил график на ${r.label}`, "green"); loadSchedule(); }
  else if (r.need_date) schedStatus("");
  else schedStatus(r.error || "Не получилось", "amber");
}
function schedFile(f) {
  if (!f || !/^image\//.test(f.type)) return schedStatus("Это не картинка", "amber");
  if (f.size > 15e6) return schedStatus("Картинка слишком большая", "amber");
  const fr = new FileReader(); fr.onload = () => schedSend(fr.result); fr.readAsDataURL(f);
}
$("#sched-pick").onclick = () => $("#sched-file").click();
$("#sched-refresh").onclick = async () => {
  schedStatus("Смотрю на сайте…");
  const r = await API.schedule_refresh();
  if (r.ok) { schedStatus(r.days.length ? "График обновлён" : "Изменений нет", "green"); loadSchedule(); loadOutages(); }
  else schedStatus(r.error || "Не получилось", "amber");
};
$("#sched-file").onchange = e => { schedFile(e.target.files[0]); e.target.value = ""; };
$$("#sched-ask button").forEach(b => b.onclick = () => schedSend("", b.dataset.day));
document.addEventListener("paste", e => {
  if (current !== "outages") return;
  const it = [...(e.clipboardData?.items || [])].find(i => i.type.startsWith("image/"));
  if (it) { e.preventDefault(); schedFile(it.getAsFile()); }
});
window.addEventListener("dragover", e => { e.preventDefault(); if (current === "outages") $("#sched-card").classList.add("drag"); });
window.addEventListener("dragleave", e => { if (!e.relatedTarget) $("#sched-card").classList.remove("drag"); });
window.addEventListener("drop", e => { e.preventDefault(); $("#sched-card").classList.remove("drag");
  if (current === "outages") schedFile(e.dataTransfer?.files?.[0]); });

// ---------------------------------------------------------------- батарея
function drawCells() {
  const el = $("#bat-cells"), cells = (LIVE.cells || []).filter(v => v);
  if (!cells.length) { el.innerHTML = `<div class="empty">Напряжения ячеек появятся, когда станция выйдет на связь.</div>`; $("#bat-cells-sub").textContent = ""; return; }
  const lo = Math.min(...cells), hi = Math.max(...cells), w = el.clientWidth, h = el.clientHeight;
  const L = 50, R = 10, T = 14, B = 26, pw = w - L - R, ph = h - T - B;
  const pad = Math.max(10, (hi - lo) * .6), y0 = lo - pad, y1 = hi + pad, y = v => T + ph - (v - y0) / (y1 - y0) * ph;
  let svg = `<svg viewBox="0 0 ${w} ${h}">`;
  for (let i = 0; i <= 3; i++) { const v = y0 + (y1 - y0) * i / 3;
    svg += `<line class="gridline" x1="${L}" x2="${L + pw}" y1="${y(v)}" y2="${y(v)}"/><text x="${L - 8}" y="${y(v) + 4}" text-anchor="end">${(v / 1000).toFixed(3)}</text>`; }
  const bw = pw / cells.length;
  cells.forEach((v, i) => { const x = L + i * bw + bw * .18, c = v === hi ? "var(--amber)" : v === lo ? "var(--blue)" : "var(--green)";
    svg += `<g class="bar" data-i="${i}"><rect x="${L + i * bw}" y="${T}" width="${bw}" height="${ph}" fill="transparent"/>
      <rect x="${x}" y="${y(v)}" width="${bw * .64}" height="${Math.max(1, T + ph - y(v))}" rx="3" fill="${c}" fill-opacity=".85"/>
      <text x="${L + i * bw + bw / 2}" y="${h - 8}" text-anchor="middle">${i + 1}</text></g>`; });
  el.innerHTML = svg + "</svg>";
  $$(".bar", el).forEach(g => { const i = +g.dataset.i;
    g.onmousemove = e => showTip(`<div class="t">Ячейка ${i + 1}</div><div><b>${(cells[i] / 1000).toFixed(3)} В</b></div>`, e.clientX, e.clientY); g.onmouseleave = hideTip; });
  $("#bat-cells-sub").textContent = `Разброс ${hi - lo} мВ — ${hi - lo <= 30 ? "ячейки ровные" : hi - lo <= 80 ? "в пределах нормы" : "заметный, стоит понаблюдать"} (на полном заряде и под нагрузкой разброс больше)`;
}
// Ёмкость по замерам: точки — отдельные отключения, линия — скользящая медиана по трём.
function drawWear(pts, health) {
  const el = $("#bat-wear");
  $("#bat-wear-sub").textContent = !pts.length ? "" : health
    ? `Сейчас ${health.pct} % от первых замеров${health.pct < 80 ? " — заметно меньше, чем было" : ""}. Отдельные точки гуляют от нагрузки и холода — смотри на линию`
    : `Замеров: ${pts.length} — линия появится после четырёх`;
  if (pts.length < 2) { el.innerHTML = `<div class="empty">Нужно хотя бы два замера — они появляются после отключений, за которые уходит 5 % заряда и больше.</div>`; return; }
  const w = el.clientWidth, h = el.clientHeight, L = 50, R = 14, T = 26, B = 26, pw = w - L - R, ph = h - T - B;
  const vals = pts.map(p => p.whpp / 10), hi = Math.max(...vals), lo = Math.min(...vals);
  const y1 = Math.ceil(hi * 1.05 * 2) / 2, y0 = Math.max(0, Math.floor(lo * 0.85 * 2) / 2);
  const t0 = pts[0].t, t1 = Math.max(pts[pts.length - 1].t, t0 + DAY);
  const X = t => L + (t - t0) / (t1 - t0) * pw, Y = v => T + ph - (v - y0) / (y1 - y0) * ph;
  let svg = `<svg viewBox="0 0 ${w} ${h}">`;
  for (let i = 0; i <= 3; i++) { const v = y0 + (y1 - y0) * i / 3;
    svg += `<line class="gridline" x1="${L}" x2="${L + pw}" y1="${Y(v)}" y2="${Y(v)}"/><text x="${L - 8}" y="${Y(v) + 4}" text-anchor="end">${v.toLocaleString("ru-RU", { maximumFractionDigits: 1 })}</text>`; }
  svg += `<text x="${L - 8}" y="9" text-anchor="end" style="font-size:10.5px">кВт·ч</text>`;
  [t0, (t0 + t1) / 2, t1].forEach((t, i) => svg += `<text x="${X(t)}" y="${h - 8}" text-anchor="${["start", "middle", "end"][i]}">${dm(t)}</text>`);
  if (health) svg += `<line class="wear-ref" x1="${L}" x2="${L + pw}" y1="${Y(health.first_kwh)}" y2="${Y(health.first_kwh)}"/>`;
  if (pts.length >= 4) {
    const med = a => { a = [...a].sort((x, y) => x - y); return a[Math.floor(a.length / 2)]; };
    const line = pts.map((p, i) => [X(p.t), Y(med(vals.slice(Math.max(0, i - 2), i + 1)))]);
    svg += `<polyline class="wear-line" points="${line.map(p => p.join(",")).join(" ")}"/>`;
  }
  pts.forEach((p, i) => svg += `<circle class="wear-dot" cx="${X(p.t)}" cy="${Y(vals[i])}" r="3.5" fill-opacity="${pts.length >= 4 ? .45 : 1}" data-i="${i}"/>`);
  el.innerHTML = svg + "</svg>";
  $$(".wear-dot", el).forEach(c => { const p = pts[+c.dataset.i];
    c.onmousemove = e => showTip(`<div class="t">${dm(p.t)}, ${hm(p.t)}</div><div><b>${(p.whpp / 10).toLocaleString("ru-RU", { maximumFractionDigits: 2 })} кВт·ч</b> на 100 %</div><div>ушло ${p.used} %, отдано ${p.wh} Вт·ч</div>`, e.clientX, e.clientY);
    c.onmouseleave = hideTip; });
}
async function loadBattery() {
  drawCells();
  if (!API.battery) return;
  const b = await API.battery(), d = LIVE, pts = b.points || [];
  const num = (v, n = 1) => v.toLocaleString("ru-RU", { minimumFractionDigits: n, maximumFractionDigits: n });
  let health = "—", healthSub = "нужно хотя бы 4 замера";
  if (b.health) { health = `${b.health.pct}<small>%</small>`; healthSub = `от первых замеров (${num(b.health.first_kwh, 2)} → ${num(b.health.last_kwh, 2)} кВт·ч)`; }
  drawWear(pts, b.health);
  $("#bat-stats").innerHTML =
    statCard("Отдаёт на выход", `${num(b.usable_kwh, 2)}<small>кВт·ч</small>`, b.n ? `от 100 до 0 %, по ${b.n} отключениям` : "оценка, уточнится после отключений") +
    statCard("Состояние", health, healthSub) +
    statCard("Температура", d.temp_batt != null ? `${Math.round(d.temp_batt)}<small>°C</small>` : "—",
      d.temp_inv != null ? `инвертор ${Math.round(d.temp_inv)} °C${d.temp_cell_lo != null ? ` · ячейки ${Math.round(d.temp_cell_lo)}–${Math.round(d.temp_cell_hi)} °C` : ""}` : " ") +
    statCard("Напряжение", d.batt_v ? `${d.batt_v}<small>В</small>` : "—", d.avg_w ? `средняя нагрузка за 15 мин — ${d.avg_w} W` : " ");
  $("#bat-table").innerHTML = `<tr><th>Дата</th><th>Ушло заряда</th><th>Отдано</th><th>На 1 %</th><th>Выходит на 100 %</th></tr>` +
    (pts.length ? [...pts].reverse().map(p => `<tr><td>${dm(p.t)}, ${hm(p.t)}</td><td>${p.used} %</td><td>${p.wh} Вт·ч</td>
      <td>${num(p.whpp)} Вт·ч</td><td>${num(p.whpp / 10, 2)} кВт·ч</td></tr>`).join("")
      : `<tr><td colspan="5" class="muted">Замеров пока нет — первый появится после отключения, за которое уйдёт 5 % заряда и больше.</td></tr>`);
}

// ---------------------------------------------------------------- потребление
let useSel = null;
function barChart(el, items, { onClick, selected, tipFn, label }) {
  const w = el.clientWidth, h = el.clientHeight, L = 44, R = 10, T = 24, B = 28, pw = w - L - R, ph = h - T - B;
  const max = niceMax(Math.max(...items.map(i => i.a + i.b)), 100);
  const bw = pw / items.length, gapw = Math.min(8, bw * .28);
  let svg = `<svg viewBox="0 0 ${w} ${h}">`;
  for (let i = 0; i <= 4; i++) { const y = T + ph - i * ph / 4, v = max * i / 4;
    svg += `<line class="gridline" x1="${L}" x2="${L + pw}" y1="${y}" y2="${y}"/><text x="${L - 8}" y="${y + 4}" text-anchor="end">${max >= 2000 ? (v / 1000).toLocaleString("ru-RU", { maximumFractionDigits: 1 }) : Math.round(v)}</text>`; }
  svg += `<text x="${L - 8}" y="9" text-anchor="end" style="font-size:10.5px">${max >= 2000 ? "кВт·ч" : "Вт·ч"}</text>`;
  items.forEach((it, i) => {
    const x = L + i * bw + gapw / 2, bwid = Math.max(1, bw - gapw);
    const ha = it.a / max * ph, hb = it.b / max * ph, r = Math.min(4, bwid / 2);
    svg += `<g class="bar" data-i="${i}">`;
    svg += `<rect x="${x}" y="${T}" width="${bwid}" height="${ph}" fill="transparent"/>`;
    if (ha > 0) svg += `<rect x="${x}" y="${T + ph - ha}" width="${bwid}" height="${ha}" rx="${hb > 0 ? 0 : r}" fill="var(--blue)" fill-opacity="${it.current ? .55 : .9}"/>`;
    if (hb > 0) svg += `<rect x="${x}" y="${T + ph - ha - hb}" width="${bwid}" height="${hb}" rx="${r}" fill="var(--amber)"/>`;
    if (ha > 0 && hb === 0) svg += `<rect x="${x}" y="${T + ph - ha}" width="${bwid}" height="${Math.min(ha, r)}" fill="var(--blue)" fill-opacity="${it.current ? .55 : .9}"/>`;
    if (selected === i) svg += `<rect x="${x - 2}" y="${T + ph - ha - hb - 2}" width="${bwid + 4}" height="${ha + hb + 4}" rx="${r + 2}" fill="none" class="sel"/>`;
    if (label(it, i)) svg += `<text x="${x + bwid / 2}" y="${h - 8}" text-anchor="middle">${label(it, i)}</text>`;
    svg += `</g>`;
  });
  el.innerHTML = svg + "</svg>";
  $$(".bar", el).forEach(g => { const it = items[+g.dataset.i];
    g.onmousemove = e => showTip(tipFn(it), e.clientX, e.clientY); g.onmouseleave = hideTip;
    if (onClick) g.onclick = () => onClick(+g.dataset.i); });
}
async function loadUsage() {
  const d = await API.usage(31), now = d.now, hours = d.hours;
  const byDay = new Map();
  for (const r of hours) { const k = dayKey(r.t); const a = byDay.get(k) || { t: k, out: 0, batt: 0, grid: 0, peak: 0, hours: [] };
    a.out += r.out; a.batt += r.batt; a.grid += r.grid; a.peak = Math.max(a.peak, r.peak); a.hours.push(r); byDay.set(k, a); }
  const tariff = +((await API.settings_get()).tariff) || 0;
  const today = dayStart(now), sum = (a, b) => { let o = 0, bt = 0, g = 0; for (const [k, v] of byDay) if (k >= a && k < b) { o += v.out; bt += v.batt; g += v.grid; } return [o, bt, g]; };
  const money = g => tariff && g >= 10 ? `из сети ≈ ${(g / 1000 * tariff).toLocaleString("ru-RU", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} грн · ` : "";
  const tomorrow = dayAdd(today, 1);
  const [o0, b0, g0] = sum(today, tomorrow), [o1, b1, g1] = sum(dayAdd(today, -1), today), [o7, b7, g7] = sum(dayAdd(today, -6), tomorrow), [o30, b30, g30] = sum(dayAdd(today, -29), tomorrow);
  const hoursToday = (now - today) / HOUR;
  const sub = (o, b, hrs, g) => o ? `${money(g)}${b ? `от батареи ${kwh(b)} · ` : ""}в среднем ${Math.round(o / Math.max(hrs, 1 / 60))} W` : "нет данных";
  const first = hours.length ? hours[0].t : now;
  if (!hours.length) {
    $("#use-stats").innerHTML = ["Сегодня", "Вчера", "За 7 дней", "За 30 дней"].map(l => statCard(l, "—", "считаю с момента запуска")).join("");
  } else $("#use-stats").innerHTML =
    statCard("Сегодня", `${kwh(o0)}<small>кВт·ч</small>`, sub(o0, b0, Math.min(hoursToday, (now - first) / HOUR), g0)) +
    statCard("Вчера", o1 ? `${kwh(o1)}<small>кВт·ч</small>` : "—", sub(o1, b1, 24, g1)) +
    statCard("За 7 дней", `${kwh(o7)}<small>кВт·ч</small>`, sub(o7, b7, Math.min(7 * 24, (now - first) / HOUR), g7)) +
    statCard("За 30 дней", `${kwh(o30)}<small>кВт·ч</small>`, o30 ? `${money(g30)}от батареи ${kwh(b30)} кВт·ч` : "нет данных");
  const days = [];
  const nd = Math.min(30, Math.max(7, Math.ceil((now - dayStart(first)) / DAY)));
  for (let i = nd - 1; i >= 0; i--) { const k = dayAdd(today, -i), v = byDay.get(k);
    days.push({ t: k, a: v ? Math.max(0, v.out - v.batt) : 0, b: v ? v.batt : 0, out: v ? v.out : 0, grid: v ? v.grid : 0, peak: v ? v.peak : 0, current: i === 0, hours: v ? v.hours : [] }); }
  if (useSel == null || useSel >= days.length) useSel = days.length - 1;
  const drawDays = () => barChart($("#use-days"), days, {
    selected: useSel, onClick: i => { useSel = i; drawDays(); drawHours(); },
    label: (it, i) => (nd <= 10 || i % 3 === (nd - 1) % 3) ? (it.current ? "сегодня" : dm(it.t)) : "",
    tipFn: it => `<div class="t">${dm(it.t)}, ${WD[new Date(it.t * 1000).getDay()]}${it.current ? " (идёт)" : ""}</div>
      <div>Всего <b>${kwh(it.out)} кВт·ч</b></div><div><i style="background:var(--blue)"></i>От сети ${kwh(it.a)}</div>
      <div><i style="background:var(--amber)"></i>От батареи ${kwh(it.b)}</div>${it.peak ? `<div>Пик ${Math.round(it.peak)} W</div>` : ""}
      ${money(it.grid) ? `<div>Взято ${money(it.grid).replace(" · ", "")}</div>` : ""}`,
  });
  // фон: медиана ночных часов (02–05) за неделю — то, что ест дом, когда никто ничего не делает
  const night = hours.filter(r => !r.current && r.t >= now - 7 * DAY && [2, 3, 4].includes(new Date(r.t * 1000).getHours()) && r.out > 0).map(r => r.out).sort((a, b) => a - b);
  const base = night.length >= 3 ? night[Math.floor(night.length / 2)] : null;
  const grn = v => v.toLocaleString("ru-RU", { maximumFractionDigits: 0 });
  const loadsAll = d.loads || [], week = loadsAll.filter(x => x.end >= now - 7 * DAY);
  const top = week.reduce((m, x) => !m || x.w > m.w ? x : m, null);
  $("#use-extra").innerHTML =
    statCard("Фон", base != null ? `${Math.round(base)}<small>W</small>` : "—", base != null ? `ночью, когда всё спит · ${kwh(base * 24)} кВт·ч в сутки` : "посчитаю после нескольких ночей") +
    statCard("Фон за месяц", base != null && tariff ? `${grn(base * 24 * 30 / 1000 * tariff)}<small>грн</small>` : "—", base != null ? `${kwh(base * 24 * 30)} кВт·ч, если ничего не включать` : " ") +
    statCard("Крупные включения", week.length ? `${week.length}` : "—", week.length ? `за 7 дней · ${kwh(week.reduce((s, x) => s + x.wh, 0))} кВт·ч` : `от ${d.load_step || 300} W, за 7 дней не было`) +
    statCard("Самое мощное", top ? `${top.w}<small>W</small>` : "—", top ? `${dm(top.start)} в ${hm(top.start)}, ${fmtDur(top.end - top.start)}` : "за 7 дней");
  // деньги за 30 дней: куда ушла энергия из сети
  const rows30 = hours.filter(r => r.t >= dayAdd(today, -29));
  const G = rows30.reduce((s, r) => s + r.grid, 0), direct = Math.min(G, rows30.reduce((s, r) => s + Math.max(0, r.out - r.batt), 0));
  const charge = Math.max(0, G - direct), battOut = rows30.reduce((s, r) => s + r.batt, 0), loss = Math.max(0, charge - battOut);
  const grn2 = wh => (wh / 1000 * tariff).toLocaleString("ru-RU", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  $("#use-money").hidden = !(tariff && G >= 10);
  if (tariff && G >= 10) $("#use-money").innerHTML =
    statCard("Из сети за 30 дней", `${grn2(G)}<small>грн</small>`, `${kwh(G)} кВт·ч по ${tariff.toLocaleString("ru-RU")} грн`) +
    statCard("Напрямую в розетки", `${grn2(direct)}<small>грн</small>`, `${kwh(direct)} кВт·ч, пока свет есть`) +
    statCard("Зарядка и сама станция", `${grn2(charge)}<small>грн</small>`, `${kwh(charge)} кВт·ч сверх розеток: запас на отключения и работа станции`) +
    statCard("Не вернулось", battOut >= 100 ? `${grn2(loss)}<small>грн</small>` : "—",
      battOut >= 100 ? `${kwh(loss)} кВт·ч: столько из этого батарея не отдала в розетки` : "посчитаю после отключений");
  const drawLoads = () => {
    const day = days[useSel], a = day.t, b = dayAdd(a, 1);
    const rows = loadsAll.filter(x => x.start >= a && x.start < b).sort((x, y) => x.start - y.start);
    const live = day.current ? (LIVE.loads || []) : [];
    $("#use-loads-title").textContent = `Крупные включения — ${day.current ? "сегодня" : dm(day.t)}`;
    $("#use-loads-sub").textContent = `Когда выход вырос на ${d.load_step || 300} W и больше и держался; что именно включили, станция не знает`;
    $("#use-loads").innerHTML = `<tr><th>Когда</th><th>Мощность</th><th>Сколько работало</th><th>Ушло</th><th></th></tr>` +
      (rows.length || live.length ? rows.map(x => `<tr><td>${hm(x.start)} – ${hm(x.end)}</td><td>+${x.w} W</td><td>${fmtDur(x.end - x.start)}</td>
        <td>${x.wh} Вт·ч</td><td class="note">${tariff && x.wh >= 50 ? "≈ " + (x.wh / 1000 * tariff).toLocaleString("ru-RU", { maximumFractionDigits: 2 }) + " грн" : ""}</td></tr>`).join("") +
        live.map(x => `<tr class="live"><td>${hm(x.t)} – идёт</td><td>+${x.w} W</td><td>${fmtDur(now - x.t)}</td><td>…</td><td></td></tr>`).join("")
        : `<tr><td colspan="5" class="muted">За этот день крупных включений не замечено.</td></tr>`);
  };
  const drawHours = () => {
    drawLoads();
    const day = days[useSel], hs = [];
    for (let hh = 0; hh < 24; hh++) { const rs = day.hours.filter(x => new Date(x.t * 1000).getHours() === hh);
      const d0 = new Date(day.t * 1000); d0.setHours(hh);
      const out = rs.reduce((n, x) => n + x.out, 0), batt = rs.reduce((n, x) => n + x.batt, 0);
      hs.push({ t: rs.length ? rs[0].t : d0.getTime() / 1000, a: Math.max(0, out - batt), b: batt, out, peak: Math.max(0, ...rs.map(x => x.peak)), current: rs.some(x => x.current) }); }
    $("#use-day-title").textContent = `По часам — ${day.current ? "сегодня" : dm(day.t) + ", " + WD[new Date(day.t * 1000).getDay()]}`;
    $("#use-day-sub").textContent = day.out ? `всего ${kwh(day.out)} кВт·ч, пик ${Math.round(day.peak)} W` : "";
    if (!day.out) { $("#use-hours").innerHTML = `<div class="empty">За этот день данных нет.<br>Потребление считается, пока работает полоска.</div>`; return; }
    barChart($("#use-hours"), hs, { label: (it, i) => i % 3 === 0 ? pad2(i) + ":00" : "",
      tipFn: it => `<div class="t">${hm(it.t)}–${hm(it.t + HOUR)}${it.current ? " (идёт)" : ""}</div><div>Всего <b>${Math.round(it.out)} Вт·ч</b></div>
        <div><i style="background:var(--blue)"></i>От сети ${Math.round(it.a)}</div><div><i style="background:var(--amber)"></i>От батареи ${Math.round(it.b)}</div>
        ${it.peak ? `<div>Пик ${Math.round(it.peak)} W</div>` : ""}` });
  };
  if (!hours.length) { $("#use-days").innerHTML = `<div class="empty">Считаю с этого момента.<br>Первые цифры появятся в течение часа.</div>`; $("#use-hours").innerHTML = ""; return; }
  drawDays(); drawHours();
}

// ---------------------------------------------------------------- настройки
let S = {}, S0 = {}, saveTimer = null;
function saved() { const t = $("#saved"); t.classList.add("show"); clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("show"), 1400); }
function scheduleSave() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(async () => {
    const diff = {};
    for (const k in S) if (JSON.stringify(S[k]) !== JSON.stringify(S0[k])) diff[k] = S[k];
    if (Object.keys(diff).length) { await API.settings_save(diff); Object.assign(S0, JSON.parse(JSON.stringify(diff))); }
    saved();
  }, 350);
}
async function loadSettings() {
  S = await API.settings_get();
  S0 = JSON.parse(JSON.stringify(S));
  $$("[data-k].switch").forEach(c => { c.checked = !!S[c.dataset.k]; c.onchange = () => { S[c.dataset.k] = c.checked; scheduleSave(); }; });
  $$(".stepper").forEach(st => {
    const k = st.dataset.k, mn = +st.dataset.min, mx = +st.dataset.max, step = +st.dataset.step, unit = st.dataset.unit;
    st.innerHTML = `<button>−</button><span class="v"></span><button>+</button>`;
    const off = "off" in st.dataset;              // ниже минимума — «выкл» (0)
    const v = $(".v", st), set = n => { S[k] = off && n < mn ? 0 : Math.min(mx, Math.max(mn, n));
      v.textContent = off && !S[k] ? "выкл" : `${st.dataset.sign && S[k] > 0 ? "+" : ""}${S[k]} ${unit}`; };
    set(S[k]);
    const [minus, plus] = $$("button", st);
    minus.onclick = () => { set(S[k] - step); scheduleSave(); };
    plus.onclick = () => { set(off && !S[k] ? mn : S[k] + step); scheduleSave(); };
  });
  $$("input[data-k]:not(.switch)").forEach(i => {
    i.value = i.dataset.num ? String(S[i.dataset.k] ?? "").replace(".", ",") : S[i.dataset.k] || "";
    i.oninput = () => { S[i.dataset.k] = i.value.trim(); scheduleSave(); }; });
  const sel = $("#set-group");
  if (API.schedule_get) API.schedule_get().then(d => {
    sel.innerHTML = `<option value="">не выбрана</option>` + (d.groups || []).map(g => `<option ${g === S.group ? "selected" : ""}>${esc(g)}</option>`).join("");
    sel.onchange = () => { S.group = sel.value; scheduleSave(); };
  });
  if (API.schedule_get) API.schedule_get().then(d => {
    const src = $("#set-source");
    src.innerHTML = `<option value="">не брать</option>` + (d.sources || []).map(([k, n]) => `<option value="${esc(k)}" ${k === S.sched_source ? "selected" : ""}>${esc(n)}</option>`).join("");
    src.onchange = () => { S.sched_source = src.value; scheduleSave(); };
  });
  if (API.actions_info) API.actions_info().then(a => {
    if (!a.available || !a.power) $("#act-power-sub").textContent = "На этом ПК переключить режим не получится";
    $("#act-bright-sub").textContent = a.available && a.brightness != null ? `До какой яркости (0 — не трогать). Сейчас ${a.brightness} %`
      : "Монитор не даёт управлять яркостью с ПК — настройка не сработает";
  });
  loadUpdate();
}
let UPD = {};
const updStatus = (t, cls = "") => { const s = $("#upd-status"); s.textContent = t; s.className = cls; };
async function loadUpdate() {
  if (!API.update_info) { $("#upd-card").hidden = true; return; }
  UPD = await API.update_info();
  if (!UPD.available) { $("#upd-card").hidden = true; return; }
  $("#upd-title").textContent = `Версия ${UPD.version}`;
  $("#ver").textContent = `версия ${UPD.version}`;
  $("#upd-check").hidden = !UPD.online;
  if (!$("#upd-status").textContent.trim()) updStatus(UPD.online ? "Можно проверить, не вышла ли новая" : "Новую версию присылают архивом — выбери его кнопкой справа");
}
async function updDone(r) {
  if (r.cancel) return updStatus("");
  if (!r.ok) return updStatus(`Не обновилось: ${r.error || "ошибка"}`, "amber");
  updStatus(`Поставил версию ${r.version}. ${r.deps_error ? "Не удалось доставить нужные части — запусти «Установить.bat». " : ""}Перезапускаю…`, "green");
  setTimeout(() => API.restart_window(), 1500);
}
$("#upd-file").onclick = async () => { updStatus("Выбери архив новой версии…"); updDone(await API.update_from_file()); };
$("#upd-check").onclick = async () => {
  const b = $("#upd-check");
  if (b.dataset.go) { updStatus("Скачиваю и ставлю…"); b.disabled = true; const r = await API.update_online(); b.disabled = false; delete b.dataset.go; b.textContent = "Проверить"; return updDone(r); }
  updStatus("Проверяю…");
  const r = await API.update_check();
  if (!r.ok) return updStatus(`Не получилось проверить: ${r.error}`, "amber");
  if (!r.newer) return updStatus("Стоит последняя версия", "green");
  updStatus(`Есть версия ${r.latest}${r.notes ? "\n" + r.notes : ""}`, "green"); b.dataset.go = "1"; b.textContent = "Обновить";
};
const tgStatus = (t, cls = "") => { const s = $("#tg-status"); s.textContent = t; s.className = "small " + (cls || "muted"); };
$("#tg-find").onclick = async () => {
  if (!S.tg_token) return tgStatus("Сначала вставь токен бота.", "amber");
  tgStatus("Ищу…");
  const r = await API.tg_find(S.tg_token), pick = $("#tg-pick");
  pick.hidden = true;
  if (!r.chats || !r.chats.length) return tgStatus(`Не нашёл: ${r.error}`, "amber");
  // кто угодно может написать боту — чат выбирает человек, а не «последний написавший»
  tgStatus(r.chats.length > 1 ? "Боту писали несколько чатов — выбери свой:" : "Это твой чат? Сюда будут приходить уведомления и ответы бота.", "");
  pick.innerHTML = r.chats.map((c, i) => `<button class="btn" data-i="${i}">${esc(c.name)} · ${esc(c.id)}</button>`).join("") +
    `<button class="btn ghost" data-i="-1">Это не я</button>`;
  pick.hidden = false;
  pick.querySelectorAll("button").forEach(b => b.onclick = () => {
    pick.hidden = true;
    const c = r.chats[+b.dataset.i];
    if (!c) return tgStatus("Отправь боту /start из своего Telegram и нажми «Найти мой чат» ещё раз.", "amber");
    S.tg_chat = c.id; $("input[data-k=tg_chat]").value = c.id; scheduleSave();
    tgStatus(`Выбран чат ${c.name} — нажми «Проверка».`, "green");
  });
};
$("#tg-test").onclick = async () => {
  if (!S.tg_token || !S.tg_chat) return tgStatus("Нужны токен и ID чата.", "amber");
  tgStatus("Отправляю…");
  const r = await API.tg_test(S.tg_token, S.tg_chat);
  tgStatus(r.ok ? "Сообщение ушло — проверь Telegram." : `Не ушло: ${r.error}`, r.ok ? "green" : "amber");
};
$("#demo").onclick = async () => { await API.demo_toast(); $("#demo").textContent = "Смотри справа внизу"; setTimeout(() => $("#demo").textContent = "Показать", 2500); };

// ---------------------------------------------------------------- запуск
async function start(api) {
  API = api;
  show(location.hash.slice(1) || "overview");
  refreshLive();
  if (API.update_info) API.update_info().then(u => { if (u.available) $("#ver").textContent = `версия ${u.version}`; });
  setInterval(refreshLive, 3000);
  setInterval(() => { if (current === "overview") loadOverviewChart(); }, 60000);
  setInterval(() => { if (current === "outages") loadOutages(); if (current === "usage") loadUsage(); if (current === "battery") loadBattery(); }, 60000);
  setInterval(async () => { const t = await API.pending_tab(); if (t) show(t); }, 1000);
  let rz; window.addEventListener("resize", () => { clearTimeout(rz); rz = setTimeout(loadTab, 150); });
}
if (location.search.includes("mock")) {
  const s = document.createElement("script"); s.src = "mock.js"; s.onload = () => start(window.MOCK_API); document.head.appendChild(s);
} else if (window.pywebview && window.pywebview.api) start(window.pywebview.api);
else window.addEventListener("pywebviewready", () => start(window.pywebview.api));
