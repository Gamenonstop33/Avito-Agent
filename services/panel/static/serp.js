// Выдача Avito: последние целевые запросы, публичные счётчики и города.
// Данные — свой парсер на отдельном VPS (services/panel/market.py).
"use strict";

const SERP = loadPref("panel-serp", { city: "moskva", q: "" });
const SHOP_SHORT = { "GameNonStop": "GNS", "PREMIUM MARKET": "PREMIUM" };
const SERP_TARGET_QUERIES = ["Xbox Game Pass Ultimate", "Xbox Game Pass", "Game Pass Ultimate", "Game Pass",
  "Подписка Xbox Game Pass Ultimate", "Подписка Xbox Game Pass", "Подписка Game Pass Ultimate", "Подписка Game Pass", "Подписка Xbox", "Xbox Ultimate"];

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
const todayValue = (x) => x.today_current === true ? (x.today_observed ?? x.today ?? null) : null;
function todayTitle(x) {
  const at = x.vat ? full(x.vat) : "нет замера";
  return x.today_current === true ? `Счётчик «сегодня» на Avito. Замер: ${at}.`
    : `Нет счётчика за текущую дату МСК. Последний замер: ${at}.`;
}
function todayCell(x) { return h("td", { class: "r", title: todayTitle(x) }, num(todayValue(x)),
  x.vat ? h("div", { class: "muted small" }, when(x.vat)) : ""); }
function uniqueViewItems(items) {
  const byId = new Map();
  for (const item of items) {
    const previous = byId.get(item.item_id);
    if (!previous || (Date.parse(item.vat) || 0) > (Date.parse(previous.vat) || 0)) byId.set(item.item_id, item);
  }
  return [...byId.values()];
}
function totalSerpSummary(d, snaps) {
  const ids = new Set(snaps.map((x) => x.id));
  const items = uniqueViewItems(d.items.filter((x) => ids.has(x.serp_id)));
  const today = items.filter((x) => todayValue(x) != null), total = items.filter((x) => x.total != null);
  const expected = Object.keys(d.cities).length * (d.target_queries || SERP_TARGET_QUERIES).length;
  const groups = new Set(snaps.map((x) => `${x.city}\u0000${x.query}`)).size;
  const fresh = snaps.filter((x) => Date.now() - Date.parse(x.at) <= 45 * 60 * 1000).length;
  const sum = (rows, value) => rows.length ? rows.reduce((a, x) => a + value(x), 0) : null;
  const tile = (key, title, value, note) => h("div", { class: "tile", "data-metric": key },
    h("div", { class: "tl" }, title), h("div", { class: "tv" }, value), h("div", { class: "tx muted" }, note));
  return h("div", { class: "tiles serp-total-summary" },
    tile("scope", "Города × запросы", `${groups}/${expected}`, `${fresh} срезов за последние 45 минут`),
    tile("unique", "Уникальных в топ-30", num(snaps.length ? items.length : null), "Все города и запросы, без повторных объявлений"),
    tile("today", "Сегодня (Avito)", num(sum(today, todayValue)), `${today.length}/${items.length} карточек с сегодняшним счётчиком`),
    tile("total", "Всего просмотров", num(sum(total, (x) => x.total)), `${total.length}/${items.length} карточек с замером`));
}
function totalPositionTable(d, queries, shops) {
  const keys = Object.keys(d.cities);
  const snap = (q, city) => d.snaps.find((x) => x.query === q && x.city === city);
  const position = (q, city, shop) => { const sn = snap(q, city); return sn && d.now.find((x) => x.serp_id === sn.id && x.shop === shop); };
  return flatTable({ id: "serp-our-total", cls: "serp-our-total", items: queries,
    columns: [{ label: "Запрос", val: (q) => q }, ...keys.map((city) => ({ label: d.cities[city], cls: "ctr", val: (q) => position(q, city, shops[0])?.pos }))],
    row: (q) => h("tr", {}, h("td", {}, q), ...keys.map((city) => {
      const sn = snap(q, city);
      return h("td", { class: "ctr" }, ...shops.flatMap((shop, i) => [i ? " · " : "",
        h("span", { class: "muted small" }, (SHOP_SHORT[shop] || shop) + " "),
        posCell(position(q, city, shop)?.pos, sn ? "Лучшее наблюдаемое место магазина в этом городе" : "По городу и запросу нет снимка")]),
        h("div", { class: "muted small" }, sn ? when(sn.at) : "нет снимка"));
    })) });
}
function totalQueryItems(d, snaps) {
  const cities = new Map(snaps.map((x) => [x.id, x.city]));
  const rows = d.items.filter((x) => cities.has(x.serp_id));
  return uniqueViewItems(rows).map((x) => {
    const occurrences = rows.filter((y) => y.item_id === x.item_id);
    const positions = Object.keys(d.cities).flatMap((city) => {
      const observed = occurrences.filter((y) => cities.get(y.serp_id) === city);
      return observed.length ? [{ city, pos: Math.min(...observed.map((y) => y.pos)) }] : [];
    });
    return { ...x, positions, promoted: occurrences.some((y) => y.promoted), xl: occurrences.some((y) => y.xl) };
  });
}
function dailyCatalog(d) {
  const rows = d.catalog_latest || [];
  const labels = { complete: "полный", partial: "неполный", missing: "нет данных" };
  const count = (x) => x.status === "missing" ? null : x.included_unique;
  const value = (x, key) => x.status === "missing" ? null : x[key];
  const counter = (x, key, known) => (x.coverage?.[known] > 0 || (x.status === "complete" && x.included_unique === 0))
    ? value(x, key) : null;
  const coverage = (x, key) => x.coverage?.included_unique == null ? "нет данных"
    : `${num(x.coverage[key])}/${num(x.coverage.included_unique)} с замером`
      + (x.coverage.closed_items > 0 ? `; закрыто ${num(x.coverage.closed_items)}` : "");
  const flag = (v) => v === true ? "да" : v === false ? "нет" : "неизвестно";
  const table = rows.length ? flatTable({ id: "serp-catalog", cls: "serp-catalog", items: rows,
    columns: [["Продавец", (x) => d.rivals[x.seller_url] || x.name], ["Сбор", (x) => x.status],
      ["Карточек Xbox/PlayStation", count], ["Сегодня (Avito)", (x) => x.today_current ? counter(x, "sum_today", "today_current_known") : null],
      ["Всего просмотров", (x) => counter(x, "sum_total", "total_known")], ["Проверено карточек", (x) => value(x, "views_succeeded")],
      ["Последний сбор, МСК", (x) => x.finished_at || x.started_at]].map(([label, val], i) => ({ label, val, cls: [2, 3, 4, 5].includes(i) ? "r" : "" })),
    row: (x) => h("tr", {},
      h("td", {}, h("a", { href: "https://www.avito.ru" + x.seller_url, target: "_blank", rel: "noopener noreferrer" }, d.rivals[x.seller_url] || x.name)),
      h("td", { title: `Каталог собран: ${flag(x.catalog_complete)}. Все карточки определены как Xbox/PlayStation или исключены: ${flag(x.classification_complete)}. Счётчики получены или закрытие подтверждено: ${flag(x.counters_complete)}.` },
        h("span", { class: "badge" + (x.status === "partial" ? " warn" : "") }, labels[x.status] || "нет данных")),
      h("td", { class: "r", title: `Найдено уникальных: ${num(x.discovered_unique)}. Исключено: ${num(x.excluded_unique)}. Не удалось определить: ${num(x.ambiguous_unique)}.` }, num(count(x)),
        x.ambiguous_unique > 0 ? h("div", { class: "muted small" }, `${num(x.ambiguous_unique)} не определено`) : ""),
      h("td", { class: "r", title: x.today_current ? `Сумма известных счётчиков «сегодня» на Avito. Замеры: ${full(x.observed_first_at)} — ${full(x.observed_last_at)}.` : "Нет счётчиков за текущую дату МСК" },
        num(x.today_current ? counter(x, "sum_today", "today_current_known") : null), h("div", { class: "muted small" }, coverage(x, "today_current_known"))),
      h("td", { class: "r", title: x.observed_last_at ? `Замеры: ${full(x.observed_first_at)} — ${full(x.observed_last_at)}.` : "Нет замеров" },
        num(counter(x, "sum_total", "total_known")), h("div", { class: "muted small" }, coverage(x, "total_known"))),
      h("td", { class: "r" }, x.status === "missing" || x.views_succeeded == null || x.views_attempted == null ? "—" : `${num(x.views_succeeded)}/${num(x.views_attempted)}`),
      h("td", { class: "muted small" }, x.finished_at || x.started_at ? full(x.finished_at || x.started_at) : "—")) })
    : h("div", { class: "empty" }, "Данные ежедневного каталога ещё не поступили");
  return card("Каталог Xbox + PlayStation — ежедневно",
    h("div", { class: "muted small" }, "Отдельный сбор каталогов семи конкурентов, независимо от попадания в топ-30. Суммы — по уникальным включённым карточкам; покрытие замерами указано под счётчиками. Неполный сбор не означает полный итог магазина."), table);
}

function collectionStatus(d) {
  const st = d.state || {}, round = d.last_successful_round || {};
  const successAt = d.last_successful_round_at || round.finished_at;
  const successTime = Date.parse(successAt), stateTime = Date.parse(st.at), snapshotTime = Date.parse(d.last);
  const recovered = Number.isFinite(successTime) && Number.isFinite(stateTime) && successTime >= stateTime;
  const laterSnapshot = Number.isFinite(stateTime) && Number.isFinite(snapshotTime) && snapshotTime > stateTime;
  let issue = null;
  if (["blocked", "error"].includes(st.value) && !recovered) {
    const label = st.value === "blocked" ? "Последнее ограничение Avito" : "Последняя ошибка сбора";
    issue = !Number.isFinite(successTime) && laterSnapshot
      ? h("span", { class: "badge warn" }, `${label}${st.at ? ": " + full(st.at) : ""}; после него поступали снимки`)
      : h("span", { class: "badge bad", title: st.at ? full(st.at) : "Время статуса неизвестно" }, st.value === "blocked"
        ? "Avito ограничил доступ — продолжаем недостающие страницы" : "Ошибка последнего сбора");
  }
  return h("div", { class: "muted small serp-status" },
    d.last ? `Последний снимок: ${full(d.last)}. ` : "Снимков ещё нет. ",
    Number.isFinite(successTime) ? h("div", {}, `Последний полный круг: ${full(successAt)}`
      + (Number.isFinite(round.groups) ? ` · ${num(round.groups)} срезов` : "")
      + (Number.isFinite(round.unique_items) ? ` · ${num(round.unique_items)} уникальных объявлений` : "")) : null,
    issue);
}

function renderSerp(body, d, reload) {
  const isTotal = d.city === "all";
  const queries = [...new Set(d.target_queries || SERP_TARGET_QUERIES)];
  const scopeSnaps = d.snaps.filter((x) => queries.includes(x.query));
  if (!queries.includes(SERP.q)) SERP.q = queries[0] || "";
  const shops = Object.values(d.ours);
  const stat = (q, shop) => d.stats.find((x) => x.query === q && x.shop === shop) || {};
  const nowPos = (q, shop) => { const sn = d.snaps.find((x) => x.query === q); return sn && d.now.find((x) => x.serp_id === sn.id && x.shop === shop); };

  const cityPick = h("div", { class: "seg" }, [["all", "Итого"], ...Object.entries(d.cities)].map(([k, v]) => h("button", { class: k === d.city ? "on" : "", onclick: () => {
    SERP.city = k; savePref("panel-serp", SERP); body.replaceChildren(h("div", { class: "empty" }, "Загружаю…")); reload();
  } }, v)));
  const status = collectionStatus(d);

  // ---- наши позиции ----
  const posRows = queries.map((q) => ({ q, sn: d.snaps.find((x) => x.query === q) }));
  const nowOf = (r, shop) => { const n = nowPos(r.q, shop); return n ? n.pos : null; };
  const shareOf = (r, shop) => { const a = stat(r.q, shop); return a.n1 ? Math.round((a.top1 / a.n1) * 100) : null; };
  const nowCell = (r, shop) => { const n = nowPos(r.q, shop); return h("td", { class: "r" }, n ? posCell(n.pos, `${num(n.in_top)} объявл. в топ-30`) : posCell(null, r.sn ? "Магазин не найден среди сохранённых строк этого снимка" : "По запросу ещё нет снимка")); };
  const cols = [["Запрос", (r) => r.q], ["Объявлений", (r) => r.sn?.total]];
  for (const shop of shops) {
    const k = SHOP_SHORT[shop] || shop;
    cols.push([`${k} последний`, (r) => nowOf(r, shop)], [`${k} сутки`, (r) => stat(r.q, shop).d1], [`${k} неделя`, (r) => stat(r.q, shop).d7],
      [`${k} месяц`, (r) => stat(r.q, shop).d30], [`${k} в топ-30`, (r) => shareOf(r, shop)]);
  }
  const ourTable = isTotal ? totalPositionTable(d, queries, shops) : flatTable({ id: "serp-our", cls: "serp-our", items: posRows,
    columns: cols.map(([label, val], i) => ({ label, val, cls: i ? "r" : "" })),
    row: (r) => h("tr", { class: r.q === SERP.q ? "on" : "", onclick: () => { SERP.q = r.q; savePref("panel-serp", SERP); renderSerp(body, d, reload); } },
      h("td", {}, r.q, h("div", { class: "muted small" }, r.sn ? when(r.sn.at) : "нет снимка")), h("td", { class: "r" }, num(r.sn?.total)),
      ...shops.flatMap((shop) => { const a = stat(r.q, shop), sh = shareOf(r, shop);
        return [nowCell(r, shop), h("td", { class: "r" }, posCell(a.d1)), h("td", { class: "r" }, posCell(a.d7)), h("td", { class: "r" }, posCell(a.d30)),
          h("td", { class: "r muted" }, sh == null ? "—" : sh + "%")]; })) });
  const positionNote = isTotal ? h("div", { class: "muted small" }, "GNS — GameNonStop, PREMIUM — PREMIUM MARKET. Показано лучшее место каждого магазина отдельно по городам; общей позиции для разных городов нет.") : null;

  // ---- топ-30 выбранного запроса ----
  const sn = d.snaps.find((x) => x.query === SERP.q);
  const querySnaps = scopeSnaps.filter((x) => x.query === SERP.q);
  const rows = isTotal ? totalQueryItems(d, querySnaps) : sn ? d.items.filter((x) => x.serp_id === sn.id) : [];
  const qPick = h("div", { class: "seg wrap" }, queries.map((q) => h("button", { class: q === SERP.q ? "on" : "", onclick: () => { SERP.q = q; savePref("panel-serp", SERP); renderSerp(body, d, reload); } }, q)));
  const who = (x) => d.ours[x.seller_url] ? "ours" : d.rivals[x.seller_url] ? "rival" : "";
  const top = rows.length ? flatTable({ id: "serp-top", cls: "serp-top", items: rows,
    columns: [[isTotal ? "Города — места" : "#", (x) => isTotal ? x.positions.map((p) => `${d.cities[p.city]} ${p.pos}`).join(" · ") : x.pos], ["Продавец", (x) => x.seller], ["Объявление", (x) => x.title], ["Цена", (x) => x.price],
      ["Продвижение", (x) => (x.xl ? 2 : 0) + (x.promoted ? 1 : 0)], ["Сегодня (Avito)", (x) => todayValue(x)], ["Всего", (x) => x.total], ["Ответ", (x) => x.reply]]
      .map(([label, val], i) => ({ label, val, cls: [0, 3, 5, 6].includes(i) ? "r" : "" })),
    row: (x) => h("tr", { class: "who-" + who(x) },
      h("td", { class: isTotal ? "small" : "r" }, isTotal ? x.positions.map((p) => h("div", {}, `${d.cities[p.city]} — `, posCell(p.pos))) : x.pos),
      h("td", {}, d.ours[x.seller_url] ? h("b", {}, x.seller) : x.seller, d.rivals[x.seller_url] ? h("span", { class: "badge warn", title: "конкурент из списка Макса" }, "конкурент") : ""),
      h("td", {}, h("a", { href: `https://www.avito.ru/${x.item_id}`, target: "_blank", rel: "noopener noreferrer" }, x.title), x.closed ? h("span", { class: "badge bad" }, "закрыто") : ""),
      h("td", { class: "r" }, rub(x.price)),
      h("td", {}, [x.xl && h("span", { class: "badge" }, "XL"), x.promoted && h("span", { class: "badge" }, "продвинуто")]),
      todayCell(x), h("td", { class: "r muted", title: x.vat ? `Замер: ${full(x.vat)}` : "Нет замера" }, num(x.total)),
      h("td", { class: "muted small" }, (x.reply || "").replace(/^Отвечает\s*/, ""))) })
    : h("div", { class: "empty" }, "Снимка по этому запросу ещё нет");

  // ---- конкуренты ----
  const scopeIds = new Set(scopeSnaps.map((x) => x.id));
  const all = d.items.filter((x) => scopeIds.has(x.serp_id));
  const sellerRows = d.sellers.map((x) => {
    const mine = all.filter((i) => i.seller_url === x.url);
    const uniq = uniqueViewItems(mine), known = uniq.filter((i) => todayValue(i) != null);
    const day = known.length ? known.reduce((sum, i) => sum + todayValue(i), 0) : null;
    const viewTimes = known.map((i) => i.vat).filter(Boolean).sort();
    return { ...x, name: d.ours[x.url] || d.rivals[x.url], ours: !!d.ours[x.url], n: scopeSnaps.length ? uniq.length : null,
      best: mine.length ? Math.min(...mine.map((i) => i.pos)) : null, day, measured: known.length,
      viewFirst: viewTimes[0], viewLast: viewTimes[viewTimes.length - 1], c: x.card || {} };
  });
  const rivalsTbl = flatTable({ id: "serp-rivals", items: sellerRows,
    columns: [["Продавец", (x) => x.name], ["Уникальных в топ-30", (x) => x.n], ["Лучшее место", (x) => x.best],
      ["Сегодня (Avito)", (x) => x.day], ["Собрано отзывов вчера", (x) => x.rev_y], ["За 7 дней", (x) => x.rev_7], ["Рейтинг", (x) => x.c.score],
      ["Отзывов всего", (x) => x.c.reviews], ["Активных", (x) => x.c.active]].map(([label, val], i) => ({ label, val, cls: i ? "r" : "" })),
    row: (x) => h("tr", { class: x.ours ? "who-ours" : "" },
      h("td", {}, x.ours ? h("b", {}, x.name) : h("a", { href: "https://www.avito.ru" + x.url, target: "_blank", rel: "noopener noreferrer" }, x.name)),
      h("td", { class: "r" }, num(x.n)), h("td", { class: "r" }, posCell(x.best)),
      h("td", { class: "r", title: x.measured ? `Счётчики «сегодня» уникальных карточек. Замеры: ${full(x.viewFirst)} — ${full(x.viewLast)}.` : "За текущую дату МСК замеров нет" }, num(x.day),
        h("div", { class: "muted small" }, x.n == null ? "нет снимков" : `${x.measured}/${x.n} с замером`)),
      h("td", { class: "r" }, num(x.rev_y)), h("td", { class: "r" }, num(x.rev_7)),
      h("td", { class: "r" }, x.c.score == null ? "—" : String(x.c.score).replace(".", ",")), h("td", { class: "r" }, num(x.c.reviews)), h("td", { class: "r" }, num(x.c.active))) });

  // ---- города ----
  const cityKeys = Object.keys(d.cities).filter((k) => k !== "moskva");
  const cityCell = (q, c) => {
    const xs = d.by_city.filter((x) => x.city === c && x.query === q);
    if (!xs.length) return h("td", { class: "muted ctr" }, "—");
    return h("td", { class: "ctr" }, shops.flatMap((shop, i) => { const x = xs.find((y) => y.shop === shop); return [i ? " · " : "", h("span", { class: "muted small" }, (SHOP_SHORT[shop] || shop) + " "), posCell(x?.pos)]; }), h("div", { class: "muted small" }, when(xs[0].at)));
  };
  const cityBest = (q, c, shop) => { const x = d.by_city.find((y) => y.city === c && y.query === q && y.shop === shop); return x ? x.pos : null; };
  const citiesTbl = flatTable({ id: "serp-cities", items: queries,
    columns: [{ label: "Запрос", val: (q) => q }, ...cityKeys.map((c) => ({ label: d.cities[c], cls: "ctr", val: (q) => cityBest(q, c, shops[0]) }))],
    row: (q) => h("tr", {}, h("td", {}, q), ...cityKeys.map((c) => cityCell(q, c))) });
  const note = h("div", { class: "foot-note muted" },
    "План обновления — каждые 15 минут: 10 запросов × 6 городов, 60 срезов, затем просмотры уникальных карточек топ-30 всех городов. Фактическое время указано рядом с данными. ",
    "«Сегодня (Avito)» — публичный счётчик карточки за дату МСК на момент замера, не прирост за 24 часа. Повторные ID в сводке учитываются один раз; рядом показано покрытие замерами. «—» означает отсутствие данных, 0 — измеренный ноль. ",
    "Место магазина — его лучшее наблюдаемое объявление. Отзывы показывают только собранные записи; динамические отзывы могут быть недоступны.");
  body.replaceChildren(
    h("div", { class: "filters" }, cityPick), status,
    isTotal ? totalSerpSummary(d, scopeSnaps) : "",
    card("Наши позиции" + (isTotal ? " — все города" : d.city !== "moskva" ? " — " + d.cities[d.city] : ""), ourTable, positionNote),
    card(isTotal ? "Топ-30 всех городов — уникальные объявления" : "Топ-30 — последний снимок", h("div", { class: "filters" }, qPick),
      isTotal ? h("div", { class: "muted small" }, `${querySnaps.length}/${Object.keys(d.cities).length} городов · ${num(rows.length)} уникальных объявлений. Взяты топ-30 каждого города; одинаковые объявления объединены, их просмотры учтены один раз.`)
        : sn ? h("div", { class: "muted small" }, `${full(sn.at)} · ${num(sn.total)} объявлений по запросу`) : "", top),
    card(isTotal ? "Конкуренты — итого по всем городам" : "Конкуренты — топ-30 выбранного города", h("div", { class: "muted small" },
      isTotal ? `Все города: ${scopeSnaps.length}/${queries.length * Object.keys(d.cities).length} срезов. Карточки и просмотры учтены один раз по всем запросам и городам; это итог наблюдаемого топ-30, а не всего магазина.`
        : `${d.cities[d.city]}: уникальные карточки топ-30, снимки по ${scopeSnaps.length}/${queries.length} целевым запросам; сумма известных счётчиков не означает полный итог магазина`), rivalsTbl),
    dailyCatalog(d),
    d.city === "moskva" ? card("Города — лучшее место", citiesTbl) : "",
    note);
}
