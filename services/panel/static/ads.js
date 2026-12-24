// Реклама: ставка и просмотры со сравнением, каждое объявление (расход, контакты, продажи, прибыль), сегодня по часам, когда покупают, по неделям.
"use strict";

const ADS = loadPref("panel-ads", { tab: "stat", range: "30", shop: "", stat: "today" });
const ADS_SHOPS = ["GameNonStop", "PREMIUM MARKET"];
const DOW = ["", "Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"];
const DOW_FULL = ["", "Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"];

function adsView() {
  const page = h("div", { class: "page wide" });
  const body = h("div", {}, h("div", { class: "empty" }, "Загрузка…"));
  const tabs = h("div", { class: "seg" }, [["stat", "Ставка и просмотры"], ["ads", "Объявления"], ["today", "Сегодня по часам"], ["demand", "Когда покупают"], ["weekly", "По неделям"], ["bidder", "Биддер"]]
    .map(([v, l]) => h("button", { class: v === ADS.tab ? "on" : "", onclick: (e) => {
      ADS.tab = v; tabs.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b === e.target)); draw(); } }, l)));
  const ranges = h("div", { class: "seg" }, RANGES.map(([v, l]) => h("button", { class: v === ADS.range ? "on" : "", onclick: (e) => {
    ADS.range = v; ranges.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b === e.target)); draw(); } }, l)));
  const stats = h("div", { class: "seg" }, STAT_RANGES.map(([v, l]) => h("button", { class: v === ADS.stat ? "on" : "", onclick: (e) => {
    ADS.stat = v; stats.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b === e.target)); draw(); } }, l)));
  const shops = h("div", { class: "seg" }, [["", "Оба магазина"], ...ADS_SHOPS.map((x) => [x, x])].map(([v, l]) =>
    h("button", { class: v === ADS.shop ? "on" : "", onclick: (e) => {
      ADS.shop = v; shops.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b === e.target)); draw(); } }, l)));
  page.append(h("div", { class: "page-head" }, h("h1", {}, "Реклама на Avito"),
      h("span", { class: "muted small" }, "что приносит каждое объявление и когда реклама работает")),
    h("div", { class: "filters" }, tabs), h("div", { class: "filters" }, ranges, stats, shops), body);

  async function draw() {
    savePref("panel-ads", ADS);
    stats.hidden = ADS.tab !== "stat";
    ranges.hidden = ADS.tab === "stat" || ADS.tab === "today" || ADS.tab === "weekly" || ADS.tab === "bidder";
    body.classList.add("loading");
    try {
      const shop = encodeURIComponent(ADS.shop);
      const [a, b] = rangeDates(ADS.range);
      if (ADS.tab === "stat") body.replaceChildren(...statTab(await api(`/api/bidstat?range=${ADS.stat}&shop=${shop}`)));
      else if (ADS.tab === "ads") body.replaceChildren(...adsTab(await api(`/api/ads?start=${a}&end=${b}&shop=${shop}`), a, b));
      else if (ADS.tab === "today") body.replaceChildren(...todayTab(await api(`/api/today?shop=${shop}`)));
      else if (ADS.tab === "demand") body.replaceChildren(...demandTab(await api(`/api/demand?start=${a}&end=${b}&shop=${shop}`)));
      else if (ADS.tab === "bidder") body.replaceChildren(...(PLAT === "ps" ? [h("div", { class: "card empty" },   // биддер ведёт только Xbox
        "Биддер объявления PlayStation не ведёт: ставки PS — вручную. Подключим, когда у объявлений PS наберётся статистика продаж.")]
        : bidderTab(await api(`/api/bidder?shop=${shop}`), draw)));
      else body.replaceChildren(...weeklyTab(await api(`/api/weekly?weeks=12&shop=${shop}`)));
    } catch (e) { body.replaceChildren(h("div", { class: "empty" }, e.message)); }
    body.classList.remove("loading");
    sizeBars(body);
  }
  draw();
  return page;
}

// средняя ставка и просмотры за период против такого же перед ним: итог → магазин → объявление (03.12)
const STAT_RANGES = [["today", "Сегодня"], ["yesterday", "Вчера"], ["7", "7 дней"], ["30", "30 дней"]];
const dm = (x) => { const [, m, d] = x.split("-"); return `${d}.${m}`; };
const span2 = (a, b) => a === b ? dm(a) : `${dm(a)}–${dm(b)}`;

function statTab(d) {
  const t = d.total, hm = d.as_of && new Date(d.as_of).toLocaleTimeString("ru-RU", { ...MSK, hour: "2-digit", minute: "2-digit" });
  const prevName = d.range !== "today" ? span2(d.prev_start, d.prev_end) : d.full_day ? "вчера за весь день" : `вчера к ${hm}`;
  const curName = d.range !== "today" ? span2(d.start, d.end) : hm ? `сегодня к ${hm}` : "сегодня";
  // сегодня против целого вчера: количество не сравниваем, только ставку
  const cmp = (cur, prev, better, ratio) => d.full_day && !ratio ? "" : change(cur, prev, better) || "";
  const cell = (k, fmt, better, ratio) => (n) => h("div", { class: "stat-c" }, h("div", { class: "b" }, fmt(n[k])),
    h("div", { class: "small muted" }, `было ${fmt(n["prev_" + k])} `, cmp(n[k], n["prev_" + k], better, ratio)));
  const pair = (label, hint, k, fmt, better, ratio) => h("div", { class: "tile" }, h("div", { class: "tl" }, label), h("div", { class: "th2 muted" }, hint),
    h("div", { class: "tpair" },
      h("div", {}, h("div", { class: "tcap" }, curName), h("div", { class: "tv " + (d.full_day && !ratio ? "" : trend(t[k], t["prev_" + k], better)) }, fmt(t[k]))),
      h("div", {}, h("div", { class: "tcap" }, prevName), h("div", { class: "tv prev" }, fmt(t["prev_" + k])))),
    h("div", { class: "tc" }, cmp(t[k], t["prev_" + k], better, ratio)));
  const ad = (x) => ({ ...x, label: h("a", { href: `https://www.avito.ru/${x.item_id}`, target: "_blank", rel: "noopener noreferrer" }, x.label) });
  const root = { ...t, children: t.children.map((s) => ({ ...s, children: s.children.map(ad) })) };
  const bidCur = (n) => n.item_id == null ? "" : n.bid_mode === "manual" ? bidFmt(n.bid) : n.bid_mode === "auto" ? "автостратегия" : "без продвижения";
  return [
    h("div", { class: "tiles" },
      pair("Средняя ставка", "сколько платим за один просмотр", "avg_bid", bidFmt, -1, true),
      pair("Просмотры", "сколько раз открыли объявления", "views", num, 1),
      pair("Расход", "списано за объявления, без тарифа магазина", "spend", rub, -1),
      pair("Контакты", "написали или позвонили", "contacts", num, 1)),
    d.full_day ? h("div", { class: "card note-card" }, "Замеров за вчера к этому же часу ещё нет: кабинет начал их собирать 3 декабря. Пока рядом — вчера за весь день, поэтому просмотры, расход и контакты в процентах не сравниваем. Через сутки сравнение будет час в час.") : null,
    card(`Ставка и просмотры: ${curName} против ${prevName}`,
      h("div", { class: "card-hint" }, "итог ▸ магазин ▸ объявление: нажмите на строку, чтобы раскрыть. Средняя ставка — расход, делённый на просмотры"),
      t.views || t.prev_views ? treeTable({ id: "ads-stat", rows: [root], openFirst: true, columns: [{ label: "Итог ▸ магазин ▸ объявление" },
        { label: "Средняя ставка", cell: cell("avg_bid", bidFmt, -1, true), val: (n) => n.avg_bid }, { label: "Просмотры", cell: cell("views", num, 1), val: (n) => n.views },
        { label: "Расход", cell: cell("spend", rub, -1), val: (n) => n.spend }, { label: "Контакты", cell: cell("contacts", num, 1), val: (n) => n.contacts },
        { label: "Ставка сейчас", cell: bidCur, val: (n) => n.bid_mode === "manual" ? n.bid : null }] }) : h("div", { class: "empty" }, "За эти дни просмотров не было")),
  ].filter(Boolean);
}

// цена контакта против окупаемой: зелёная — ниже окупаемой, красная — дороже
function costCell(cost, breakeven) {
  if (cost == null) return "—";
  const t = breakeven == null ? "none" : cost <= breakeven * 0.98 ? "good" : cost <= breakeven * 1.02 ? "flat" : "bad";
  return h("span", { class: "v-" + t }, rub(cost));
}
// средняя ставка против окупаемой: дороже — объявление в минус
function bidTrend(n) { return n.breakeven_bid == null ? "none" : n.avg_bid <= n.breakeven_bid * 0.98 ? "good" : n.avg_bid <= n.breakeven_bid * 1.02 ? "flat" : "bad"; }
function moneyCell(x) { return x == null ? "—" : h("span", { class: x >= 0 ? "v-good" : "v-bad" }, rub(x)); }

function adsTab(d, a, b) {
  const detail = h("div", {});
  const summary = h("div", { class: "tiles" }, d.shops.map((s) => h("div", { class: "tile" },
    h("div", { class: "tl" }, s.title), h("div", { class: "th2 muted" }, "сколько можно платить за контакт, чтобы не уйти в минус"),
    h("div", { class: "tpair" },
      h("div", {}, h("div", { class: "tcap" }, "платим сейчас"), h("div", { class: "tv " + (s.breakeven == null || s.contact_cost == null ? "" : s.contact_cost <= s.breakeven ? "good" : "bad") }, rub(s.contact_cost))),
      h("div", {}, h("div", { class: "tcap" }, "окупается до"), h("div", { class: "tv prev" }, rub(s.breakeven)))),
    h("div", { class: "tx muted" }, `с продажи после закупки мест, налога и эквайринга остаётся ${rub(s.sales ? s.margin / s.sales : null)}, из написавших покупает ${pct(s.conversion)}`),
    h("div", { class: "tx muted" }, "ставка за просмотр: средняя ", h("b", { class: "v-" + bidTrend(s) }, bidFmt(s.avg_bid)), `, окупается до ${bidFmt(s.breakeven_bid)}`))));
  const rows = d.shops.map((s) => ({ ...s, label: s.title, children: s.items.map((i) => ({ ...i,
    label: h("span", {}, i.item_id ? h("a", { href: `https://www.avito.ru/${i.item_id}`, target: "_blank", rel: "noopener noreferrer" }, i.title) : i.title,
      i.status && i.status !== "active" ? h("span", { class: "badge" }, i.status === "old" ? "снято" : i.status) : null) })) }));
  const table = treeTable({ id: "ads-list", rows, openFirst: d.shops.length === 1, columns: [
    { label: "Магазин ▸ объявление" },
    { label: "Расход", cell: (n) => n.spend ? rub(n.spend) : "—", val: (n) => n.spend || 0 },
    { label: "Просмотры", cell: (n) => num(n.views), val: (n) => n.views },
    { label: "Контакты", cell: (n) => num(n.contacts), val: (n) => n.contacts },
    { label: "Цена контакта", cell: (n) => costCell(n.contact_cost, n.breakeven), val: (n) => n.contact_cost },
    { label: "Окупается до", cell: (n) => n.breakeven == null ? "—" : rub(n.breakeven), val: (n) => n.breakeven },
    { label: "Ставка средняя", cell: (n) => n.avg_bid == null ? "—" : h("span", { class: "v-" + bidTrend(n) }, bidFmt(n.avg_bid)), val: (n) => n.avg_bid },
    { label: "Ставка окупается до", cell: (n) => n.breakeven_bid == null ? "—" : bidFmt(n.breakeven_bid), val: (n) => n.breakeven_bid },
    { label: "Ставка сейчас", cell: (n) => n.item_id ? bidNow({ mode: n.bid_mode, bid: n.bid, rec: n.rec }) : "", val: (n) => n.item_id && n.bid_mode === "manual" ? n.bid : null },
    { label: "Продаж (новых)", cell: (n) => n.sales ? `${num(n.sales)} (${num(n.new_sales || 0)})` : "—", val: (n) => n.sales || 0 },
    { label: "Выручка", cell: (n) => n.revenue ? rub(n.revenue) : "—", val: (n) => n.revenue || 0 },
    { label: "Прибыль", cell: (n) => moneyCell(n.profit), cls: "r b", val: (n) => n.profit },
    { label: "", cell: (n) => n.item_id ? h("button", { class: "link", type: "button", onclick: (e) => { e.stopPropagation(); showItem(detail, n, a, b); } }, "по дням") : "", cls: "act" },
  ] });
  const loaded = Object.entries(d.loaded_from || {}).map(([s, from]) => `${s} — с ${fmtDay(from)}`).join(", ");
  return [summary,
    card("Объявления: на что ушли деньги и что принесли", h("div", { class: "card-hint" }, "нажмите на магазин ▸ — список объявлений. Цена контакта зелёная — объявление окупается, красная — работает в минус. «по дням» — график одного объявления"), table),
    detail,
    h("div", { class: "foot-note muted" }, "Прибыль объявления = выручка − закупка мест (консоль — половина цены учётки срока, ПК — вся; с комиссией 1,5% за USDT) − налог 6% с оплат на ИП и Platega − эквайринг 0,7% с оплат на ИП − расход Avito на это объявление (тариф магазина сюда не входит). «Окупается до» — сколько можно платить за контакт, чтобы прибыль была ноль. ",
      loaded ? `Статистика по объявлениям: ${loaded}; история за год догружается в фоне (Avito отдаёт один день в минуту).` : "Статистика по объявлениям ещё загружается.")];
}

async function showItem(box, n, a, b) {
  box.replaceChildren(h("div", { class: "empty" }, "Загрузка…"));
  let d;
  try { d = await api(`/api/ads/item/${n.item_id}?start=${a}&end=${b}`); } catch (e) { box.replaceChildren(h("div", { class: "empty" }, e.message)); return; }
  const labels = d.days.map((x) => bucketLabel(x.day, "day"));
  const tipTitle = (i) => fmtDay(d.days[i].day);
  box.replaceChildren(card(`По дням: ${n.title}`, h("div", { class: "grid2" },
    h("div", {}, h("div", { class: "card-hint" }, "расход Avito на это объявление, ₽"),
      barChart({ buckets: labels, tipTitle, height: 180, series: [{ label: "Расход", color: "s2", values: d.days.map((x) => x.spend) }] })),
    h("div", {}, h("div", { class: "card-hint" }, "контакты и продажи, шт"),
      barChart({ buckets: labels, tipTitle, height: 180, stacked: false, fmt: num, series: [
        { label: "Контакты", color: "s1", values: d.days.map((x) => x.contacts) },
        { label: "Продажи", color: "s3", values: d.days.map((x) => x.sales) }] })))));
  box.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function todayTab(d) {
  const hours = d.today.map((x) => String(x.hour).padStart(2, "0"));
  const tipTitle = (i) => `${hours[i]}:00–${hours[i]}:59`;
  const spendT = d.today.reduce((s, x) => s + x.spend, 0), spendY = d.yesterday.slice(0, d.hour + 1).reduce((s, x) => s + x.spend, 0);
  const salesT = d.today.reduce((s, x) => s + x.sales, 0), salesY = d.yesterday.slice(0, d.hour + 1).reduce((s, x) => s + x.sales, 0);
  const bal = d.balance.map((b) => `${b.shop}: рекламный счёт ${b.cpa == null ? "—" : rub(+b.cpa)}, кошелёк ${rub(+b.real)} (на ${new Date(b.at).toLocaleTimeString("ru-RU", { timeZone: "Europe/Moscow", hour: "2-digit", minute: "2-digit" })})`).join(" · ");
  return [h("div", { class: "tiles" },
      tile("Потрачено на рекламу сегодня", `до ${d.hour}:59, по замерам рекламного счёта Avito`, spendT, spendY, rub, -1, "было — вчера к этому же часу"),
      tile("Продаж сегодня", "по заказам, прошедшим через бота", salesT, salesY, (x) => num(x) + " шт", 1, "было — вчера к этому же часу"),
      tile("Реклама на 1 продажу сегодня", "", salesT ? spendT / salesT : null, salesY ? spendY / salesY : null, rub, -1)),
    card("Расход на рекламу по часам — сегодня и вчера", h("div", { class: "card-hint" }, "по замерам рекламного счёта Avito раз в 5 минут: счёт уменьшился — деньги ушли на рекламу. Наведите на столбик"),
      barChart({ buckets: hours, tipTitle, height: 220, stacked: false, series: [
        { label: "Сегодня", color: "s2", values: d.today.map((x) => x.spend) },
        { label: "Вчера", color: "muted", values: d.yesterday.map((x) => x.spend) }] })),
    card("Продажи по часам — сегодня и вчера", h("div", { class: "card-hint" }, "если в часы с расходом продаж нет — реклама в это время работает впустую"),
      barChart({ buckets: hours, tipTitle, height: 200, stacked: false, fmt: (x) => num(x) + " шт", series: [
        { label: "Сегодня", color: "s1", values: d.today.map((x) => x.sales) },
        { label: "Вчера", color: "muted", values: d.yesterday.map((x) => x.sales) }] })),
    h("div", { class: "foot-note muted" }, `Баланс сейчас — ${bal || "ещё нет замеров"}. Пополнения счёта в расход не считаются. `,
      "Продажи, которые оформлены вручную в чате, попадают сюда на следующий день около 10:00 — сегодня видны только продажи через бота. ",
      d.first_point ? `Замеры рекламного счёта идут с ${full(d.first_point)}.` : "")];
}

function termHeat(rows) {
  if (!rows.length) return null;
  const months = [...new Set(rows.map((r) => r.months))].sort((x, y) => x - y);
  const at = {};
  let max = 0;
  rows.forEach((r) => { at[r.months + ":" + r.hour] = r; max = Math.max(max, r.n); });
  const avg = Array.from({ length: 24 }, (_, hr) => {
    const rs = rows.filter((r) => r.hour === hr), n = rs.reduce((s, r) => s + r.n, 0);
    return n ? rs.reduce((s, r) => s + r.months * r.n, 0) / n : null;
  });
  return h("div", { class: "heat terms" },
    h("div", { class: "heat-row" }, h("span", { class: "heat-l" }), Array.from({ length: 24 }, (_, i) => h("span", { class: "heat-h" }, i % 3 ? "" : String(i)))),
    months.map((m) => h("div", { class: "heat-row" }, h("span", { class: "heat-l" }, `${m} мес`),
      Array.from({ length: 24 }, (_, hr) => {
        const g = at[m + ":" + hr], n = g ? g.n : 0, lvl = max ? Math.ceil(n / max * 5) : 0;
        return h("span", { class: "heat-c l" + lvl, title: `${m} мес, ${hr}:00–${hr}:59 — продаж ${n}${g ? ", " + rub(g.revenue) : ""}` }, n ? String(n) : "");
      }))),
    h("div", { class: "heat-row" }, h("span", { class: "heat-l" }, "ср."),
      avg.map((v, hr) => h("span", { class: "heat-h", title: v == null ? "" : `${hr}:00 — средний срок ${v.toFixed(1)} мес` }, v == null ? "" : v.toFixed(1)))));
}

function demandTab(d) {
  const grid = {};
  let max = 0;
  d.grid.forEach((g) => { grid[g.dow + ":" + g.hour] = g; max = Math.max(max, g.n); });
  const heat = h("div", { class: "heat" },
    h("div", { class: "heat-row" }, h("span", { class: "heat-l" }), Array.from({ length: 24 }, (_, i) => h("span", { class: "heat-h" }, i % 3 ? "" : String(i)))),
    [1, 2, 3, 4, 5, 6, 7].map((dow) => h("div", { class: "heat-row" }, h("span", { class: "heat-l" }, DOW[dow]),
      Array.from({ length: 24 }, (_, hr) => {
        const g = grid[dow + ":" + hr], n = g ? g.n : 0, lvl = max ? Math.ceil(n / max * 5) : 0;
        return h("span", { class: "heat-c l" + lvl, title: `${DOW_FULL[dow]}, ${hr}:00–${hr}:59 — продаж ${n}${g ? ", " + rub(g.revenue) : ""}` }, n ? String(n) : "");
      }))));
  const best = [...d.weekdays].sort((x, y) => y.sales - x.sales);
  const table = flatTable({ id: "ads-dow", items: d.weekdays,
    columns: [["День недели", "dow"], ["Продаж в день", "sales"], ["Контактов в день", "contacts"], ["Реклама в день", "spend"], ["Из написавших купили", "conversion"], ["Выручка в день", "revenue"]]
      .map(([label, k], i) => ({ label, cls: i ? "r" : "", val: (w) => w[k] })),
    row: (w) => h("tr", { class: w.dow === best[0].dow ? "best" : w.dow === best[6].dow ? "worst" : "" },
      h("td", {}, DOW_FULL[w.dow], w.dow === best[0].dow ? " — лучший" : w.dow === best[6].dow ? " — слабый" : ""),
      h("td", { class: "r" }, w.sales.toLocaleString("ru-RU", { maximumFractionDigits: 1 })),
      h("td", { class: "r" }, w.contacts.toLocaleString("ru-RU", { maximumFractionDigits: 0 })),
      h("td", { class: "r" }, rub(w.spend)), h("td", { class: "r" }, pct(w.conversion)), h("td", { class: "r" }, rub(w.revenue))) });
  const terms = termHeat(d.terms || []);
  return [card("Продажи по дням недели и часам", h("div", { class: "card-hint" }, `чем темнее клетка, тем больше продаж в этот час за ${fmtDay(d.start)} — ${fmtDay(d.end)}; наведите на клетку — точные цифры`), heat),
    terms ? card("Какой срок покупают в какой час", h("div", { class: "card-hint" }, "продаж каждого срока подписки по часам (МСК) за выбранный период; внизу — средний срок покупки в этот час"), terms) : null,
    card("Дни недели в среднем", h("div", { class: "card-hint" }, "сколько в среднем за один такой день: продаж, контактов, расхода на рекламу"), table),
    h("div", { class: "foot-note muted" }, "Время продажи — когда пришла оплата (по заказу бота) или когда владелец выдал учётку в чате.")];
}

function weeklyTab(d) {
  const wk = (s) => { const [y, m, dd] = s.split("-").map(Number); const e = new Date(y, m - 1, dd + 6); return `${dd} ${MON[m - 1]} — ${e.getDate()} ${MON[e.getMonth()]}`; };
  const rows = d.weeks.map((w) => ({ ...w, label: wk(w.week) + (w.week === d.current_week_from ? " (идёт)" : ""), ord: w.week,
    children: w.children.map((c) => ({ ...c, label: c.shop })) }));
  const withPrev = (k, fmt, better) => (n) => h("span", {}, fmt(n[k]), " ", n.prev ? change(n[k], n.prev[k], better) || "" : "");
  return [card("Неделя за неделей", h("div", { class: "card-hint" }, "неделя — с понедельника по воскресенье; нажмите на неделю ▸ — каждый магазин отдельно; ▲▼ — изменение к прошлой неделе"),
      treeTable({ id: "ads-weekly", rows, columns: [
        { label: "Неделя" },
        { label: "Просмотры", cell: (n) => num(n.views), val: (n) => n.views },
        { label: "Контакты", cell: withPrev("contacts", num, 1), val: (n) => n.contacts },
        { label: "Продаж (новых)", cell: (n) => h("span", {}, `${num(n.sales)} (${num(n.new_sales)})`, " ", n.prev ? change(n.sales, n.prev.sales) || "" : ""), val: (n) => n.sales },
        { label: "Выручка", cell: (n) => rub(n.revenue), val: (n) => n.revenue },
        { label: "Реклама", cell: withPrev("spend", rub, -1), val: (n) => n.spend },
        { label: "Цена контакта", cell: (n) => costCell(n.contact_cost, n.breakeven), val: (n) => n.contact_cost },
        { label: "Из написавших купили", cell: (n) => pct(n.conversion), val: (n) => n.conversion },
        { label: "Объявлений в работе", cell: (n) => n.active ? num(n.active) : "—", val: (n) => n.active || null },
        { label: "Прибыль", cell: withPrev("profit", rub, 1), cls: "r b", val: (n) => n.profit },
      ] })),
    h("div", { class: "foot-note muted" }, "Прибыль здесь — выручка минус закупка мест (половина цены учётки срока на консоли, с комиссией 1,5% за USDT), налог 6%, эквайринг 0,7% и реклама Avito. «Объявлений в работе» — с просмотрами за неделю; считается, когда загружена статистика по объявлениям.")];
}

// биддер: режим, кого ведёт, настройки, решения и журнал (bidder.py). Ставки в Avito меняет только режим «Работает» и
// только когда запись включена на сервере (BIDDER_LIVE=1)
// 22.12, Леонид: «оставь только работает или не работает»; включение — всегда по правилам (топ-5 и «стрельнувшие»)
const BID_MODES = [["off", "Не работает"], ["auto", "Работает"]];
const BID_MODE_HINT = {
  off: "Ничего не делает. Ниже — расчёт по запросу: что поставил бы сейчас.",
  advise: "Каждые 30 минут считает ставки и показывает здесь. В Avito ничего не меняет.",
  auto: "Сам меняет ставки в Avito раз в 30 минут. Поменяли ставку вручную — придёт алерт, и сутки биддер её не трогает.",
};
const BID_ACT = { up: ["▲ поднять", "v-good"], down: ["▼ снизить", "v-bad"], keep: ["= оставить", "muted"], skip: ["не трогаем", "muted"] };

function bidActorLabel(value) {
  const actor = String(value || "").trim();
  // Keep the stored audit actor unchanged; show service identities as a readable label.
  return /^(?:codex|chatgpt|openai|user-authorized|system|service|migration|script|automation)(?:[:/_ -]|$)/i.test(actor)
    ? "служебное обновление" : actor;
}

async function saveBidder(shop, cfg, reload, msg) {
  try { await api("/api/bidder/config", { method: "PUT", body: { shop, cfg } }); toast(msg || "Сохранено"); reload(); }
  catch (e) { toast(e.message); }
}

function bidderTab(d, reload) {
  const live = d.shops.some((s) => s.live);
  const banner = h("section", { class: "card note-card" }, h("h3", {}, "Биддер — управление ставками"),
    h("p", {}, "Ставка — цена просмотра объявления. Биддер работает в обоих магазинах по одним правилам (по вводным Макса, 11.12)."),
    h("ul", { class: "small" },
      h("li", {}, h("b", {}, "Какие объявления ведёт. "), "В каждом магазине — 5 лучших по продажам за 30 дней и те, что «стрельнули» (2+ продажи за неделю и заметно больше обычного). Главное объявление магазина (топ-1) ведёт Макс — биддер его не трогает. Остальные стоят на своей ставке. С 24.12 — пилот по ТЗ: ведёт только выбранные объявления (ГНС — 3, PREMIUM — 3), остальные вернулись к рабочей ставке; добавлять — раз в 72 часа, если прибыль подтвердилась."),
      h("li", {}, h("b", {}, "От какой ставки считает. "), "У каждого объявления есть рабочая ставка — та, что стояла при запуске. Поменяли ставку руками — она становится новой рабочей, и сутки биддер объявление не трогает."),
      h("li", {}, h("b", {}, "Как понимает спрос. "), "После каждого полного обхода выдачи (раз в 15 минут): сколько объявлений INFINITY и RemyPlays в топ-8 Москвы (3+ у одного — высокий, оба ушли — низкий), сколько просмотров набирает топ-30 против тех же часов прошлой недели, и смотрят ли наш магазин так же, как рынок. Уровень должен продержаться 3 обхода подряд (~45 минут) — один скачок ставку не двигает."),
      h("li", {}, h("b", {}, "Как часто и насколько меняет. "), "Шаг — 10% ставки (не меньше 1 ₽), целые рубли. После смены объявление 2 часа не трогает, и не больше 6 смен за сутки — без «пилы» ±1 ₽ каждые 15 минут."),
      h("li", {}, h("b", {}, "Когда поднимает. "), "Высокий спрос; утро (по умолчанию 5–9) — топ с ночи пустой, туда дешевле встать; наш магазин смотрят меньше рынка; объявление «стрельнуло». Не выше рабочей +30% и не выше предела, после которого продажа в минус."),
      h("li", {}, h("b", {}, "Тестовое объявление. "), "Одно на магазин, с трастом Avito: лучшее по продажам после главного. Когда топ полупустой (утро или крупные ушли) — тянем к топ-4 выше обычного потолка, до предела по прибыли, но не больше рабочей ×2. Смотрят, но не пишут — возвращаем к рабочей."),
      h("li", {}, h("b", {}, "Когда снижает. "), "Низкий спрос и ночь (по умолчанию 1–5). Не ниже рабочей −20%. Спрос обычный — возвращает к рабочей."),
      h("li", {}, h("b", {}, "Когда не поднимает. "), "Объявление уже в топ-4 Москвы; сегодня 15+ просмотров и ни одного сообщения; ставка на пределе по прибыли; при высоком спросе наш магазин и так смотрят больше рынка; за 7 дней меньше 5 сообщений или они только в один день (не «стабильное»); сообщение за 7 дней дороже потолка — при нём после рекламы остаётся меньше желаемой прибыли с продажи."),
      h("li", {}, h("b", {}, "Бюджет дня. "), "База на обычный день и потолок при высоком спросе (Макс: до 30 тыс.). Потрачено — не поднимает, поднятые ставки возвращает к рабочей; ниже рабочей не режет."),
      h("li", {}, h("b", {}, "Когда ничего не делает. "), "На рекламном счёте меньше порога; нет свежего полного обхода (например ночью); нет продаж — само по себе ставку не снижает.")),
    h("p", {}, live ? h("b", { class: "v-good" }, "Запись ставок в Avito включена на сервере.")
      : h("b", {}, "Запись ставок в Avito выключена на сервере: даже в режиме «Работает» биддер только считает. Для включения обратитесь к администратору.")));
  return [banner, ...d.shops.map((s) => bidderShop(s, reload)), bidderLog(d.log, d.shops.length === 1 ? d.shops[0].shop : "")];
}

function bidderShop(s, reload) {
  const c = s.cfg, x = s.ctx, n = s.counts;
  const market = c.strategy === "market_test", protection = x.protection || {};
  const pilot = new Set(c.pilot || []), push = new Set(c.push || []), exclude = new Set(c.exclude || []);
  const protectedIds = new Set(market ? (protection.ids || []).map(Number) : []);
  const low = c.style === "low", all = c.scope === "all";
  // ведёт ли биддер объявление: в режиме «все» — не снята галочка, в режиме «только тестовые» — отмечено тестовым
  const on = (id) => !protectedIds.has(id) && !exclude.has(id) && (all || pilot.has(id));
  const led = (i) => on(i.item_id) && (!market || protection.ready === true) && (i.action !== "skip" || i.rule);
  const core = (i) => market && !!(i.extra && i.extra.core);   // в отборе: топ-5 по продажам, «стрельнуло»
  // галочка = как есть на деле: биддер работает, запись в Avito включена, защита лидера подтверждена,
  // объявление в отборе, не исключено, с ручной ставкой (без продвижения вести нечего)
  const working = c.mode === "auto" && !!s.live && (!market || protection.ready === true);
  const noPromo = (i) => i.action === "skip" && !i.rule;
  const leads = (i) => market ? working && core(i) && (all || pilot.has(i.item_id)) && !exclude.has(i.item_id)
    && !protectedIds.has(i.item_id) && !noPromo(i) : on(i.item_id);
  const marketPercent = (key) => +((c[key] ?? 0.15) * 100).toFixed(4);
  const modeHint = market ? {
    off: "Ставки не меняет. Галочки сняты: сейчас биддер ничего не ведёт.",
    advise: "Считает после каждого полного обхода и показывает здесь, что поставил бы. В Avito ничего не меняет.",
    auto: "После каждого полного обхода выдачи (раз в 15 минут) двигает ставки топ-5 и «стрельнувших» по правилам выше. Ручную смену ставки не перезаписывает сутки.",
  } : BID_MODE_HINT;
  const rl = s.rules || {};
  const isOn = c.mode === "auto";
  const modes = h("div", { class: "seg" }, BID_MODES.map(([v, l]) => h("button", { class: (v === "auto") === isOn ? "on" : "", type: "button",
    onclick: () => {
      if ((v === "auto") === isOn) return;
      if (isOn && !confirm("Биддер остановится, ставки останутся такими, как сейчас. Остановить?")) return;
      // включение — всегда по правилам: все из топ-5 и «стрельнувших», без «только тестовых»
      saveBidder(s.shop, v === "auto" ? { mode: "auto", scope: "all" } : { mode: "off" }, reload, l);
    } }, l)));
  const actor = bidActorLabel(s.saved?.updated_by);
  const saved = s.saved ? `изменено ${full(s.saved.updated_at)}${actor ? ", " + actor : ""}` : "настройки по умолчанию";

  const hl = s.health || {}, ago = (t) => t ? Math.round((new Date(x.now) - new Date(t)) / 60000) : null;
  const hhmm = (t) => t ? new Date(t).toLocaleTimeString("ru-RU", { ...MSK, hour: "2-digit", minute: "2-digit" }) : "—";
  const runAgo = ago(hl.run_at), roundAgo = ago(hl.round_at);
  // расчёт — после каждого полного обхода (раз в 15 мин); ночью парсер не обходит — это не сбой
  const night = c.night && (() => { const hr = +new Date(x.now).toLocaleString("ru-RU", { ...MSK, hour: "numeric" }); return c.night[0] < c.night[1] ? hr >= c.night[0] && hr < c.night[1] : hr >= c.night[0] || hr < c.night[1]; })();
  const stale = isOn && market && !night && (runAgo == null || runAgo > 45);
  const healthLine = market && s.health ? h("span", { class: stale || hl.failed_3h ? "v-bad" : "" },
    `Последний расчёт: ${hhmm(hl.run_at)}${runAgo != null ? ` (${runAgo} мин назад)` : ""} · запись в Avito: ${hl.sent_at ? full(hl.sent_at) : "не было"} · обход выдачи закончен: ${hhmm(hl.round_at)}${roundAgo != null ? ` (${roundAgo} мин назад)` : ""}`
    + (stale ? " — биддер давно не считал, проверьте сервер" : "")
    + (hl.failed_3h ? ` · отказов Avito за 3 ч: ${hl.failed_3h}${hl.error ? " (" + String(hl.error).slice(0, 120) + ")" : ""}` : "")) : null;
  const facts = h("div", { class: "bid-facts" }, healthLine,
    h("span", {}, `Сейчас ${new Date(x.now).toLocaleTimeString("ru-RU", { ...MSK, hour: "2-digit", minute: "2-digit" })} МСК` + (market ? " · решения после каждого полного обхода выдачи"
      : `, спрос в этот и ближайшие часы — ${x.demand.toFixed(1)} от среднего${x.peak ? ", пик года" : ""}`)),
    market ? h("span", {}, `Коридор от рабочей ставки: +${marketPercent("market_day_up")}% / −${marketPercent("market_day_down")}%, шаг ${+((rl.market_step_pct ?? 0.1) * 100).toFixed(1)}% ставки (не меньше 1 ₽), целые рубли; после смены пауза ${rl.market_pause_hours ?? 2} ч, не больше ${rl.market_max_changes ?? 6} смен в сутки. Ночь: ${c.night ? c.night[0] + "–" + c.night[1] : "нет"}.`) : null,
    market && x.cpl_cap != null ? h("span", {}, `Потолок цены сообщения: ${rub(x.cpl_cap)} — с продажи ${rub(x.shop_margin)} минус желаемые ${rub(c.profit_per_sale)}, оплачивают ${pct(x.contact_conv, 1)} написавших. Дороже за 7 дней — не поднимаем.`) : null,
    market ? h("span", { class: protection.ready === true ? "v-good" : "v-bad" }, protection.ready === true
      ? `Ведёт Макс — главное по просмотрам (${protection.period === "today" ? "сегодня" : "7 полных дней"}): ${[...protectedIds].map((id) => "№ " + id).join(", ") || "не определено"}. Биддер его ставку не меняет.`
      : `Защита лидера не подтверждена — ставки магазина не меняются. ${protection.reason || "Нет свежих данных."}`) : null,
    market ? h("span", {}, (() => {
      const dm = x.market_demand || {}, sh = x.market_share || {};
      const lvl = { high: "высокий", normal: "обычный", low: "низкий" }[dm.level];
      const brk = dm.history ? dm.history.findIndex((l) => l !== dm.level) : -1;   // уровни прошлых обходов, свежие первыми
      const run = dm.history ? 1 + (brk < 0 ? dm.history.length : brk) : null;
      const need = rl.market_confirm ?? 3;
      const conf = run != null && ["high", "normal", "low"].includes(dm.level) ? (run >= need ? ` · держится ${need}+ обходов` : ` · держится ${run} из ${need} обходов — ждём`) : "";
      return dm.ready ? `Спрос рынка: ${lvl || "—"}${dm.why ? " (" + dm.why + ")" : ""}${conf}${sh.why ? " · наш магазин: " + sh.why : ""}`
        : `Спрос рынка не определён: ${dm.reason || "нет свежего полного обхода"} — ставки держим`;
    })()) : null,
    h("span", { class: market && c.market_budget_day && x.spent_today != null && x.spent_today >= ((x.market_demand || {}).level === "high" && c.market_budget_high || c.market_budget_day) ? "v-bad" : "" },
      (market ? "" : `Продаж за ${c.alive_hours} ч: ${x.alive} · `) + `Потрачено сегодня: ${x.spent_today == null ? "нет замеров" : rub(x.spent_today)}`
      + (market ? (c.market_budget_day ? ` · бюджет дня ${rub(c.market_budget_day)}, при высоком спросе до ${rub(c.market_budget_high || c.market_budget_day)}; потрачен — не поднимаем, поднятые возвращаем к рабочей` : " · бюджет дня не задан") : "")),
    h("span", {}, `С продажи до рекламы остаётся ${rub(x.shop_margin)} (чистыми: закупка на весь срок, игры и личные — по закупке), покупают ${pct(x.shop_conv, 2)} просмотревших`),
    x.kind_margin && (x.kind_margin.sub != null || x.kind_margin.game != null) ? h("span", {}, `Подписки: ${x.kind_margin.sub != null ? rub(x.kind_margin.sub) : "—"} с продажи · игры: ${x.kind_margin.game != null ? rub(x.kind_margin.game) : "—"}`) : null,
    h("span", {}, `Рекламный счёт: ${x.cash == null ? "нет замера" : rub(x.cash)}${x.cash != null && x.cash < c.cash_min ? (market ? " — остаток ниже порога, ставки сохраняем" : " — аванса нет, ставки не снижаем") : ""}`),
    !market && x.views_base ? h("span", {}, `Просмотров магазина в день: ${Math.round(x.views_now)} за 2 дня против ${Math.round(x.views_base)} неделей раньше (${x.views_now >= x.views_base ? "+" : "−"}${Math.abs(Math.round((x.views_now / x.views_base - 1) * 100))}%) — ${x.views_now < x.views_base * 0.7 ? "спрос упал" : "спрос на месте"}`) : null);
  // бюджет дня Макс меняет сам (24.12: «чтобы это ограничение можно было менять, если ситуация поменяется»)
  const budgetIn = (key) => h("input", { type: "number", min: "100", step: "500", value: c[key] ?? "", placeholder: "не задан", class: "cell-in", style: "width:8em" });
  const bDay = budgetIn("market_budget_day"), bHigh = budgetIn("market_budget_high");
  const budget = market ? h("div", { class: "bid-facts" }, h("span", {}, "Бюджет дня, ₽: обычный день ", bDay, " · при высоком спросе ", bHigh, " ",
    h("button", { type: "button", class: "btn small", onclick: () => {
      const val = (el) => el.value.trim() === "" ? null : +el.value;
      saveBidder(s.shop, { market_budget_day: val(bDay), market_budget_high: val(bHigh) }, reload, "Бюджет сохранён");
    } }, "Сохранить"))) : null;
  const sum = h("div", { class: "bid-sum" },
    h("span", { class: "v-good" }, `поднять ${n.up}`), h("span", { class: "v-bad" }, `снизить ${n.down}`),
    h("span", {}, `оставить ${n.keep}`), h("span", { class: "muted" }, `не трогаем ${n.skip} (без продвижения, автостратегия, без галочки или меняли вручную)`),
    h("span", {}, "изменение расхода в сутки при тех же просмотрах: ", h("b", { class: s.spend_delta_day <= 0 ? "v-good" : "v-bad" }, (s.spend_delta_day > 0 ? "+" : "") + rub(s.spend_delta_day))),
    h("span", {}, h("b", {}, market ? `ведёт биддер: ${s.items.filter(leads).length} (${(c.market_only || []).length ? `пилот по ТЗ — только ${c.market_only.length} выбранных` : `топ-${c.market_top_n || 5} по продажам и «стрельнуло»`})` : `ведёт биддер: ${s.items.filter(led).length}`), ` · исключено вручную: ${exclude.size}`,
      market ? ` · ведёт Макс: ${protectedIds.size}` : ` · тестовых: ${pilot.size}`),
    !market ? h("span", {}, `опорных: ${s.items.filter((i) => i.anchor).length}`) : null);

  const togglePilot = (id, on) => {
    if (protectedIds.has(id)) return;
    on ? pilot.add(id) : pilot.delete(id);
    saveBidder(s.shop, { pilot: [...pilot] }, reload, on ? "Добавлено в тест: ведём к безубытку" : "Убрано из теста");
  };
  const toggleExclude = (id, off) => {
    if (protectedIds.has(id)) return;
    off ? exclude.add(id) : exclude.delete(id);
    saveBidder(s.shop, { exclude: [...exclude] }, reload, off ? "Галочка снята: биддер это объявление не трогает" : "Биддер ведёт это объявление");
  };
  const togglePush = (id, on) => {
    on ? push.add(id) : push.delete(id);
    saveBidder(s.shop, { push: [...push] }, reload, on ? "Поднимаем в выдаче — до предела" : "Обычная ставка магазина");
  };
  const toggleMarketItem = (id, enabled) => {
    if (protectedIds.has(id)) return;
    if (all) enabled ? exclude.delete(id) : exclude.add(id);
    else {
      enabled ? pilot.add(id) : pilot.delete(id);
      if (enabled) exclude.delete(id);
    }
    saveBidder(s.shop, { exclude: [...exclude], ...(!all ? { pilot: [...pilot] } : {}) }, reload,
      enabled ? "Вернули в отбор по продажам" : "Исключено — его место в топ-5 займёт следующее по продажам");
  };
  // ведомые биддером (топ-5 по продажам, «стрельнуло», тестовое) — наверху таблицы
  const rank = (i) => core(i) ? (i.extra.test ? 0 : 1) : protectedIds.has(i.item_id) ? 2 : 3;
  const rows = s.items.filter((i) => i.action !== "skip" || i.rule || protectedIds.has(i.item_id))
    .map((i, n) => [i, n]).sort((a, b) => rank(a[0]) - rank(b[0]) || a[1] - b[1]).map(([i]) => i);
  const r = (label, val) => ({ label, val, cls: "r" });
  const columns = [{ label: "Ведёт биддер", val: (i) => +leads(i) },
    ...(!market ? [{ label: "Тест: в безубыток", val: (i) => +pilot.has(i.item_id) }] : []),
    ...(!market && low ? [{ label: "Поднимать в выдаче", val: (i) => +push.has(i.item_id) }] : []), { label: "Объявление", val: (i) => i.title || `№ ${i.item_id}` },
    r("Сейчас", (i) => i.bid), r("Биддер поставит", (i) => i.new_bid), r("Решение", (i) => ({ up: 3, keep: 2, down: 1, skip: 0 })[i.action]),
    r("Предел за просмотр", (i) => i.lim), r("Avito советует", (i) => i.rec), r(`За ${c.window_days || 14} дн.: просмотров / продаж`, (i) => i.views), { label: "Почему", val: (i) => i.reason }];
  const table = rows.length ? flatTable({ id: "bid:" + s.shop, cls: "bid-tbl", items: rows, columns,
    row: (i) => h("tr", {},
      h("td", {}, h("input", { type: "checkbox",
        // рыночная стратегия: галочка — ведёт ли биддер сейчас (топ-5 по продажам и «стрельнуло»); снять — исключить
        checked: leads(i),
        disabled: protectedIds.has(i.item_id) || (market && (!working || noPromo(i) || (!core(i) && !exclude.has(i.item_id)))),
        title: protectedIds.has(i.item_id) ? "Главное объявление — ставку ведёт Макс, биддер не трогает"
          : market && !working ? "Биддер не работает — ставки не меняет"
          : market && noPromo(i) ? "Без продвижения или на автостратегии — биддеру нечего вести"
          : market ? (core(i) ? "Ведёт биддер. Снять — исключить, его место займёт следующее по продажам"
            : exclude.has(i.item_id) ? "Исключено вручную. Поставить — вернуть в отбор по продажам"
            : `Не в топ-${c.market_top_n || 5} по продажам и не «стрельнуло» — биддер не ведёт, ставка стоит на рабочей`)
          : "галочка стоит — биддер сам меняет ставку; снята — не трогает",
        onchange: (e) => market ? toggleMarketItem(i.item_id, e.target.checked)
          : all || exclude.has(i.item_id) ? toggleExclude(i.item_id, !e.target.checked) : togglePilot(i.item_id, e.target.checked) })),
      !market ? h("td", {}, h("input", { type: "checkbox", checked: pilot.has(i.item_id), title: "цель — безубыток: вниз медленно и со стопом, если падают просмотры",
        onchange: (e) => togglePilot(i.item_id, e.target.checked) })) : null,
      !market && low ? h("td", {}, h("input", { type: "checkbox", checked: push.has(i.item_id),
        title: "ставка до предела, а не до доли предела магазина — чтобы подняться в выдаче",
        onchange: (e) => togglePush(i.item_id, e.target.checked) })) : null,
      h("td", { class: "wrap bid-title" }, h("a", { href: `https://www.avito.ru/${i.item_id}`, target: "_blank", rel: "noopener noreferrer" }, i.title || `№ ${i.item_id}`),
        protectedIds.has(i.item_id) ? h("div", { class: "small v-good" }, "Ведёт Макс — биддер не трогает") : null,
        market && core(i) && !leads(i) && !exclude.has(i.item_id) ? h("div", { class: "small muted" },
          `в отборе (${i.extra.core_why || "топ по продажам"}), но не ведём: ${!working ? "биддер не работает" : noPromo(i) ? "нет ручной ставки" : "не в списке"}`) : null,
        leads(i) && core(i) ? h("div", { class: "small b " + (i.extra.test ? "v-bad" : "v-good") },
          `● ведём: ${i.extra.core_why || "топ по продажам"}`
          + (i.extra.working ? ` · рабочая ${bidFmt(i.extra.working)}` : "")
          + (i.extra.low_cap && i.extra.up_cap ? `, коридор ${bidFmt(i.extra.low_cap)}–${bidFmt(i.extra.up_cap)}` : "")) : null,
        market && !core(i) && i.extra && i.extra.working ? h("div", { class: "small muted" }, `не ведём · стоит на рабочей ${bidFmt(i.extra.working)}`) : null,
        !market && i.anchor ? h("div", { class: "small v-good" }, `★ опорное: ${i.sales30} продаж за 30 дн.`)
          : !market && i.sales30 === 0 ? h("div", { class: "small muted" }, "испытательный срок: продаж ещё не было") : null,
        h("button", { class: "ghost small", type: "button", onclick: () => openBidHistory(i.item_id) }, "история ставки")),
      h("td", { class: "r" }, bidFmt(i.bid)), h("td", { class: "r b" }, bidFmt(i.new_bid)),
      h("td", { class: "r " + BID_ACT[i.action][1] }, BID_ACT[i.action][0]),
      h("td", { class: "r" }, bidFmt(i.lim)), h("td", { class: "r" }, bidFmt(i.rec)),
      h("td", { class: "r" }, `${num(i.views)} / ${num(i.sales)}`), h("td", { class: "wrap small muted" }, i.reason)) }) :
    h("div", { class: "empty" }, "Нет объявлений с ручной ставкой");

  return h("section", { class: "card" },
    h("div", { class: "bid-head" }, h("h3", {}, s.shop), modes, h("span", { class: "muted small" }, saved)),
    h("p", { class: "small muted" }, (market ? "Стратегия: по спросу рынка. " : "Стратегия: прежние правила. ") + (modeHint[c.mode] || "")),
    facts, budget, sum, table);
}

const BID_KINDS = [["", "Все"], ["bidder", "Биддер"], ["manual", "Вручную"], ["error", "Ошибки"], ["rollback", "Откаты"]];
const BID_WHO = { bidder: "Биддер", manual: "Вручную", error: "Ошибка", rollback: "Откат" };
const bidWhy = (r) => r.kind === "manual" ? "ставку поменяли не биддером" : r.reason || "";
const bidVal = (mode, bid) => mode === "auto" || mode === "none" ? null : bid;
const bidState = (mode, bid) => mode === "auto" ? "автостратегия" : mode === "none" ? "без продвижения" : bidFmt(bid);

// журнал: каждая смена ставки — биддером, вручную, откатом — и отказы Avito
function bidderLog(log, shop) {
  const st = { kind: "", item: "" };
  const box = h("div", {});
  const draw = (d) => box.replaceChildren(
    d.log.length ? flatTable({ id: "bid-log", items: d.log,
      columns: [["Когда", (r) => Date.parse(r.at)], ["Кто", (r) => BID_WHO[r.kind]], ["Магазин", (r) => r.shop], ["Объявление", (r) => r.title || `№ ${r.item_id}`],
        ["Было", (r) => bidVal(r.old_mode, r.old_bid)], ["Стало", (r) => bidVal(r.new_mode, r.new_bid)], ["Почему", bidWhy]].map(([label, val]) => ({ label, val })),
      row: (r) => h("tr", {}, h("td", {}, full(r.at)),
        h("td", { class: r.kind === "manual" || r.kind === "error" ? "b v-bad" : "" }, BID_WHO[r.kind]),
        h("td", {}, r.shop),
        h("td", { class: "wrap" }, h("a", { href: `https://www.avito.ru/${r.item_id}`, target: "_blank", rel: "noopener noreferrer" }, r.title || `№ ${r.item_id}`),
          h("div", { class: "small muted" }, `№ ${r.item_id}`)),
        h("td", {}, bidState(r.old_mode, r.old_bid)), h("td", { class: "b" }, bidState(r.new_mode, r.new_bid)),
        h("td", { class: "wrap small" }, bidWhy(r))) }) :
      h("div", { class: "empty" }, "Смен ставок нет"),
    d.decisions ? h("div", {}, h("h4", {}, "Расчёты биддера по этому объявлению"), d.decisions.length ? flatTable({ id: "bid-dec", items: d.decisions,
      columns: [["Когда", (r) => Date.parse(r.at)], ["Ставка", (r) => r.bid], ["Решение", (r) => (BID_ACT[r.action] || [r.action])[0]], ["Предел", (r) => r.lim],
        ["Спрос", (r) => r.demand], ["Просмотров / продаж", (r) => r.views], ["Почему", (r) => r.reason]].map(([label, val]) => ({ label, val })),
      row: (r) => h("tr", {}, h("td", {}, full(r.at)), h("td", {}, bidFmt(r.bid)),
        h("td", { class: (BID_ACT[r.action] || [])[1] || "" }, `${(BID_ACT[r.action] || [r.action])[0]}${r.action === "up" || r.action === "down" ? " до " + bidFmt(r.new_bid) : ""}`),
        h("td", {}, bidFmt(r.lim)), h("td", {}, r.demand == null ? "—" : r.demand.toFixed(1)),
        h("td", {}, `${num(r.views)} / ${num(r.sales)}`), h("td", { class: "wrap small muted" }, r.reason || "")) }) :
      h("div", { class: "empty" }, "Расчётов пока нет")) : "");
  const load = async () => {
    try { draw(await api(`/api/bidder/log?shop=${encodeURIComponent(shop)}&kind=${st.kind}${st.item ? "&item=" + st.item : ""}`)); }
    catch (e) { toast(e.message); }
  };
  const seg = h("div", { class: "seg" }, BID_KINDS.map(([v, l]) => h("button", { class: v === "" ? "on" : "", type: "button", onclick: (e) => {
    st.kind = v; [...seg.children].forEach((b) => b.classList.toggle("on", b === e.currentTarget)); load();
  } }, l)));
  const input = h("input", { type: "text", inputmode: "numeric", placeholder: "номер объявления", onchange: () => { st.item = input.value.replace(/\D/g, ""); load(); } });
  draw({ log });
  const sec = card("Журнал ставок", h("div", { class: "card-hint" }, "каждая смена ставки: кто, когда, с какой на какую и почему. По номеру объявления — ещё и все расчёты биддера за 30 дней"),
    h("div", { class: "bid-scope" }, seg, input), box);
  openBidHistory = (id) => { st.item = input.value = String(id); load(); sec.scrollIntoView({ behavior: "smooth" }); };
  return sec;
}
let openBidHistory = () => {};
