// Выдача Avito (08.12): позиции наших магазинов и конкурентов по запросам Макса, топ-30 с просмотрами, города.
// Данные — свой парсер на отдельном VPS (services/panel/market.py).
"use strict";

const SERP = loadPref("panel-serp", { city: "moskva", q: "" });
const SHOP_SHORT = { "GameNonStop": "GNS", "PREMIUM MARKET": "PREMIUM" };

function serpView() {
  const page = h("div", { class: "page wide" });
  const head = h("div", { class: "page-head" }, h("h1", {}, "Выдача"), h("span", { class: "dates" }, "места в поиске Avito, просмотры и конкуренты"));
  const body = h("div", {}, h("div", { class: "empty" }, "Загружаю…"));
  page.append(head, body);
  async function load() {
    let d;
    try { d = await api("/api/market/overview?city=" + encodeURIComponent(SERP.city)); } catch (e) { body.replaceChildren(h("div", { class: "empty" }, e.message)); return; }
    renderSerp(body, d, load);
  }
  load();
  return page;
}

const posTxt = (p) => p == null ? "—" : String(Math.round(p));
const posCls = (p) => p == null ? "muted" : p <= 5 ? "v-good" : p <= 15 ? "" : p <= 30 ? "muted" : "v-bad";
function posCell(p, title) { return h("span", { class: posCls(p), title: title || "" }, p != null && p > 50 ? `${p}` : posTxt(p)); }

// место магазина по часам за сутки: ниже линия — дальше от верха выдачи
function spark(points, max = 50) {
  const w = 120, hh = 28;
  if (!points.length) return h("span", { class: "muted small" }, "нет данных");
  const xs = (i) => points.length === 1 ? w / 2 : (i * (w - 4)) / (points.length - 1) + 2;
  const ys = (p) => 2 + (Math.min(p, max) / max) * (hh - 4);
  const svg = s("svg", { viewBox: `0 0 ${w} ${hh}`, width: w, height: hh, class: "spark" });
  const lines = { "GameNonStop": "s1", "PREMIUM MARKET": "s2" };
  for (const [shop, cls] of Object.entries(lines)) {
    const pts = points.map((x, i) => x[shop] != null ? `${xs(i).toFixed(1)},${ys(x[shop]).toFixed(1)}` : null);
    let seg = [];
    const flush = () => { if (seg.length > 1) svg.append(s("polyline", { points: seg.join(" "), class: "sp-" + cls })); else if (seg.length === 1) { const [x, y] = seg[0].split(","); svg.append(s("circle", { cx: x, cy: y, r: 2.4, class: "sp-dot-" + cls })); } seg = []; };
    pts.forEach((p) => { if (p) seg.push(p); else flush(); });
    flush();
  }
  return svg;
}

function renderSerp(body, d, reload) {
  const queries = d.snaps.map((x) => x.query).sort((a, b) => (d.snaps.find((x) => x.query === b).total || 0) - (d.snaps.find((x) => x.query === a).total || 0));
  if (!queries.includes(SERP.q)) SERP.q = queries[0] || "";
  const shops = Object.values(d.ours);
  const stat = (q, shop) => d.stats.find((x) => x.query === q && x.shop === shop) || {};
  const nowPos = (q, shop) => { const sn = d.snaps.find((x) => x.query === q); return sn && d.now.find((x) => x.serp_id === sn.id && x.shop === shop); };

  const cityPick = h("div", { class: "seg" }, Object.entries(d.cities).map(([k, v]) => h("button", { class: k === d.city ? "on" : "", onclick: () => {
    SERP.city = k; savePref("panel-serp", SERP); body.replaceChildren(h("div", { class: "empty" }, "Загружаю…")); reload();
  } }, v)));
  const st = d.state || {};
  const status = h("div", { class: "muted small" },
    d.last ? `Последний снимок: ${full(d.last)}. ` : "Снимков ещё нет. ",
    st.value === "blocked" ? h("span", { class: "badge bad" }, "Avito закрыл IP парсера — ждёт и пробует снова") : st.value === "error" ? h("span", { class: "badge bad" }, "ошибка парсера") : "");

  // ---- наши позиции ----
  const hoursBy = {};
  for (const x of d.hours) ((hoursBy[x.query] ||= {})[x.h] ||= {})[x.shop] = x.pos;
  const posRows = queries.map((q) => {
    const sn = d.snaps.find((x) => x.query === q);
    const pts = Object.keys(hoursBy[q] || {}).sort().map((k) => hoursBy[q][k]);
    return { q, sn, pts };
  });
  const nowOf = (r, shop) => { const n = nowPos(r.q, shop); return n ? n.pos : 1000; };
  const shareOf = (r, shop) => { const a = stat(r.q, shop); return a.n1 ? Math.round((a.top1 / a.n1) * 100) : null; };
  const nowCell = (r, shop) => { const n = nowPos(r.q, shop); return h("td", { class: "r" }, n ? posCell(n.pos, `${n.in_top} объявл. в топ-30`) : h("span", { class: "v-bad", title: `нет в первых ${r.sn.pages * 50}` }, `>${r.sn.pages * 50}`)); };
  const cols = [["Запрос", (r) => r.q], ["Объявлений", (r) => r.sn.total]];
  for (const shop of shops) {
    const k = SHOP_SHORT[shop];
    cols.push([`${k} сейчас`, (r) => nowOf(r, shop)], [`${k} сутки`, (r) => stat(r.q, shop).d1], [`${k} неделя`, (r) => stat(r.q, shop).d7],
      [`${k} месяц`, (r) => stat(r.q, shop).d30], [`${k} в топ-30`, (r) => shareOf(r, shop)]);
  }
  cols.push(["Место за сутки", null]);
  const ourTable = flatTable({ id: "serp-our", cls: "serp-our", items: posRows,
    columns: cols.map(([label, val], i) => ({ label, val, cls: i && i < cols.length - 1 ? "r" : "" })),
    row: (r) => h("tr", { class: r.q === SERP.q ? "on" : "", onclick: () => { SERP.q = r.q; savePref("panel-serp", SERP); renderSerp(body, d, reload); } },
      h("td", {}, r.q, h("div", { class: "muted small" }, when(r.sn.at))), h("td", { class: "r" }, num(r.sn.total)),
      ...shops.flatMap((shop) => { const a = stat(r.q, shop), sh = shareOf(r, shop);
        return [nowCell(r, shop), h("td", { class: "r" }, posCell(a.d1)), h("td", { class: "r" }, posCell(a.d7)), h("td", { class: "r" }, posCell(a.d30)),
          h("td", { class: "r muted" }, sh == null ? "—" : sh + "%")]; }),
      h("td", {}, spark(r.pts))) });
  const legendSpark = h("div", { class: "muted small" }, h("span", { class: "sp-key s1" }), " GameNonStop  ", h("span", { class: "sp-key s2" }), " PREMIUM — чем ниже линия, тем дальше от верха (шкала 1–50)");

  // ---- топ-30 выбранного запроса ----
  const sn = d.snaps.find((x) => x.query === SERP.q);
  const rows = sn ? d.items.filter((x) => x.serp_id === sn.id) : [];
  const qPick = h("div", { class: "seg wrap" }, queries.map((q) => h("button", { class: q === SERP.q ? "on" : "", onclick: () => { SERP.q = q; savePref("panel-serp", SERP); renderSerp(body, d, reload); } }, q)));
  const who = (x) => d.ours[x.seller_url] ? "ours" : d.rivals[x.seller_url] ? "rival" : "";
  const top = rows.length ? flatTable({ id: "serp-top", cls: "serp-top", items: rows,
    columns: [["#", (x) => x.pos], ["Продавец", (x) => x.seller], ["Объявление", (x) => x.title], ["Цена", (x) => x.price],
      ["Продвижение", (x) => (x.xl ? 2 : 0) + (x.promoted ? 1 : 0)], ["В час", (x) => x.per_hour], ["За сутки", (x) => x.day], ["Всего", (x) => x.total], ["Ответ", (x) => x.reply]]
      .map(([label, val], i) => ({ label, val, cls: [0, 3, 5, 6, 7].includes(i) ? "r" : "" })),
    row: (x) => h("tr", { class: "who-" + who(x) },
      h("td", { class: "r" }, x.pos),
      h("td", {}, d.ours[x.seller_url] ? h("b", {}, x.seller) : x.seller, d.rivals[x.seller_url] ? h("span", { class: "badge warn", title: "конкурент из списка Макса" }, "конкурент") : ""),
      h("td", {}, h("a", { href: `https://www.avito.ru/${x.item_id}`, target: "_blank", rel: "noopener noreferrer" }, x.title), x.closed ? h("span", { class: "badge bad" }, "закрыто") : ""),
      h("td", { class: "r" }, rub(x.price)),
      h("td", {}, [x.xl && h("span", { class: "badge" }, "XL"), x.promoted && h("span", { class: "badge" }, "продвинуто")]),
      h("td", { class: "r" }, x.per_hour == null ? "—" : x.per_hour.toLocaleString("ru-RU")),
      h("td", { class: "r" }, num(x.day)), h("td", { class: "r muted" }, num(x.total)),
      h("td", { class: "muted small" }, (x.reply || "").replace(/^Отвечает\s*/, ""))) })
    : h("div", { class: "empty" }, "Снимка по этому запросу ещё нет");

  // ---- конкуренты ----
  const all = d.items;
  const sellerRows = d.sellers.map((x) => {
    const mine = all.filter((i) => i.seller_url === x.url);
    const uniq = [...new Map(mine.map((i) => [i.item_id, i])).values()];
    const ph = uniq.reduce((a, i) => a + (i.per_hour || 0), 0), day = uniq.reduce((a, i) => a + (i.day || 0), 0);
    return { ...x, name: d.ours[x.url] || d.rivals[x.url], ours: !!d.ours[x.url], n: uniq.length,
      best: mine.length ? Math.min(...mine.map((i) => i.pos)) : null, ph, day, c: x.card || {} };
  });
  const rivalsTbl = flatTable({ id: "serp-rivals", items: sellerRows,
    columns: [["Продавец", (x) => x.name], ["Объявлений в топ-30", (x) => x.n], ["Лучшее место", (x) => x.best], ["Просмотров в час", (x) => x.ph],
      ["За сутки", (x) => x.day], ["Отзывов вчера", (x) => x.rev_y], ["За 7 дней", (x) => x.rev_7], ["Рейтинг", (x) => x.c.score],
      ["Отзывов всего", (x) => x.c.reviews], ["Активных", (x) => x.c.active]].map(([label, val], i) => ({ label, val, cls: i ? "r" : "" })),
    row: (x) => h("tr", { class: x.ours ? "who-ours" : "" },
      h("td", {}, x.ours ? h("b", {}, x.name) : h("a", { href: "https://www.avito.ru" + x.url, target: "_blank", rel: "noopener noreferrer" }, x.name)),
      h("td", { class: "r" }, num(x.n)), h("td", { class: "r" }, posCell(x.best)), h("td", { class: "r" }, x.ph ? x.ph.toLocaleString("ru-RU", { maximumFractionDigits: 1 }) : "—"),
      h("td", { class: "r" }, x.day ? num(x.day) : "—"), h("td", { class: "r" }, num(x.rev_y)), h("td", { class: "r" }, num(x.rev_7)),
      h("td", { class: "r" }, x.c.score == null ? "—" : String(x.c.score).replace(".", ",")), h("td", { class: "r" }, num(x.c.reviews)), h("td", { class: "r" }, num(x.c.active))) });

  // ---- города ----
  const cityKeys = Object.keys(d.cities).filter((k) => k !== "moskva");
  const cityCell = (q, c) => {
    const xs = d.by_city.filter((x) => x.city === c && x.query === q);
    if (!xs.length) return h("td", { class: "muted ctr" }, "—");
    return h("td", { class: "ctr" }, shops.map((shop, i) => { const x = xs.find((y) => y.shop === shop); return [i ? " · " : "", h("span", { class: "muted small" }, SHOP_SHORT[shop] + " "), posCell(x && x.pos)]; }), h("div", { class: "muted small" }, when(xs[0].at)));
  };
  const cityBest = (q, c, shop) => { const x = d.by_city.find((y) => y.city === c && y.query === q && y.shop === shop); return x ? x.pos : null; };
  const citiesTbl = flatTable({ id: "serp-cities", items: queries,
    columns: [{ label: "Запрос", val: (q) => q }, ...cityKeys.map((c) => ({ label: d.cities[c], cls: "ctr", val: (q) => cityBest(q, c, shops[0]) ?? 1000 }))],
    row: (q) => h("tr", {}, h("td", {}, q), ...cityKeys.map((c) => cityCell(q, c))) });
  const note = h("div", { class: "foot-note muted" },
    "Снимки делает свой парсер на отдельном сервере, без входа в аккаунты магазинов: позиции Москвы — каждые 10 минут (первые 50 мест), раз в час — до 3 страниц, пока не найдутся оба магазина; ",
    "просмотры объявлений топ-30 — раз в час («в час» — прирост «всего» между замерами, «за сутки» — прирост за 24 часа); города — раз в 3 часа; отзывы конкурентов — раз в сутки. ",
    "Место магазина — его лучшее объявление в выдаче. Если Avito закрывает IP парсера, сбор ненадолго замедляется — в таблице это видно по времени снимков.");
  body.replaceChildren(
    h("div", { class: "filters" }, cityPick), status,
    card("Наши позиции" + (d.city !== "moskva" ? " — " + d.cities[d.city] : ""), ourTable, legendSpark),
    card("Топ-30 сейчас", h("div", { class: "filters" }, qPick), sn ? h("div", { class: "muted small" }, `${full(sn.at)} · ${num(sn.total)} объявлений по запросу`) : "", top),
    d.city === "moskva" ? card("Конкуренты", h("div", { class: "muted small" }, "по топ-30 всех запросов; отзывы — из профиля продавца"), rivalsTbl) : "",
    d.city === "moskva" ? card("Города — лучшее место", citiesTbl) : "",
    note);
}
