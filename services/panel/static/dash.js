// Дашборд: выручка, расходы, прибыль, воронка и объявления по обоим магазинам за период.
"use strict";

const SHOP_COLOR = { "GameNonStop": "s1", "PREMIUM MARKET": "s2" };
const PAY_COLOR = { "Перевод": "s1", "ИП": "s2", "Крипта (Platega)": "s3" };
const RANGES = [["7", "7 дней"], ["30", "30 дней"], ["90", "90 дней"], ["365", "Год"], ["month", "Этот месяц"], ["prev", "Прошлый месяц"]];

const DASH = loadPref("panel-dash", { range: "30", shop: "" });
function loadPref(key, def) { try { return { ...def, ...JSON.parse(localStorage.getItem(key) || "{}") }; } catch { return def; } }
function savePref(key, v) { try { localStorage.setItem(key, JSON.stringify(v)); } catch {} }

function iso(d) { return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; }
function mskToday() { const p = new Date().toLocaleDateString("en-CA", { timeZone: "Europe/Moscow" }).split("-"); return new Date(+p[0], p[1] - 1, +p[2]); }
function rangeDates(r) {
  const t = mskToday();
  if (r === "month") return [iso(new Date(t.getFullYear(), t.getMonth(), 1)), iso(t)];
  if (r === "prev") return [iso(new Date(t.getFullYear(), t.getMonth() - 1, 1)), iso(new Date(t.getFullYear(), t.getMonth(), 0))];
  if (r === "custom") return [DASH.start, DASH.end];
  const a = new Date(t); a.setDate(a.getDate() - (+r - 1));
  return [iso(a), iso(t)];
}
const MON = ["янв", "фев", "мар", "апр", "май", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"];
function bucketLabel(t, unit, long) {
  const [y, m, d] = t.split("-").map(Number);
  if (unit === "month") return long ? `${MON[m - 1]} ${y}` : `${MON[m - 1]}${m === 1 ? " " + String(y).slice(2) : ""}`;
  return (unit === "week" && long ? "неделя с " : "") + `${d} ${MON[m - 1]}`;
}
function shopFilter(cur, onPick, shops) {
  return h("div", { class: "seg" }, [["", "Оба магазина"], ...shops.map((x) => [x, x])].map(([v, l]) =>
    h("button", { class: v === cur ? "on" : "", onclick: () => onPick(v) }, l)));
}

function dashView() {
  const page = h("div", { class: "page wide" });
  const body = h("div", { class: "dash-body" }, h("div", { class: "empty" }, "Считаю…"));
  const dates = h("span", { class: "dates" });
  const custom = h("span", { class: "custom", hidden: DASH.range !== "custom" },
    h("input", { type: "date", value: DASH.start || "", onchange: (e) => { DASH.start = e.target.value; load(); } }), "—",
    h("input", { type: "date", value: DASH.end || "", onchange: (e) => { DASH.end = e.target.value; load(); } }));
  const ranges = h("div", { class: "seg" }, [...RANGES, ["custom", "Свой"]].map(([v, l]) =>
    h("button", { class: v === DASH.range ? "on" : "", onclick: (e) => {
      DASH.range = v;
      if (v === "custom" && !DASH.start) [DASH.start, DASH.end] = rangeDates("30");
      ranges.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b === e.target));
      custom.hidden = v !== "custom";
      custom.querySelectorAll("input").forEach((x, i) => { x.value = i ? DASH.end : DASH.start; });
      load();
    } }, l)));
  const shopBox = h("span", {});
  page.append(h("div", { class: "page-head" }, h("h1", {}, "Дашборд"), dates),
    h("div", { class: "filters" }, ranges, custom, shopBox), body);

  async function load() {
    savePref("panel-dash", DASH);
    const [a, b] = rangeDates(DASH.range);
    body.classList.add("loading");
    let data, sum;
    try {
      [data, sum] = await Promise.all([api(`/api/dash?start=${a}&end=${b}&shop=${encodeURIComponent(DASH.shop)}`),
        api("/api/ai/summary").catch(() => ({ items: [] }))]);
    } catch (e) { body.replaceChildren(h("div", { class: "empty" }, e.message)); return; }
    body.classList.remove("loading");
    shopBox.replaceChildren(shopFilter(DASH.shop, (v) => { DASH.shop = v; load(); }, data.shops));
    dates.textContent = `${fmtDay(data.start)} — ${fmtDay(data.end)}`;
    renderDash(body, data, sum.items[0]);
  }
  load();
  return page;
}
function fmtDay(s) { const [y, m, d] = s.split("-"); return `${+d} ${MON[m - 1]} ${y}`; }

// плитка: что это, «сейчас» (цвет — хорошо/плохо/так же) и «было» одинаково крупно, изменение, пояснение
function tile(label, hint, cur, prev, fmt, better, extra) {
  const t = trend(cur, prev, better);
  return h("div", { class: "tile" },
    h("div", { class: "tl" }, label), hint ? h("div", { class: "th2 muted" }, hint) : "",
    h("div", { class: "tpair" },
      h("div", {}, h("div", { class: "tcap" }, "сейчас"), h("div", { class: "tv " + t }, fmt(cur))),
      h("div", {}, h("div", { class: "tcap" }, "было"), h("div", { class: "tv prev" }, fmt(prev)))),
    h("div", { class: "tc" }, change(cur, prev, better) || ""),
    extra ? h("div", { class: "tx muted" }, extra) : "");
}
// ставка — цена просмотра объявления; копейки важны (4–19 ₽)
function bidFmt(x) { return rub(x, x != null && x < 100 && x % 1 ? 1 : 0); }
function bidNow(x) {
  const now = x.mode === "manual" ? bidFmt(x.bid) : x.mode === "auto" ? "автостратегия" : x.mode === "none" ? "без продвижения" : "—";
  return x.rec ? `${now}, Avito советует ${bidFmt(x.rec)}` : now;
}
// топ-3 объявления магазина по продажам: продажи и средняя ставка — сейчас и было, ставка, которая стоит сейчас
function topTile(shop, items) {
  return h("div", { class: "tile top3" },
    h("div", { class: "tl" }, `Топ-3 объявления · ${shop}`),
    h("div", { class: "th2 muted" }, "больше всего продаж за период; ставка — сколько платим Avito за один просмотр объявления"),
    items.length ? h("ol", { class: "top3-list" }, items.map((x) => h("li", {},
      h("a", { href: `https://www.avito.ru/${x.item_id}`, target: "_blank", rel: "noopener noreferrer" }, x.title || `№ ${x.item_id}`),
      h("div", { class: "top3-row" }, h("b", { class: "v-" + trend(x.sales, x.prev_sales, 1) }, `${num(x.sales)} продаж`),
        ` (было ${num(x.prev_sales)}) · выручка ${rub(x.revenue)}`),
      h("div", { class: "top3-row" }, "средняя ставка ", h("b", { class: "v-" + trend(x.avg_bid, x.prev_avg_bid, -1) }, bidFmt(x.avg_bid)),
        ` (было ${bidFmt(x.prev_avg_bid)}) · сейчас ${bidNow(x)}`)))) :
      h("div", { class: "empty" }, "Нет продаж с номером объявления"));
}
function card(title, ...kids) { return h("section", { class: "card" }, h("h3", {}, title), ...kids); }

function renderDash(body, d, summary) {
  const t = d.totals, p = d.prev, shops = d.shops.filter((x) => !DASH.shop || x === DASH.shop);
  const labels = d.series.map((x) => bucketLabel(x.t, d.unit));
  const tipTitle = (i) => bucketLabel(d.series[i].t, d.unit, true);
  const unitWord = { day: "по дням", week: "по неделям", month: "по месяцам" }[d.unit];
  const hint = "наведите на столбик — точные цифры";

  const span = Math.round((Date.parse(d.end) - Date.parse(d.start)) / 864e5) + 1;
  const compare = h("div", { class: "compare" },
    h("b", {}, `Сейчас — ${fmtDay(d.start)} — ${fmtDay(d.end)} (${span} дн.)`), ". ",
    h("b", {}, `Было — ${fmtDay(d.prev_start)} — ${fmtDay(d.prev_end)}`), ` — столько же дней сразу перед этим. `,
    h("span", { class: "legend-c" }, h("i", { class: "dot good" }), "лучше, ", h("i", { class: "dot bad" }), "хуже, ", h("i", { class: "dot flat" }), "так же (±2%)"));
  const tiles = h("div", { class: "tiles dash-tiles" },
    tile("Выручка", "все деньги от клиентов", t.revenue, p.revenue, rub, 1, t.estimated ? `${pct(t.estimated / t.revenue, 0)} суммы — по прайсу (в чате суммы не нашли)` : ""),
    tile("Прибыль", "выручка минус все расходы", t.profit, p.profit, rub, 1, t.margin != null ? `с каждых 100 ₽ остаётся ${Math.round(t.margin * 100)} ₽ (было ${p.margin != null ? Math.round(p.margin * 100) : "—"} ₽)` : ""),
    tile("Прибыль с одного объявления", "прибыль, делённая на объявления, которые показывались", t.profit_per_ad, p.profit_per_ad, rub, 1,
      `объявлений в работе ${num(t.ads)} (было ${num(p.ads)})`),
    tile("Расходы", "реклама, учётки, налог, эквайринг, прочее", t.expenses, p.expenses, rub, -1,
      [`реклама ${short(t.avito)}`, t.stock && `учётки ${short(t.stock)}`, t.tax && `налог ${short(t.tax)}`, t.acq && `эквайринг ${short(t.acq)}`, t.own && `прочее ${short(t.own)}`].filter(Boolean).join(" · ")),
    tile("Продаж", "сколько раз купили", t.sales, p.sales, (x) => num(x) + " шт", 1),
    tile("Новые покупатели", "купили у нас впервые", t.new_sales, p.new_sales, (x) => num(x) + " чел", 1,
      `повторных покупок ${num(t.sales - t.new_sales)} · реклама на одного нового ${rub(t.new_cost)} (было ${rub(p.new_cost)})`),
    tile("Средний чек", "сколько в среднем платит клиент", t.avg_check, p.avg_check, rub, 1),
    tile("Реклама на 1 продажу", "во сколько реклама на Avito обошлась за одну продажу", t.cost_per_sale, p.cost_per_sale, rub, -1),
    tile("Из написавших купили", "доля покупок от контактов на Avito", t.conversion, p.conversion, pct, 1, `написали ${num(t.contacts)} (было ${num(p.contacts)})`),
    tile("Средняя ставка за просмотр", "сколько в среднем платим Avito за один просмотр объявления", t.avg_bid, p.avg_bid, bidFmt, -1,
      t.be_bid == null ? "" : `окупается до ${bidFmt(t.be_bid)}; с прибылью 300 ₽ с продажи — до ${bidFmt(Math.max(0, t.target_bid))}`));

  const tops = h("div", { class: "tiles tiles-top" }, Object.entries(d.top_ads || {}).map(([s, items]) => topTile(s, items)));

  const ai = summary ? h("section", { class: "card ai-card" },
    h("h3", {}, "Коротко за ", fmtDay(summary.day), " — пишет ИИ", h("a", { href: "#/ai", class: "more" }, "спросить ИИ →")),
    h("div", { class: "md" }, ...md(summary.text))) : null;

  const revenue = card(`Выручка ${unitWord} — сколько заплатили клиенты`, h("div", { class: "card-hint" }, hint), barChart({ buckets: labels, tipTitle,
    series: shops.map((x) => ({ label: x, color: SHOP_COLOR[x] || "s3", values: d.series.map((b) => b.revenue[x] || 0) })) }));
  const costs = card(`Расходы ${unitWord} — на что ушли деньги`, h("div", { class: "card-hint" }, hint), barChart({ buckets: labels, tipTitle, height: 200,
    series: [{ label: "Реклама Avito", color: "s2", values: d.series.map((b) => b.avito) },
             { label: "Закупка учёток", color: "s4", values: d.series.map((b) => b.stock) },
             { label: "Налог 6%", color: "s3", values: d.series.map((b) => b.tax) },
             { label: "Эквайринг 0,7%", color: "muted", values: d.series.map((b) => b.acq || 0) },
             { label: "Прочие расходы", color: "s1", values: d.series.map((b) => b.own) }].filter((x, i) => i === 0 || x.values.some(Boolean)) }));
  const profit = card(`Прибыль ${unitWord} — что осталось после всех расходов`, h("div", { class: "card-hint" }, "ниже нуля — в этот день потратили больше, чем заработали"), barChart({ buckets: labels, tipTitle, height: 200, stacked: false,
    series: [{ label: "Прибыль", color: "s3", values: d.series.map((b) => b.profit) }] }));
  const funnel = card("Путь клиента на Avito", h("div", { class: "card-hint" }, "сколько посмотрели объявления → сколько написали → сколько купили"), hbars([
    { label: "Посмотрели объявление", value: t.views }, { label: "Написали или позвонили", value: t.contacts, sub: pct(t.views ? t.contacts / t.views : null) + " от посмотревших" },
    { label: "Купили", value: t.sales, sub: pct(t.conversion) + " от написавших" }], { fmt: num, color: "s1" }));
  const pay = card("Как платили клиенты", h("div", { class: "card-hint" }, "выручка по способу оплаты, шт — сколько продаж"), hbars(d.by_pay.map((x) => ({ label: x.pay, value: +x.revenue, sub: num(x.n) + " шт", color: PAY_COLOR[x.pay] || "muted" }))));
  const terms = card("Что покупают", h("div", { class: "card-hint" }, "выручка по сроку подписки и типу: консоль, ПК, личный аккаунт"), hbars(d.by_term.map((x) => ({ label: x.label, value: +x.revenue, sub: num(x.n) + " шт" }))));
  const total = d.spend_tree.reduce((a, n) => a + n.amount, 0), totalPrev = d.spend_tree.reduce((a, n) => a + (n.prev || 0), 0);
  const kinds = card("На что потратили деньги", h("div", { class: "card-hint" }, "нажмите на строку ▸ — откроется подробнее: виды рекламы, сроки учёток, магазины"),
    d.spend_tree.length ? treeTable({ rows: d.spend_tree,
    columns: [{ label: "Статья расходов" }, { label: "Сейчас", cell: (n) => rub(n.amount), cls: "r b" },
      { label: "Было", cell: (n) => rub(n.prev || 0), cls: "r" }, { label: "Изменение", cell: (n) => change(n.amount, n.prev || 0, -1) || "" },
      { label: "Доля от всех расходов", cell: (n) => pct(total ? n.amount / total : null, 0) }],
    total: { label: "Всего", amount: total, prev: totalPrev } }) : h("div", { class: "empty" }, "Расходов за период нет"));

  const top = card("Объявления: кто зарабатывает, а кто теряет деньги",
    h("div", { class: "card-hint" }, "прибыль объявления = выручка − закупка проданных мест − налог − эквайринг − реклама этого объявления. ",
      "Ставка зелёная — платим за просмотр меньше, чем объявление окупает; красная — переплачиваем. «Было» — тот же отрезок до выбранного"),
    d.top_items.length ? h("div", { class: "tbl-wrap" }, h("table", { class: "tbl top-ads" },
      h("thead", {}, h("tr", {}, ["Объявление", "Продаж", "Выручка", "Реклама", "Реклама на 1 продажу",
        "Ставка / окупается до", "Купили из написавших", "Прибыль", "Было", ""].map((t, k) => h("th", { class: k ? "r" : "" }, t)))),
      h("tbody", {}, ["best", "worst"].flatMap((g) => {
        const rows = d.top_items.filter((x) => x.group === g);
        if (!rows.length) return [];
        const cols = 10;
        return [h("tr", { class: "grp" }, h("td", { colspan: cols }, g === "best" ? "Больше всего заработали" : "Больше всего потеряли")),
          ...rows.map((x) => {
            // мало просмотров — продажи из старых чатов объявления, ставка «окупается до» не имеет смысла
            const be = (x.views || 0) >= 50 ? x.breakeven_bid : null;
            const bidCls = x.avg_bid == null || be == null ? "" : x.avg_bid <= be ? "v-good" : "v-bad";
            return h("tr", {},
              h("td", { class: "wrap" }, h("a", { href: `https://www.avito.ru/${x.item_id}`, target: "_blank", rel: "noopener noreferrer" }, x.title || `№ ${x.item_id}`),
                h("div", { class: "muted small" }, [DASH.shop ? "" : x.shop, x.status && x.status !== "active" ? "снято с публикации" : ""].filter(Boolean).join(" · "))),
              h("td", { class: "r" }, `${num(x.sales || 0)}`, h("span", { class: "muted small" }, ` (было ${num(x.prev_sales || 0)})`)),
              h("td", { class: "r" }, x.revenue ? rub(x.revenue) : "—"),
              h("td", { class: "r" }, x.spend ? rub(x.spend) : "—"),
              h("td", { class: "r" }, x.sale_cost == null ? "—" : h("span", { class: "v-" + trend(x.sale_cost, x.prev_sale_cost, -1) }, rub(x.sale_cost))),
              h("td", { class: "r" }, x.avg_bid == null ? "—" : h("span", { class: bidCls }, bidFmt(x.avg_bid)), be == null ? "" : ` / ${bidFmt(Math.max(0, be))}`),
              h("td", { class: "r" }, pct(x.conversion)),
              h("td", { class: "r b" }, h("span", { class: x.profit >= 0 ? "v-good" : "v-bad" }, rub(x.profit))),
              h("td", { class: "r" }, x.prev_profit == null ? "—" : rub(x.prev_profit)),
              h("td", { class: "r" }, x.prev_profit == null ? "" : change(x.profit, x.prev_profit, 1) || ""));
          })];
      })))) :
    h("div", { class: "empty" }, "Нет продаж и расходов по объявлениям за период"));

  const sumRows = (rows) => rows.reduce((a, m) => { ["sales", "revenue", "avito", "stock", "tax", "acq", "own", "profit"].forEach((k) => { a[k] = (a[k] || 0) + (m[k] || 0); }); return a; }, {});
  const byMonth = {};
  d.months.forEach((m) => { (byMonth[m.month] = byMonth[m.month] || []).push(m); });
  const monthRows = Object.keys(byMonth).sort().reverse().map((k) => ({ label: bucketLabel(k, "month", true), ...sumRows(byMonth[k]),
    children: byMonth[k].sort((x, y) => y.revenue - x.revenue).map((m) => ({ label: m.shop, ...m })) }));
  const money = (k, cls) => ({ label: { revenue: "Выручка", avito: "Реклама Avito", stock: "Закупка учёток", tax: "Налог 6%", acq: "Эквайринг 0,7%", own: "Прочие расходы", profit: "Прибыль" }[k], cell: (n) => n[k] ? rub(n[k]) : "—", cls });
  const months = card("Деньги по месяцам: заработали, потратили, осталось", h("div", { class: "card-hint" }, "нажмите на месяц ▸ — увидите каждый магазин отдельно. Учётки и общие расходы поделены между магазинами по числу их продаж"),
    monthRows.length ? treeTable({ rows: monthRows,
    columns: [{ label: "Месяц" }, { label: "Продаж, шт", cell: (n) => n.sales ? num(n.sales) : "—" }, money("revenue"), money("avito"),
      money("stock"), money("tax"), money("acq"), money("own"), money("profit", "r b")],
    total: { label: "Итого за период", ...sumRows(d.months) } }) : h("div", { class: "empty" }, "Нет данных за период"));

  const note = h("div", { class: "foot-note muted" },
    "Выручка — продажи обоих магазинов (поддержка без оплаты не считается); сумма — из реквизитов в чате, не нашлась — по текущему прайсу («оценка»). ",
    "Расходы Avito и воронка — статистика Avito", d.sync ? `, обновлено ${full(d.sync.at)}` : " — ещё загружаются (первый раз — за год, пару минут)", ". ",
    "Налог — 6% с выручки продаж с оплатой на ИП и через Platega. Эквайринг — 0,7% с выручки продаж с оплатой на ИП (комиссия банка). Закупка учёток — каждая учётка таблицы в день активации по закупочному прайсу её срока плюс 1,5% комиссии за конвертацию в USDT (прайс — в «Расходах»)",
    t.unpriced ? `; без цены — ${t.unpriced} шт. (срока нет в прайсе)` : "", ". ",
    "Продажи, которые оформлены вручную в чате, попадают сюда на следующий день около 10:00. Закупка учёток и общие расходы делятся между магазинами по числу их продаж в месяце.");
  body.replaceChildren(compare, h("div", { class: "tiles-box" }, tiles), tops, ai || "", h("div", { class: "grid2" }, revenue, profit), h("div", { class: "grid2" }, costs, funnel),
    h("div", { class: "stack" }, months, kinds), h("div", { class: "grid2" }, pay, terms), h("div", { class: "stack" }, top), note);
  sizeBars(body);
}

// короткая разметка ответов ИИ: строки, «• » пункты, **жирный** — только через textContent
function md(text) {
  return String(text || "").split("\n").filter((l) => l.trim()).map((line) => {
    const li = /^\s*([•\-*]|\d+\.)\s+/.test(line);
    const parts = line.replace(/^\s*([•\-*]|\d+\.)\s+/, "").split(/\*\*(.+?)\*\*/g)
      .map((x, i) => i % 2 ? h("b", {}, x) : x);
    return h(li ? "li" : "p", {}, ...parts);
  });
}
