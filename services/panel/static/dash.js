// Дашборд: выручка, расходы, прибыль, воронка и объявления по обоим магазинам за период.
"use strict";

const SHOP_COLOR = { "GameNonStop": "s1", "PREMIUM MARKET": "s2" };
const PAY_COLOR = { "Перевод": "s1", "ИП": "s2", "Крипта (Platega)": "s3" };
const RANGES = [["7", "7 дней"], ["30", "30 дней"], ["90", "90 дней"], ["365", "Год"], ["month", "Этот месяц"], ["prev", "Прошлый месяц"]];

const DASH = loadPref("panel-dash", { range: "30", shop: "" });
// line (14.12): subs — подписки, games — игры, "" — всё; при открытии дашборда — всегда подписки (Леонид 15.12)
function loadPref(key, def) { try { return { ...def, ...JSON.parse(localStorage.getItem(key) || "{}") }; } catch { return def; } }
function savePref(key, v) { try { localStorage.setItem(key, JSON.stringify(v)); } catch {} }

function iso(d) { return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; }
function mskToday() { if (window.MIRROR_TODAY) return new Date(window.MIRROR_TODAY); const p = new Date().toLocaleDateString("en-CA", { timeZone: "Europe/Moscow" }).split("-"); return new Date(+p[0], p[1] - 1, +p[2]); }
function rangeDates(r) {
  const t = mskToday();
  if (r === "month") return [iso(new Date(t.getFullYear(), t.getMonth(), 1)), iso(t)];
  if (r === "prev") return [iso(new Date(t.getFullYear(), t.getMonth() - 1, 1)), iso(new Date(t.getFullYear(), t.getMonth(), 0))];
  if (r === "custom") return [DASH.start, DASH.end];
  if (r === "yday") { const y = new Date(t); y.setDate(y.getDate() - 1); return [iso(y), iso(y)]; }   // 06.12, Леонид: «период вчера»
  const a = new Date(t); a.setDate(a.getDate() - (+r - 1));
  return [iso(a), iso(t)];
}
const MON = ["янв", "фев", "мар", "апр", "май", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"];
function bucketLabel(t, unit, long) {
  const [y, m, d] = t.split("-").map(Number);
  if (unit === "month") return long ? `${MON[m - 1]} ${y}` : `${MON[m - 1]}${m === 1 ? " " + String(y).slice(2) : ""}`;
  return (unit === "week" && long ? "неделя с " : "") + `${d} ${MON[m - 1]}`;
}
// подписки и игры раздельно (14.12): игры — допродажа в чатах подписок, реклама и свои расходы — на подписках
function lineFilter(cur, onPick, lines) {
  return h("div", { class: "seg" }, [...Object.entries(lines), ["", "Подписки и игры"]].map(([v, l]) =>
    h("button", { class: v === cur ? "on" : "", onclick: () => onPick(v) }, l)));
}
function shopFilter(cur, onPick, shops) {
  return h("div", { class: "seg" }, [["", "Оба магазина"], ...shops.map((x) => [x, x])].map(([v, l]) =>
    h("button", { class: v === cur ? "on" : "", onclick: () => onPick(v) }, l)));
}

function dashView() {
  DASH.line = "subs";
  const page = h("div", { class: "page wide" });
  const body = h("div", { class: "dash-body" }, h("div", { class: "empty" }, "Считаю…"));
  const dates = h("span", { class: "dates" });
  const custom = h("span", { class: "custom", hidden: DASH.range !== "custom" },
    h("input", { type: "date", value: DASH.start || "", onchange: (e) => { DASH.start = e.target.value; load(); } }), "—",
    h("input", { type: "date", value: DASH.end || "", onchange: (e) => { DASH.end = e.target.value; load(); } }));
  const ranges = h("div", { class: "seg" }, [["1", "Сегодня"], ["yday", "Вчера"], ...RANGES, ["custom", "Свой"]].map(([v, l]) =>
    h("button", { class: v === DASH.range ? "on" : "", onclick: (e) => {
      DASH.range = v;
      if (v === "custom" && !DASH.start) [DASH.start, DASH.end] = rangeDates("30");
      ranges.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b === e.target));
      custom.hidden = v !== "custom";
      custom.querySelectorAll("input").forEach((x, i) => { x.value = i ? DASH.end : DASH.start; });
      load();
    } }, l)));
  const shopBox = h("span", {}), lineBox = h("span", {});
  page.append(h("div", { class: "page-head" }, h("h1", {}, "Дашборд"), dates),
    h("div", { class: "filters" }, ranges, custom, shopBox, lineBox), body);

  async function load() {
    const { line: _, ...keep } = DASH;   // разрез не запоминаем — открываем всегда подписки
    savePref("panel-dash", keep);
    const [a, b] = rangeDates(DASH.range);
    body.classList.add("loading");
    let data, sum, hours = null;
    try {
      [data, sum] = await Promise.all([api(`/api/dash?start=${a}&end=${b}&shop=${encodeURIComponent(DASH.shop)}&line=${encodeURIComponent(DASH.line || "")}`),
        api("/api/ai/summary").catch(() => ({ items: [] }))]);
      if (data.today && data.line !== "games") hours = await api(`/api/today?shop=${encodeURIComponent(DASH.shop)}`);
    } catch (e) { body.replaceChildren(h("div", { class: "empty" }, e.message)); return; }
    body.classList.remove("loading");
    shopBox.replaceChildren(shopFilter(DASH.shop, (v) => { DASH.shop = v; load(); }, data.shops));
    DASH.line = data.line || "";
    lineBox.replaceChildren(Object.keys(data.lines || {}).length ? lineFilter(DASH.line, (v) => { DASH.line = v; load(); }, data.lines) : "");   // у PS игр нет
    dates.textContent = data.today ? `${fmtDay(data.end)}, на ${hhmm(data.today.now)}`
      : data.start === data.end ? fmtDay(data.start) : `${fmtDay(data.start)} — ${fmtDay(data.end)}`;
    renderDash(body, data, sum.items[0], hours);
  }
  load();
  return page;
}
const hhmm = (t) => new Date(t).toLocaleTimeString("ru-RU", { ...MSK, hour: "2-digit", minute: "2-digit" });
function fmtDay(s) { const [y, m, d] = s.split("-"); return `${+d} ${MON[m - 1]} ${y}`; }

// плитка: что это, «сейчас» (цвет — хорошо/плохо/так же) и «было» одинаково крупно, изменение, пояснение
function tile(label, hint, cur, prev, fmt, better, extra) {
  const t = trend(cur, prev, better);
  // всегда 5 частей (заголовок, подсказка, цифры, изменение, пояснение) — плитки ряда выравниваются по ним (app.css)
  return h("div", { class: "tile" },
    h("div", { class: "tl" }, label), h("div", { class: "th2 muted" }, hint || ""),
    h("div", { class: "tpair" },
      h("div", {}, h("div", { class: "tcap" }, "сейчас"), h("div", { class: "tv " + t }, fmt(cur))),
      h("div", {}, h("div", { class: "tcap" }, "было"), h("div", { class: "tv prev" }, fmt(prev)))),
    h("div", { class: "tc" }, change(cur, prev, better) || ""),
    h("div", { class: "tx muted" }, extra || ""));
}
// ставка — цена просмотра объявления; копейки важны (4–19 ₽)
function bidFmt(x) { return rub(x, x != null && x < 100 && x % 1 ? 1 : 0); }
function bidNow(x) {
  const now = x.mode === "manual" ? bidFmt(x.bid) : x.mode === "auto" ? "автостратегия" : x.mode === "none" ? "без продвижения" : "—";
  return x.rec ? `${now}, Avito советует ${bidFmt(x.rec)}` : now;
}
// топ-3 объявления магазина по продажам: продажи и средняя ставка — сейчас и было, ставка, которая стоит сейчас
function topTile(shop, items, whole) {
  return h("div", { class: "tile top3" },
    h("div", { class: "tl" }, `Топ-3 объявления · ${shop}`),
    h("div", { class: "th2 muted" }, "больше всего продаж за период; ставка — сколько платим Avito за один просмотр объявления"),
    items.length ? h("ol", { class: "top3-list" }, items.map((x) => h("li", {},
      h("a", { href: `https://www.avito.ru/${x.item_id}`, target: "_blank", rel: "noopener noreferrer" }, x.title || `№ ${x.item_id}`),
      h("div", { class: "top3-row" }, h("b", { class: "v-" + trend(x.sales, x.prev_sales, whole ? 0 : 1) }, `${num(x.sales)} продаж`),
        ` (было ${num(x.prev_sales)}) · выручка ${rub(x.revenue)}`),
      h("div", { class: "top3-row" }, "средняя ставка ", h("b", { class: "v-" + trend(x.avg_bid, x.prev_avg_bid, -1) }, bidFmt(x.avg_bid)),
        ` (было ${bidFmt(x.prev_avg_bid)}) · сейчас ${bidNow(x)}`)))) :
      h("div", { class: "empty" }, "Нет продаж с номером объявления"));
}
function card(title, ...kids) { return h("section", { class: "card" }, h("h3", {}, title), ...kids); }

function renderDash(body, d, summary, hours) {
  const now = d.today, whole = now && now.full_day, k = (better) => whole ? 0 : better;   // сегодня против целого вчера: суммы не сравниваем
  const t = d.totals, p = d.prev, shops = d.shops.filter((x) => !DASH.shop || x === DASH.shop);
  const labels = d.series.map((x) => bucketLabel(x.t, d.unit));
  const tipTitle = (i) => bucketLabel(d.series[i].t, d.unit, true);
  const unitWord = { day: "по дням", week: "по неделям", month: "по месяцам" }[d.unit];
  const hint = "наведите на столбик — точные цифры";

  const span = Math.round((Date.parse(d.end) - Date.parse(d.start)) / 864e5) + 1;
  const legend = h("span", { class: "legend-c" }, h("i", { class: "dot good" }), "лучше, ", h("i", { class: "dot bad" }), "хуже, ", h("i", { class: "dot flat" }), "так же (±2%)");
  const compare = now ? h("div", { class: "compare" },
    h("b", {}, `Сейчас — сегодня к ${hhmm(now.now)}`), now.as_of ? ` (реклама и просмотры — на ${hhmm(now.as_of)}). ` : " (рекламу за сегодня Avito ещё не отдал). ",
    h("b", {}, whole ? "Было — вчера за весь день" : `Было — вчера к ${hhmm(now.now)}`), whole ? ": замеров рекламы за вчера к этому часу нет, поэтому суммы и количество в процентах не сравниваем. " : ". ", legend,
    h("div", {}, "День ещё идёт: часть продаж, оформленных вручную в чате, появится завтра около 10:00.")) : h("div", { class: "compare" },
    ...(span === 1 ? [h("b", {}, `Сейчас — ${fmtDay(d.start)}`), ". ", h("b", {}, `Было — ${fmtDay(d.prev_start)}`), " — день перед этим. "] : [
      h("b", {}, `Сейчас — ${fmtDay(d.start)} — ${fmtDay(d.end)} (${span} дн.)`), ". ",
      h("b", {}, `Было — ${fmtDay(d.prev_start)} — ${fmtDay(d.prev_end)}`), ` — столько же дней сразу перед этим. `]),
    legend);
  // три цифры учёта (06.12): деньги — как на картах, чистая прибыль — с закупкой сразу на весь проданный срок, долг клиентам
  const dt = d.debt || {};
  const games = d.line === "games", subs = d.line === "subs", sp = d.split;
  // «Подписки и игры»: в «Чистой прибыли» — сколько дала каждая линия
  const ps = PLAT === "ps";   // PlayStation: те же плитки, подписи — про учёт PS
  const splitNet = sp ? `подписки ${short(sp.subs.now.net)} (было ${short(sp.subs.prev.net)}) · игры ${short(sp.games.now.net)} (было ${short(sp.games.prev.net)})` : "";
  if (games) {
    // игры: выручка, закупка, наценка; рекламы, налога и долга у игр нет (всё на подписках)
    const gTiles = h("div", { class: "tiles dash-tiles" },
      tile("Наценка на играх", "выручка игр минус закупка игр; реклама, налог и прочие расходы — на подписках", t.net, p.net, rub, k(1),
        t.net_margin != null ? `с каждых 100 ₽ остаётся ${Math.round(t.net_margin * 100)} ₽` + (t.games_draft ? ` · не проверено владельцем: ${num(t.games_draft)}` : "") : ""),
      tile("Выручка игр", "сколько клиенты заплатили за игры", t.revenue, p.revenue, rub, k(1)),
      tile("Закупка игр", "сколько заплатили за игры сами (без правки владельца — оценка)", t.expenses, p.expenses, rub, k(-1)),
      tile("Продано игр", "сколько игр купили", t.sales, p.sales, (x) => num(x) + " шт", k(1),
        t.sales ? `средний чек ${rub(t.avg_check)} (было ${rub(p.avg_check)})` : ""));
    return renderGames(body, d, compare, gTiles, k);
  }
  const three = [
    tile("Деньги", ps ? "пришло минус всё, что реально заплатили: реклама PS, закупка в USDT в день оплаты, налог, эквайринг, прочее" : subs ? "пришло за подписки минус всё, что заплатили, кроме закупки игр" : "пришло минус всё, что реально заплатили — должно сходиться с картами, ИП и USDT", t.profit, p.profit, rub, k(1),
      t.games_draft ? `игр не проверено владельцем: ${num(t.games_draft)}` : ""),
    tile("Чистая прибыль", ps ? "закупка учётки — при первой продаже с неё; только её можно забирать себе и вкладывать в рекламу" : "учётки — сразу на весь проданный срок; только её можно забирать себе и вкладывать в рекламу", t.net, p.net, rub, k(1),
      [t.net_margin != null ? `с каждых 100 ₽ остаётся ${Math.round(t.net_margin * 100)} ₽ (было ${p.net_margin != null ? Math.round(p.net_margin * 100) : "—"} ₽)` : "", splitNet].filter(Boolean).join(" · ")),
    h("a", { class: "tile tile-link", href: navHref("repl") }, h("div", { class: "tl" }, "Долг клиентам — сейчас"),
      h("div", { class: "th2 muted" }, ps ? "клиенту обещано дольше, чем оплачена подписка на его учётке — все клиенты, оба магазина" : "оплаченные месяцы, которые ещё не выдали — все клиенты, оба магазина"),
      h("div", { class: "tpair" }, h("div", {}, h("div", { class: "tcap" }, "сейчас"), h("div", { class: "tv" }, rub(dt.amount)))),
      h("div", { class: "tc" }, dt.overdue ? h("span", { class: "delta bad" }, `нужна замена сейчас: ${num(dt.overdue)}`) : ""),
      h("div", { class: "tx muted" }, `${num(dt.months)} мес у ${num(dt.clients)} клиентов · за 7 дней кончится ${num(dt.week)} · ` +
        `${ps ? "продлить" : "на замены"} за 30 дней нужно ${short(dt.buy30 || 0)} ₽ → «Замены»`)),
    // долг за выбранный период (06.12): набрали с продаж минус закрыли заменами; меньше — лучше
    tile("Долг за период", "сколько долга набрали с продаж за эти дни минус сколько закрыли заменами",
      (d.debt_period || {}).net, (d.debt_prev || {}).net, rub, k(-1),
      d.debt_period ? `набрали ${short(d.debt_period.added)} ₽ (${num(d.debt_period.added_m)} мес) · закрыли заменами ${short(d.debt_period.closed)} ₽` : "")];
  // одна сетка на все 12 плиток (06.12, Леонид: «сделай поровну и растяни, чтобы дыр не было»): в ряд 4 / 3 / 2 / 1 — делители 12
  const tiles = h("div", { class: "tiles dash-tiles" }, ...three,
    tile("Выручка", ps ? "деньги от клиентов за PS Plus: оплаты минус возвраты" : subs ? "деньги от клиентов за подписки, без игр" : "все деньги от клиентов, с играми", t.revenue, p.revenue, rub, k(1), [t.estimated ? `${pct(t.estimated / t.revenue, 0)} суммы — по прайсу (в чате суммы не нашли)` : "",
      t.games_n ? `игры: ${num(t.games_n)} шт на ${short(t.games_rev)}` : ""].filter(Boolean).join(" · ")),
    tile("Расходы", ps ? "реклама PS, закупка в USDT, налог, эквайринг, прочее" : subs ? "реклама, учётки, личные, налог, эквайринг, прочее — без закупки игр" : "реклама, учётки, игры, личные, налог, эквайринг, прочее", t.expenses, p.expenses, rub, k(-1),
      [`реклама ${short(t.avito)}`, t.stock && `${ps ? "закупка" : "учётки"} ${short(t.stock)}`, t.games && `игры ${short(t.games)}`, t.personal && `личные ${short(t.personal)}`,
       t.tax && `налог ${short(t.tax)}`, t.acq && `эквайринг ${short(t.acq)}`, t.own && `прочее ${short(t.own)}`].filter(Boolean).join(" · ")),
    tile("Продаж", "сколько раз купили", t.sales, p.sales, (x) => num(x) + " шт", k(1)),
    tile("Новые покупатели", "купили у нас впервые", t.new_sales, p.new_sales, (x) => num(x) + " чел", k(1),
      `повторных покупок ${num(t.sales - t.new_sales)} · реклама на одного нового ${rub(t.new_cost)} (было ${rub(p.new_cost)})`),
    tile("Прибыль с одного объявления", "прибыль, делённая на объявления, которые показывались", t.profit_per_ad, p.profit_per_ad, rub, k(1),
      `объявлений в работе ${num(t.ads)} (было ${num(p.ads)})`),
    tile("Реклама на 1 продажу", "во сколько реклама на Avito обошлась за одну продажу", t.cost_per_sale, p.cost_per_sale, rub, -1),
    tile("Из написавших купили", "доля покупок от контактов на Avito", t.conversion, p.conversion, pct, 1, `написали ${num(t.contacts)} (было ${num(p.contacts)})`),
    tile("Средняя ставка за просмотр", "сколько в среднем платим Avito за один просмотр объявления", t.avg_bid, p.avg_bid, bidFmt, -1,
      t.be_bid == null ? "" : `окупается до ${bidFmt(t.be_bid)}; с прибылью 300 ₽ с продажи — до ${bidFmt(Math.max(0, t.target_bid))}`));

  const tops = h("div", { class: "tiles tiles-top" }, Object.entries(d.top_ads || {}).map(([s, items]) => topTile(s, items, whole)));

  const ai = summary ? h("section", { class: "card ai-card" },
    h("h3", {}, "Коротко за ", fmtDay(summary.day), " — пишет ИИ", h("a", { href: navHref("ai"), class: "more" }, "спросить ИИ →")),
    h("div", { class: "md" }, ...md(summary.text))) : null;

  // сегодня — по часам, рядом вчера
  const byHour = (title, hint_, key, color, fmt) => {
    const hs = hours.today.map((x) => String(x.hour).padStart(2, "0"));
    return card(title, h("div", { class: "card-hint" }, hint_), barChart({ buckets: hs, tipTitle: (i) => `${hs[i]}:00–${hs[i]}:59`, height: 200, stacked: false, fmt,
      series: [{ label: "Сегодня", color, values: hours.today.map((x) => x[key]) }, { label: "Вчера", color: "muted", values: hours.yesterday.map((x) => x[key]) }] }));
  };
  const revenue = card(`Выручка ${unitWord} — сколько заплатили клиенты`, h("div", { class: "card-hint" }, hint), barChart({ buckets: labels, tipTitle,
    series: shops.map((x) => ({ label: x, color: SHOP_COLOR[x] || "s3", values: d.series.map((b) => b.revenue[x] || 0) })) }));
  const costs = card(`Расходы ${unitWord} — на что ушли деньги`, h("div", { class: "card-hint" }, hint), barChart({ buckets: labels, tipTitle, height: 200,
    series: [{ label: "Реклама Avito", color: "s2", values: d.series.map((b) => b.avito) },
             { label: "Закупка учёток", color: "s4", values: d.series.map((b) => b.stock) },
             { label: "Закупка игр", color: "s5", values: d.series.map((b) => b.games || 0) },
             { label: "Закупка личных", color: "s6", values: d.series.map((b) => b.personal || 0) },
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
    d.spend_tree.length ? treeTable({ id: "dash-kinds", rows: d.spend_tree,
    columns: [{ label: "Статья расходов" }, { label: "Сейчас", cell: (n) => rub(n.amount), cls: "r b", val: (n) => n.amount },
      { label: "Было", cell: (n) => rub(n.prev || 0), cls: "r", val: (n) => n.prev || 0 }, { label: "Изменение", cell: (n) => change(n.amount, n.prev || 0, k(-1)) || "", val: (n) => growth(n.amount, n.prev || 0) },
      { label: "Доля от всех расходов", cell: (n) => pct(total ? n.amount / total : null, 0), val: (n) => n.amount }],
    total: { label: "Всего", amount: total, prev: totalPrev } }) : h("div", { class: "empty" }, "Расходов за период нет"));

  const top = card("Объявления: кто зарабатывает, а кто теряет деньги",
    h("div", { class: "card-hint" }, "прибыль объявления = выручка − закупка проданных мест − налог − эквайринг − реклама этого объявления. ",
      "Ставка зелёная — платим за просмотр меньше, чем объявление окупает; красная — переплачиваем. «Было» — тот же отрезок до выбранного"),
    d.top_items.length ? flatTable({ id: "dash-top", cls: "top-ads", items: d.top_items,
      columns: [["Объявление", (x) => x.title || `№ ${x.item_id}`], ["Продаж", (x) => x.sales || 0], ["Выручка", (x) => x.revenue || 0], ["Реклама", (x) => x.spend || 0],
        ["Реклама на 1 продажу", (x) => x.sale_cost], ["Ставка / окупается до", (x) => x.avg_bid], ["Купили из написавших", (x) => x.conversion],
        ["Прибыль", (x) => x.profit], ["Было", (x) => x.prev_profit], ["Изменение", (x) => growth(x.profit, x.prev_profit)]]
        .map(([label, val], k) => ({ label, val, cls: k ? "r" : "" })),
      // без сортировки — двумя группами, с сортировкой — одним списком
      plain: (tr) => ["best", "worst"].flatMap((g) => {
        const rows = d.top_items.filter((x) => x.group === g);
        return rows.length ? [h("tr", { class: "grp" }, h("td", { colspan: 10 }, g === "best" ? "Больше всего заработали" : "Больше всего потеряли")), ...rows.map(tr)] : [];
      }),
      row: (x) => {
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
              h("td", { class: "r" }, x.prev_profit == null ? "" : change(x.profit, x.prev_profit, k(1)) || ""));
      } }) :
    h("div", { class: "empty" }, "Нет продаж и расходов по объявлениям за период"));

  const sumRows = (rows) => rows.reduce((a, m) => { ["sales", "revenue", "avito", "stock", "games", "personal", "tax", "acq", "own", "profit"].forEach((k) => { a[k] = (a[k] || 0) + (m[k] || 0); }); return a; }, {});
  const byMonth = {};
  d.months.forEach((m) => { (byMonth[m.month] = byMonth[m.month] || []).push(m); });
  const monthRows = Object.keys(byMonth).sort().reverse().map((k) => ({ label: bucketLabel(k, "month", true), ord: k, ...sumRows(byMonth[k]),
    children: byMonth[k].sort((x, y) => y.revenue - x.revenue).map((m) => ({ label: m.shop, ...m })) }));
  const money = (k, cls) => ({ label: { revenue: "Выручка", avito: "Реклама Avito", stock: "Закупка учёток", games: "Закупка игр", personal: "Закупка личных", tax: "Налог 6%", acq: "Эквайринг 0,7%", own: "Прочие расходы", profit: "Деньги" }[k], cell: (n) => n[k] ? rub(n[k]) : "—", cls, val: (n) => n[k] || 0 });
  const months = card(now ? "Деньги за сегодня: заработали, потратили, осталось" : "Деньги по месяцам: заработали, потратили, осталось", h("div", { class: "card-hint" }, now ? "" : "нажмите на месяц ▸ — увидите каждый магазин отдельно. ", "Учётки и общие расходы поделены между магазинами по числу их продаж"),
    monthRows.length ? treeTable({ id: now ? "dash-today" : "dash-months", rows: now ? monthRows[0].children : monthRows,
    columns: [{ label: now ? "Магазин" : "Месяц" }, { label: "Продаж, шт", cell: (n) => n.sales ? num(n.sales) : "—", val: (n) => n.sales || 0 }, money("revenue"), money("avito"),
      money("stock"), money("games"), money("personal"), money("tax"), money("acq"), money("own"), money("profit", "r b")],
    total: { label: now ? "Итого за сегодня" : "Итого за период", ...sumRows(d.months) } }) : h("div", { class: "empty" }, "Нет данных за период"));

  const note = h("div", { class: "foot-note muted" },
    "Выручка — продажи обоих магазинов (поддержка без оплаты не считается); сумма — из реквизитов в чате, не нашлась — по текущему прайсу («оценка»). ",
    "Расходы Avito и воронка — статистика Avito", d.sync ? `, обновлено ${full(d.sync.at)}` : " — ещё загружаются (первый раз — за год, пару минут)", ". ",
    "Налог — 6% с выручки продаж с оплатой на ИП и через Platega. Эквайринг — 0,7% с выручки продаж с оплатой на ИП (комиссия банка). Закупка учёток — каждая учётка таблицы в день активации по закупочному прайсу её срока плюс 1,5% комиссии за конвертацию в USDT (прайс — в «Расходах»)",
    t.unpriced ? `; без цены — ${t.unpriced} шт. (срока нет в прайсе)` : "", ". ",
    "Продажи, которые оформлены вручную в чате, попадают сюда на следующий день около 10:00. Закупка учёток и общие расходы делятся между магазинами по числу их продаж в месяце. ",
    "Игры с 1 декабря — по утреннему списку в VK (бот находит в переписке, владелец проверяет): закупка — сколько заплатил сам (без правки владельца — оценка: цена минус 800 ₽, GTA 6 — 1000 ₽, наценка не больше 30% цены). Личные аккаунты — по прайсу поставщика (в «Расходах»), ПК — без закупки. ",
    "Чистая прибыль: консольное место — сразу на весь проданный срок по цене месяца учётки, которой его закрывают (2, 4, 6 или 10 мес — самая длинная, не длиннее купленного).");
  body.replaceChildren(compare, h("div", { class: "tiles-box" }, tiles), tops, ai || "",
    ...(now ? [h("div", { class: "grid2" }, byHour("Выручка по часам — сегодня и вчера", hint, "revenue", "s1", rub),
        byHour("Расход на рекламу по часам — сегодня и вчера", "по замерам рекламного счёта Avito раз в 5 минут", "spend", "s2", rub)),
        h("div", { class: "grid2" }, byHour("Продажи по часам — сегодня и вчера", hint, "sales", "s3", (x) => num(x) + " шт"), funnel)]
      : [h("div", { class: "grid2" }, revenue, profit), h("div", { class: "grid2" }, costs, funnel)]),
    h("div", { class: "stack" }, months, kinds), h("div", { class: "grid2" }, pay, terms), h("div", { class: "stack" }, top), note);
  sizeBars(body);
}

// дашборд игр (14.12): плитки, выручка и наценка по дням, деньги по месяцам — без рекламы, воронки и объявлений
function renderGames(body, d, compare, tiles, k) {
  const shops = d.shops.filter((x) => !DASH.shop || x === DASH.shop);
  const labels = d.series.map((x) => bucketLabel(x.t, d.unit));
  const tipTitle = (i) => bucketLabel(d.series[i].t, d.unit, true);
  const unitWord = { day: "по дням", week: "по неделям", month: "по месяцам" }[d.unit];
  const hint = "наведите на столбик — точные цифры";
  const revenue = card(`Выручка игр ${unitWord}`, h("div", { class: "card-hint" }, hint), barChart({ buckets: labels, tipTitle,
    series: shops.map((x) => ({ label: x, color: SHOP_COLOR[x] || "s3", values: d.series.map((b) => b.revenue[x] || 0) })) }));
  const margin = card(`Наценка на играх ${unitWord}`, h("div", { class: "card-hint" }, "выручка игр минус закупка игр"), barChart({ buckets: labels, tipTitle, height: 200, stacked: false,
    series: [{ label: "Наценка", color: "s3", values: d.series.map((b) => b.profit) }, { label: "Закупка игр", color: "s5", values: d.series.map((b) => b.games || 0) }] }));
  const rows = {};
  d.months.forEach((m) => { (rows[m.month] = rows[m.month] || []).push(m); });
  const sum = (xs) => xs.reduce((a, m) => { ["sales", "revenue", "games", "profit"].forEach((x) => { a[x] = (a[x] || 0) + (m[x] || 0); }); return a; }, {});
  const monthRows = Object.keys(rows).sort().reverse().map((x) => ({ label: bucketLabel(x, "month", true), ord: x, ...sum(rows[x]),
    children: rows[x].sort((p, q) => q.revenue - p.revenue).map((m) => ({ label: m.shop, ...m })) }));
  const col = (x, label, cls) => ({ label, cell: (n) => n[x] ? rub(n[x]) : "—", cls, val: (n) => n[x] || 0 });
  const months = card("Игры по месяцам", h("div", { class: "card-hint" }, "нажмите на месяц ▸ — увидите каждый магазин отдельно"),
    monthRows.length ? treeTable({ id: "dash-games-months", rows: monthRows,
      columns: [{ label: "Месяц" }, { label: "Продано, шт", cell: (n) => n.sales ? num(n.sales) : "—", val: (n) => n.sales || 0 },
        col("revenue", "Выручка"), col("games", "Закупка"), col("profit", "Наценка", "r b")],
      total: { label: "Итого за период", ...sum(d.months) } }) : h("div", { class: "empty" }, "Игр за период нет"));
  const note = h("div", { class: "foot-note muted" },
    "Игры с 1 декабря — по утреннему списку в VK (бот находит в переписке, владелец проверяет): закупка — сколько заплатил сам ",
    "(без правки владельца — оценка: цена минус 800 ₽, GTA 6 — 1000 ₽). Своих объявлений у игр нет — их покупают в чатах подписок, ",
    "поэтому реклама Avito, налог, эквайринг и прочие расходы считаются на подписках.");
  body.replaceChildren(compare, h("div", { class: "tiles-box" }, tiles), h("div", { class: "grid2" }, revenue, margin),
    h("div", { class: "stack" }, months), note);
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
