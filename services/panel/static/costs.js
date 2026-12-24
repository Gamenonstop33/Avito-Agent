// Расходы: свои — вводом здесь, Avito — сами из статистики (по месяцам).
"use strict";

const COSTS = loadPref("panel-costs", { range: "365" });

function costsView() {
  const page = h("div", { class: "page wide" });
  const body = h("div", {}, h("div", { class: "empty" }, "Загрузка…"));
  const ranges = h("div", { class: "seg" }, [["month", "Этот месяц"], ["prev", "Прошлый месяц"], ["90", "90 дней"], ["365", "Год"]].map(([v, l]) =>
    h("button", { class: v === COSTS.range ? "on" : "", onclick: (e) => {
      COSTS.range = v; savePref("panel-costs", COSTS);
      ranges.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b === e.target)); load();
    } }, l)));
  page.append(h("div", { class: "page-head" }, h("h1", {}, "Расходы")), h("div", { class: "filters" }, ranges), body);

  async function load() {
    const [a, b] = rangeDates(COSTS.range);
    let d;
    try { d = await api(`/api/expenses?start=${a}&end=${b}`); } catch (e) { body.replaceChildren(h("div", { class: "empty" }, e.message)); return; }
    if (d.ps) {   // PlayStation: те же блоки; игр и личных у PS нет, прайс — поставщика в USDT, ниже кошелёк USDT
      body.replaceChildren(h("div", { class: "grid2" }, h("div", { class: "stack" }, stockTable(d), expenseForm(d, load), ownList(d, load)),
        h("div", { class: "stack" }, avitoTable(d), psSupplierEditor(d.ps.supplier, load))), psWallet({ wallet: d.ps.wallet }, load));
      return;
    }
    body.replaceChildren(h("div", { class: "grid2" }, h("div", { class: "stack" }, stockTable(d), gamesTable(d), expenseForm(d, load), ownList(d, load)),
      h("div", { class: "stack" }, avitoTable(d), priceEditor(d, load), priceEditor(d, load, PERSONAL_PRICES))));
  }
  load();
  return page;
}

function expenseForm(d, reload) {
  const err = h("div", { class: "err", hidden: true });
  const f = h("form", { class: "card", autocomplete: "off" }, h("h3", {}, "Внести расход"), h("div", { class: "card-hint" }, d.ps
    ? "только то, что кабинет не считает сам: авитологи, сервисы, зарплата и т.п. Рекламу Avito, закупку PS (вносится в «Учётках»), налог 6% и эквайринг 0,7% вносить не нужно"
    : "только то, что кабинет не считает сам: авитологи, подарочные игры, сервисы, зарплата и т.п. Рекламу Avito, закупку учёток, игр и личных, налог 6% и эквайринг 0,7% вносить не нужно"),
    h("div", { class: "form-row" },
      h("label", {}, "Дата", h("input", { type: "date", name: "day", required: true, value: iso(mskToday()) })),
      h("label", {}, "Сумма, ₽", h("input", { type: "number", name: "amount", min: "1", step: "0.01", required: true, inputmode: "decimal" })),
      h("label", {}, "Магазин", h("select", { name: "shop" }, h("option", { value: "" }, "Общий"), d.shops.map((x) => h("option", { value: x }, x))))),
    h("div", { class: "form-row" },
      h("label", {}, "Статья", h("input", { name: "category", list: "cat-list", required: true, placeholder: d.categories[0] }),
        h("datalist", { id: "cat-list" }, d.categories.map((x) => h("option", { value: x })))),
      h("label", { class: "grow" }, "Комментарий", h("input", { name: "note" }))),
    err, h("button", { class: "btn primary", type: "submit" }, "Добавить"));
  f.onsubmit = async (e) => {
    e.preventDefault(); err.hidden = true;
    const v = Object.fromEntries(new FormData(f));
    try {
      await api("/api/expenses", { method: "POST", body: { ...v, amount: +v.amount, shop: v.shop || null } });
      toast("Расход добавлен"); reload();
    } catch (x) { err.textContent = x.message; err.hidden = false; }
  };
  return f;
}

function ownList(d, reload) {
  const sign = (r) => (d.income || []).includes(r.category) ? -1 : 1;   // компенсация — минус расход
  d.rows.forEach((r) => { r.amount = sign(r) * Math.abs(+r.amount); });
  const total = d.rows.reduce((a, r) => a + +r.amount, 0);
  const byMonth = {};
  d.rows.forEach((r) => { (byMonth[r.day.slice(0, 7) + "-01"] = byMonth[r.day.slice(0, 7) + "-01"] || []).push(r); });
  const del = (r) => h("button", { class: "ghost", type: "button", title: "Удалить", onclick: async () => {
    if (!confirm(`Удалить расход «${r.category}» на ${rub(Math.abs(+r.amount))}?`)) return;
    try { await api(`/api/expenses/${r.id}`, { method: "DELETE" }); toast("Удалено"); reload(); } catch (e) { toast(e.message); }
  } }, "✕");
  const rows = Object.keys(byMonth).sort().reverse().map((m) => ({ label: bucketLabel(m, "month", true), ord: m,
    amount: byMonth[m].reduce((a, r) => a + +r.amount, 0), n: byMonth[m].length,
    children: byMonth[m].map((r) => ({ label: `${fmtDay(r.day)} · ${r.category}${r.note ? " — " + r.note : ""}`, ord: r.day, amount: +r.amount, shop: r.shop || "Общий", row: r })) }));
  return card(`Прочие расходы, внесённые вручную: ${rub(total)}`, rows.length ? treeTable({ id: "costs-own", rows,
    columns: [{ label: "Месяц ▸ запись" }, { label: "Магазин", cell: (n) => n.row ? n.shop : n.n != null ? `${n.n} шт` : "", cls: "muted", val: (n) => n.row ? n.shop : n.n },
      { label: "Сумма", cell: (n) => rub(n.amount), cls: "r b", val: (n) => n.amount }, { label: "", cell: (n) => n.row ? del(n.row) : "", cls: "act" }],
    total: { label: "Всего", amount: total, n: d.rows.length } })
    : h("div", { class: "empty" }, "За период прочих расходов нет. Сервисы, зарплата, налоги вне ИП — вносите сюда, они войдут в прибыль. Закупка учёток, налог 6% и эквайринг 0,7% считаются сами — вручную их не добавляйте."));
}

function avitoTable(d) {
  const tree = {};
  d.avito.forEach((r) => {
    const m = (tree[r.month] = tree[r.month] || {}); const sh = (m[r.shop] = m[r.shop] || []); sh.push(r);
  });
  const rows = Object.keys(tree).sort().reverse().map((m) => {
    const shops = Object.keys(tree[m]).map((sh) => ({ label: sh, amount: tree[m][sh].reduce((a, r) => a + +r.amount, 0),
      children: tree[m][sh].sort((x, y) => y.amount - x.amount).map((r) => ({ label: r.kind, amount: +r.amount })) }));
    return { label: bucketLabel(m, "month", true), ord: m, amount: shops.reduce((a, x) => a + x.amount, 0), children: shops.sort((x, y) => y.amount - x.amount) };
  });
  const total = rows.reduce((a, r) => a + r.amount, 0);
  return card(`Реклама на Avito: ${rub(total)}`, h("div", { class: "card-hint" }, "Avito списывает сам, кабинет забирает каждые 3 часа. Нажмите месяц ▸ — магазины, магазин ▸ — виды рекламы"), rows.length ? treeTable({ id: "costs-avito", rows,
    columns: [{ label: "Месяц ▸ магазин ▸ вид" }, { label: "Сумма", cell: (n) => rub(n.amount), cls: "r b", val: (n) => n.amount }],
    total: { label: "Всего", amount: total } })
    : h("div", { class: "empty" }, "Статистика Avito ещё загружается — первый раз за год, это пару минут."));
}

function stockTable(d) {
  const byMonth = {};
  d.stock.forEach((r) => { (byMonth[r.month] = byMonth[r.month] || []).push(r); });
  const sum = (list, k) => list.reduce((a, r) => a + +r[k], 0);
  const rows = Object.keys(byMonth).sort().reverse().map((m) => ({ label: bucketLabel(m, "month", true), ord: m,
    n: sum(byMonth[m], "n"), amount: sum(byMonth[m], "amount"), unpriced: sum(byMonth[m], "unpriced"),
    children: byMonth[m].map((r) => ({ label: r.label || `на ${r.months} мес`, ord: r.months ?? r.label, n: r.n, amount: +r.amount, unpriced: r.unpriced })) }));
  const total = { label: "Всего", n: sum(d.stock, "n"), amount: sum(d.stock, "amount"), unpriced: sum(d.stock, "unpriced") };
  const ps = !!d.ps;
  return card(`Закупка ${ps ? "PS" : "учёток"}: ${rub(total.amount)} за ${num(total.n)} шт`, h("div", { class: "card-hint" }, ps
    ? "считается сама: каждая закупка из «Учёток» (учётка, PS Plus, EA Play, повышение тарифа) — в день оплаты, рубли по курсу кошелька USDT; затраты замен — в день замены. Нажмите месяц ▸ — по видам"
    : "считается сама: каждая учётка из таблицы — в день активации по закупочной цене своего срока плюс 1,5% комиссии за конвертацию в USDT. Нажмите месяц ▸ — разбивка по срокам"), rows.length ? treeTable({ id: "costs-stock", rows,
    columns: [{ label: ps ? "Месяц ▸ что купили" : "Месяц ▸ срок учётки" }, { label: ps ? "Закупок" : "Учёток", cell: (n) => num(n.n), val: (n) => +n.n }, { label: "Сумма", cell: (n) => rub(n.amount), cls: "r b", val: (n) => n.amount },
      ...(ps ? [] : [{ label: "Без цены", cell: (n) => n.unpriced ? `${n.unpriced} шт.` : "", cls: "r muted", val: (n) => +n.unpriced || 0 }])], total })
    : h("div", { class: "empty" }, ps ? "За период закупок PS не было." : "За период учёток не активировали."),
    ps ? "" : h("div", { class: "muted small" }, "«Без цены» — такого срока нет в закупочном прайсе ниже, добавьте строку."));
}

// игры (06.12): по утреннему списку в VK — бот находит в переписке, владелец проверяет
function gamesTable(d) {
  const byMonth = {};
  (d.games || []).forEach((r) => { (byMonth[r.day.slice(0, 7) + "-01"] = byMonth[r.day.slice(0, 7) + "-01"] || []).push(r); });
  const sum = (list, k) => list.reduce((a, r) => a + +r[k], 0);
  const rows = Object.keys(byMonth).sort().reverse().map((m) => ({ label: bucketLabel(m, "month", true), ord: m,
    n: sum(byMonth[m], "n"), amount: sum(byMonth[m], "cost"), sold: sum(byMonth[m], "amount"), draft: sum(byMonth[m], "draft"),
    children: byMonth[m].map((r) => ({ label: `${fmtDay(r.day)} · ${r.shop}`, ord: r.day, n: r.n, amount: +r.cost, sold: +r.amount, draft: r.draft })) }));
  const all = d.games || [];
  const total = { label: "Всего", n: sum(all, "n"), amount: sum(all, "cost"), sold: sum(all, "amount"), draft: sum(all, "draft") };
  return card(`Закупка игр: ${rub(total.amount)} за ${num(total.n)} шт`, h("div", { class: "card-hint" }, "считается сама с 1 декабря: каждое утро в 10:00 бот присылает в VK игры, проданные вчера (нашёл в переписке), владелец проверяет. Закупка — сколько заплатил сам; бот ставит оценку: цена минус 800 ₽ (GTA 6 — 1000 ₽), но наценка не больше 30% цены — владелец правит"),
    rows.length ? treeTable({ id: "costs-games", rows,
      columns: [{ label: "Месяц ▸ день" }, { label: "Игр", cell: (n) => num(n.n), val: (n) => +n.n }, { label: "Продали за", cell: (n) => rub(n.sold), cls: "r", val: (n) => n.sold },
        { label: "Купили за", cell: (n) => rub(n.amount), cls: "r b", val: (n) => n.amount },
        { label: "Не проверено", cell: (n) => n.draft ? `${n.draft} шт.` : "", cls: "r muted", val: (n) => +n.draft || 0 }], total })
    : h("div", { class: "empty" }, "За период игр нет. Первый список придёт в VK утром в 10:00."));
}

const PERSONAL_PRICES = { key: "personal_prices", url: "/api/personal-prices", id: "costs-personal", term: "Срок личного, мес", price: "Цена поставщика, ₽",
  title: "Сколько стоит подключить личный аккаунт (прайс поставщика)", hint: "закупка личного аккаунта считается в день продажи по цене его срока. Нет срока в прайсе — закупка 0, добавьте строку",
  saved: "Прайс личных сохранён" };

function priceEditor(d, reload, o = { key: "prices", url: "/api/purchase-prices", id: "costs-price", term: "Срок учётки, мес", price: "Закупочная цена, ₽",
  title: "Сколько стоит купить учётку (закупочный прайс)", hint: "цены поставщика, без комиссии: 1,5% за конвертацию в USDT кабинет прибавляет сам. Поменяли цену — нажмите «Сохранить прайс»",
  saved: "Прайс сохранён — закупка пересчитана" }) {
  const rows = (d[o.key] || []).map((p, i) => ({ ...p, i }));   // i — порядок без сортировки
  const err = h("div", { class: "err", hidden: true });
  const tbody = h("tbody", {});
  const draw = () => tbody.replaceChildren(...rows.map((p, i) => h("tr", {},
    h("td", {}, h("input", { type: "number", min: "1", max: "36", value: p.months, class: "cell-in", oninput: (e) => { p.months = +e.target.value; } })),
    h("td", {}, h("input", { type: "number", min: "0", step: "1", value: +p.price, class: "cell-in", oninput: (e) => { p.price = +e.target.value; } })),
    h("td", {}, h("input", { value: p.note || "", class: "cell-in wide", oninput: (e) => { p.note = e.target.value; } })),
    h("td", { class: "act" }, h("button", { class: "ghost", type: "button", title: "Убрать строку", onclick: () => { rows.splice(i, 1); draw(); } }, "✕")))));
  const val = (k, f) => ({ key: k, val: (p) => f(p[k]) }), n = (v) => v === "" || v == null ? null : +v;
  const head = sortHead(o.id, [{ label: o.term, ...val("months", n) }, { label: o.price, ...val("price", n) },
    { label: "Пометка", ...val("note", (v) => v) }, { label: "" }], firstDir(rows), (c, dir) => { rows.splice(0, rows.length, ...sortBy(rows, c ? c.val : (p) => p.i, c ? dir : 1)); draw(); });
  head.run();
  const save = h("button", { class: "btn primary", onclick: async () => {
    err.hidden = true;
    try {
      await api(o.url, { method: "PUT", body: { items: rows.filter((r) => r.months).map((r) => ({ months: r.months, price: +r.price || 0, note: r.note || null })) } });
      toast(o.saved); reload();
    } catch (e) { err.textContent = e.message; err.hidden = false; }
  } }, "Сохранить прайс");
  return card(o.title, h("div", { class: "card-hint" }, o.hint), h("div", { class: "tbl-wrap" }, h("table", { class: "tbl" },
      h("thead", {}, head.tr), tbody)),
    err, h("div", { class: "form-row" }, save,
      h("button", { class: "btn", onclick: () => { rows.push({ months: "", price: "", note: "", i: Math.max(0, ...rows.map((p) => p.i)) + 1 }); draw(); } }, "+ Строка"),
      h("span", { class: "muted small" }, "Новая цена меняет закупку и задним числом — прайс один на всё время.")));
}
