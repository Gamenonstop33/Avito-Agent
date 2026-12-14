// Графики без библиотек: столбцы (с накоплением) на SVG и горизонтальные полосы на HTML. Подписи — цветом текста,
// цвет — только у меток; у каждого графика — подсказка при наведении.
"use strict";

const NS_SVG = "http://www.w3.org/2000/svg";
function s(tag, attrs, ...kids) {
  const el = document.createElementNS(NS_SVG, tag);
  for (const [k, v] of Object.entries(attrs || {})) if (v != null) el.setAttribute(k, v);
  for (const c of kids.flat()) if (c != null) el.append(c.nodeType ? c : document.createTextNode(String(c)));
  return el;
}

function rub(x, digits = 0) {
  if (x == null || !isFinite(x)) return "—";
  return Number(x).toLocaleString("ru-RU", { maximumFractionDigits: digits, minimumFractionDigits: digits }) + " ₽";
}
function num(x) { return x == null || !isFinite(x) ? "—" : Number(x).toLocaleString("ru-RU", { maximumFractionDigits: 0 }); }
function pct(x, digits = 1) { return x == null || !isFinite(x) ? "—" : (x * 100).toLocaleString("ru-RU", { maximumFractionDigits: digits }) + "%"; }
function short(x) {
  const a = Math.abs(x);
  if (a >= 1e6) return (x / 1e6).toLocaleString("ru-RU", { maximumFractionDigits: 1 }) + " млн";
  if (a >= 1e3) return (x / 1e3).toLocaleString("ru-RU", { maximumFractionDigits: 0 }) + " тыс";
  return String(Math.round(x));
}
function niceMax(v) {
  if (v <= 0) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(v))), m = v / p;
  return (m <= 1 ? 1 : m <= 2 ? 2 : m <= 2.5 ? 2.5 : m <= 5 ? 5 : 10) * p;
}

function legend(series) {
  if (series.length < 2) return null;
  return h("div", { class: "legend" }, series.map((x) =>
    h("span", { class: "lg" }, h("i", { class: "sw", style: null, "data-c": x.color }), x.label)));
}

// столбцы: buckets — подписи по оси X, series — [{label, color: "s1".."s4"|"muted", values: []}]
function barChart({ buckets, series, stacked = true, fmt = rub, height = 240, tipTitle }) {
  const box = h("div", { class: "chart" });
  const plot = h("div", { class: "plot" });
  const tip = h("div", { class: "tip", hidden: true });
  box.append(legend(series) || "", plot, tip);
  const draw = () => {
    const W = Math.max(plot.clientWidth, 280), H = height, L = 52, R = 8, T = 8, B = 26;
    const n = buckets.length;
    const tot = buckets.map((_, i) => stacked ? series.reduce((a, x) => a + Math.max(0, x.values[i] || 0), 0)
      : Math.max(0, ...series.map((x) => x.values[i] || 0)));
    const neg = buckets.map((_, i) => Math.min(0, ...series.map((x) => x.values[i] || 0)));
    const top = niceMax(Math.max(...tot, 0)), bottom = Math.min(...neg, 0) < 0 ? -niceMax(-Math.min(...neg)) : 0;
    const y = (v) => T + (top - v) / (top - bottom) * (H - T - B);
    const bw = (W - L - R) / n, gap = Math.max(1, Math.min(bw * 0.25, 10)), barW = Math.max(1, bw - gap);
    const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, width: W, height: H, class: "svg" });
    const ticks = 4;
    for (let k = 0; k <= ticks; k++) {
      const v = bottom + (top - bottom) * k / ticks, yy = y(v);
      svg.append(s("line", { x1: L, x2: W - R, y1: yy, y2: yy, class: v === 0 ? "axis0" : "grid" }),
        s("text", { x: L - 6, y: yy + 4, class: "tick", "text-anchor": "end" }, short(v)));
    }
    if (bottom < 0) svg.append(s("line", { x1: L, x2: W - R, y1: y(0), y2: y(0), class: "axis0" }));
    const every = Math.max(1, Math.ceil(n / Math.floor((W - L) / 64)));
    buckets.forEach((lab, i) => {
      const x0 = L + i * bw + gap / 2;
      let up = 0;
      const grp = s("g", {});
      const parts = stacked ? series : series.map((x, j) => ({ ...x, j }));
      parts.forEach((x, j) => {
        const v = x.values[i] || 0;
        if (!v) return;
        let ya, yb, xx = x0, ww = barW;
        if (!stacked) { ww = barW / series.length; xx = x0 + j * ww; ya = y(Math.max(v, 0)); yb = y(Math.min(v, 0)); }
        else { ya = y(up + v); yb = y(up); up += v; }
        const hh = Math.max(1, yb - ya - (stacked && j ? 2 : 0));   // 2px просвет между сегментами
        const r = Math.min(4, ww / 2, hh / 2);
        grp.append(s("path", { d: roundTop(xx, ya, Math.max(1, ww - (stacked ? 0 : 1)), hh, v >= 0 && (!stacked || j === lastNonZero(series, i)) ? r : 0, v < 0 ? r : 0), class: "bar c-" + x.color }));
      });
      const hit = s("rect", { x: L + i * bw, y: T, width: bw, height: H - T - B, class: "hit" });
      hit.addEventListener("mouseenter", () => showTip(i, L + i * bw + bw / 2));
      hit.addEventListener("mousemove", () => showTip(i, L + i * bw + bw / 2));
      hit.addEventListener("mouseleave", () => { tip.hidden = true; grpHover(null); });
      grp.dataset.i = i;
      svg.append(grp, hit);
      if (i % every === 0) svg.append(s("text", { x: L + i * bw + bw / 2, y: H - 8, class: "tick", "text-anchor": "middle" }, lab));
    });
    function grpHover(i) { svg.querySelectorAll("g[data-i]").forEach((g) => g.classList.toggle("dim", i != null && g.dataset.i !== String(i))); }
    function showTip(i, cx) {
      grpHover(i);
      const rows = series.map((x) => h("div", { class: "tr" }, h("i", { class: "sw", "data-c": x.color }), h("span", {}, x.label), h("b", {}, fmt(x.values[i] || 0))));
      const total = stacked && series.length > 1 ? h("div", { class: "tr tt" }, h("span", {}, "Всего"), h("b", {}, fmt(tot[i]))) : null;
      tip.replaceChildren(h("div", { class: "th" }, tipTitle ? tipTitle(i) : buckets[i]), ...rows, total || "");
      tip.hidden = false;
      const left = Math.min(Math.max(cx - tip.offsetWidth / 2, 0), W - tip.offsetWidth);
      tip.style.left = left + "px";
    }
    plot.replaceChildren(svg);
  };
  new ResizeObserver(() => draw()).observe(plot);
  return box;
}
function lastNonZero(series, i) { let k = -1; series.forEach((x, j) => { if (x.values[i]) k = j; }); return k; }
// прямоугольник со скруглением 4px только на конце столбца (у оси — прямой)
function roundTop(x, y, w, hh, rTop, rBottom) {
  const rt = rTop, rb = rBottom;
  return `M${x},${y + rt}a${rt},${rt} 0 0 1 ${rt},${-rt}h${w - 2 * rt}a${rt},${rt} 0 0 1 ${rt},${rt}` +
    `v${hh - rt - rb}a${rb},${rb} 0 0 1 ${-rb},${rb}h${-(w - 2 * rb)}a${rb},${rb} 0 0 1 ${-rb},${-rb}z`;
}

// горизонтальные полосы: items — [{label, value, sub}], подпись значения справа текстом
function hbars(items, { fmt = rub, color = "s1" } = {}) {
  const max = Math.max(...items.map((x) => Math.abs(x.value || 0)), 1);
  if (!items.length) return h("div", { class: "empty" }, "Нет данных за период");
  return h("div", { class: "hbars" }, items.map((x) => h("div", { class: "hb", title: `${x.label}: ${fmt(x.value)}${x.sub ? " · " + x.sub : ""}` },
    h("div", { class: "hb-l" }, x.label),
    h("div", { class: "hb-v" }, h("b", {}, fmt(x.value)), x.sub ? h("span", { class: "muted" }, " · " + x.sub) : null),
    h("div", { class: "hb-t" }, h("div", { class: "hb-b c-" + (x.color || color), "data-w": (Math.abs(x.value || 0) / max * 100).toFixed(1) })))));
}
// ширину полос нельзя задать атрибутом style (CSP без inline) — ставим через CSSOM
function sizeBars(root) { root.querySelectorAll("[data-w]").forEach((el) => { el.style.width = el.dataset.w + "%"; }); }

// ---------- сортировка таблиц щелчком по заголовку (03.12) ----------
// Первый щелчок: числа — от большего, текст и даты — по возрастанию; второй — наоборот; третий — как было.
// Пустые значения («—») всегда внизу. Выбор помнится по id таблицы, пока открыта страница: смена периода его не сбивает.
const SORTS = {};
const noVal = (v) => v == null || v === "" || (typeof v === "number" && isNaN(v));
function sortCmp(a, b, dir) {
  if (noVal(a) || noVal(b)) return noVal(a) - noVal(b);
  if (typeof a === "number" && typeof b === "number") return (a < b ? -1 : a > b ? 1 : 0) * dir;
  return String(a).localeCompare(String(b), "ru", { numeric: true, sensitivity: "base" }) * dir;
}
function sortBy(items, val, dir) {
  return items.map((x, i) => [val(x), i, x]).sort((p, q) => sortCmp(p[0], q[0], dir) || p[1] - q[1]).map((p) => p[2]);
}
// строка заголовков: columns — [{label, cls, val, key}], без val столбец не сортируется; apply(столбец|null, 1|-1)
function sortHead(id, columns, first, apply) {
  const st = (id && SORTS[id]) || { key: null, dir: 1 };
  if (id) SORTS[id] = st;
  const keyOf = (c) => c.key || c.label;
  const ths = columns.map((c) => {
    if (!c.val) return h("th", { class: c.cls || "" }, c.label);
    return h("th", { class: (c.cls || "") + " sortable", title: "Щёлкните, чтобы отсортировать", onclick: () => {
      const start = first(c);
      if (st.key !== keyOf(c)) { st.key = keyOf(c); st.dir = start; } else if (st.dir === start) st.dir = -start; else st.key = null;
      mark(); run();
    } }, h("button", { class: "sort", type: "button" }, c.label));
  });
  const mark = () => columns.forEach((c, i) => {
    if (st.key != null && c.val && st.key === keyOf(c)) ths[i].setAttribute("aria-sort", st.dir > 0 ? "ascending" : "descending"); else ths[i].removeAttribute("aria-sort");
  });
  const run = () => { const c = columns.find((x) => x.val && keyOf(x) === st.key); apply(c || null, st.dir); };
  mark();
  return { tr: h("tr", {}, ths), run };
}
const firstDir = (items) => (c) => items.some((x) => typeof c.val(x) === "number") ? -1 : 1;

// простая таблица: row(элемент) — строка; plain(строка элемента) — вид без сортировки, если он не просто по порядку
function flatTable({ id, cls = "", columns, items, row, plain, limit = Infinity }) {
  const trs = new Map(), tr = (x) => trs.get(x) || trs.set(x, row(x)).get(x);
  const tbody = h("tbody", {});
  const head = sortHead(id, columns, firstDir(items), (c, dir) => tbody.replaceChildren(
    ...(!c && plain ? plain(tr) : (c ? sortBy(items, c.val, dir) : items).slice(0, limit).map(tr))));
  head.run();
  return h("div", { class: "tbl-wrap" }, h("table", { class: "tbl " + cls }, h("thead", {}, head.tr), tbody));
}

// таблица-дерево: строка с итогом раскрывается в свои строки (месяц → магазины, статья → виды → магазины).
// columns: [{label, cell: (node) => текст|узел, cls, val: (node) => значение для сортировки}] — первая колонка — название
// с треугольником (сортируется по node.ord, нет — по тексту). Сортировка — внутри своего уровня: магазины между собой, объявления внутри магазина.
function treeTable({ id, columns, rows, total, openFirst = false }) {
  const tbody = h("tbody", {}), top = [];
  const add = (node, depth, parentKids) => {
    const kids = [];
    const has = node.children && node.children.length;
    const caret = has ? h("button", { class: "caret", type: "button", "aria-expanded": "false", title: "Раскрыть" }, "▸") : h("span", { class: "caret-sp" });
    const tr = h("tr", { class: `lvl${Math.min(depth, 3)}` + (has ? " has" : "") },
      h("td", { class: "tree-l" }, h("span", { class: "ind", "data-d": depth }), caret, node.label),
      columns.slice(1).map((c) => h("td", { class: c.cls || "r" }, c.cell(node))));
    if (depth) tr.hidden = true;
    tbody.append(tr);
    parentKids.push({ tr, kids, node });
    if (has) {
      node.children.forEach((ch) => add(ch, depth + 1, kids));
      const toggle = (open) => {
        caret.textContent = open ? "▾" : "▸";
        caret.setAttribute("aria-expanded", String(open));
        const hideAll = (list) => list.forEach((k) => { k.tr.hidden = true; hideAll(k.kids); resetCaret(k.tr); });
        if (open) kids.forEach((k) => { k.tr.hidden = false; }); else hideAll(kids);
      };
      tr.addEventListener("click", (e) => { if (e.target.closest("a,button:not(.caret)")) return; toggle(caret.getAttribute("aria-expanded") !== "true"); });
      tr._toggle = toggle;
    }
    return tr;
  };
  rows.forEach((n, i) => { const tr = add(n, 0, top); if (openFirst && i === 0 && tr._toggle) tr._toggle(true); });
  const all = (open) => tbody.querySelectorAll("tr.has").forEach((tr) => { if (open) { tr.hidden = false; tr._toggle(true); } else if (tr.classList.contains("lvl0")) tr._toggle(false); });
  const order = (list, c, dir) => (c ? sortBy(list, (k) => c.val(k.node), dir) : list).forEach((k) => { tbody.append(k.tr); order(k.kids, c, dir); });
  const name = (n) => n.ord ?? (n.label && n.label.nodeType ? n.label.textContent : n.label);
  const flat = (list) => list.flatMap((n) => [n, ...flat(n.children || [])]);
  const head = sortHead(id, columns.map((c, i) => i ? { ...c, cls: c.cls || "r" } : { ...c, val: name }), firstDir(flat(rows)), (c, dir) => order(top, c, dir));
  if (id && SORTS[id].key != null) head.run();
  const table = h("table", { class: "tbl tree" }, h("thead", {}, head.tr), tbody,
    total ? h("tfoot", {}, h("tr", {}, h("td", { class: "tree-l" }, total.label), columns.slice(1).map((c) => h("td", { class: c.cls || "r" }, c.cell(total))))) : "");
  return h("div", {}, h("div", { class: "tree-btns" },
      h("button", { class: "link", type: "button", onclick: () => all(true) }, "развернуть всё"), " · ",
      h("button", { class: "link", type: "button", onclick: () => all(false) }, "свернуть")),
    h("div", { class: "tbl-wrap" }, table));
}
function resetCaret(tr) { const c = tr.querySelector(".caret"); if (c) { c.textContent = "▸"; c.setAttribute("aria-expanded", "false"); } }
// изменение к прошлому периоду: зелёный — хорошо, красный — плохо, жёлтый — так же (в пределах ±2%).
// better = 1 — хорошо, когда растёт (выручка, прибыль); -1 — хорошо, когда падает (расходы)
const FLAT = 0.02;
function trend(cur, prev, better = 1) {     // better 0 — не сравниваем (сегодня против целого вчера)
  if (!better) return "none";
  if (cur == null || prev == null || !isFinite(cur) || !isFinite(prev)) return "none";
  if (!prev) return cur === 0 ? "flat" : (cur > 0) === (better > 0) ? "good" : "bad";
  const d = (cur - prev) / Math.abs(prev);
  return Math.abs(d) <= FLAT ? "flat" : d * better > 0 ? "good" : "bad";
}
// изменение числом — для сортировки: «раньше не было» — больше любого процента
const growth = (cur, prev) => cur == null || prev == null ? null : prev ? (cur - prev) / Math.abs(prev) : cur > 0 ? Infinity : cur < 0 ? -Infinity : 0;
function change(cur, prev, better = 1) {
  if (!better || cur == null || prev == null) return null;
  const t = trend(cur, prev, better);
  if (!prev) return cur ? h("span", { class: "delta " + t }, "раньше не было") : h("span", { class: "delta flat" }, "= 0");
  const d = (cur - prev) / Math.abs(prev);
  return h("span", { class: "delta " + t }, t === "flat" ? "≈ без изменений" : (d >= 0 ? "▲ +" : "▼ −") + pct(Math.abs(d), 0));
}
