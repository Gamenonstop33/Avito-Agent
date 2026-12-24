// PlayStation (23.12): склад учёток PS, заказы и выдача, кошелёк USDT, прайс и тексты. API — /api/ps.
// 24.12 (Леонид): «должно быть все то же самое… плитки на даше, как все выглядит; отличие в выдаче может быть, структуре
// учеток; почта там не нужна». Дашборд, реклама, аналитик, замены, карточки и расходы PS — экраны Xbox на данных PS
// (app.js, PLAT); здесь — свои у PS «Учётки» (склад, заказы и выдача, прайс и тексты), «Выдача» и блоки «Расходов»:
// прайс поставщика в USDT и кошелёк.
"use strict";

const PS = loadPref("panel-ps", { sub: "stock" });
const PS_TABS = [["stock", "Склад"], ["orders", "Заказы и выдача"], ["prices", "Прайс и тексты"]];
const PS_TARIFF = { deluxe: "Deluxe", extra: "Extra", essential: "Essential" };
const PS_STATUS = { created: "ждёт оплаты", paid: "выдать", issued: "выдан", part_refunded: "возврат части", refunded: "возврат", cancelled: "отменён" };
const PS_SHOW = { main: "основной", alt: "альтернатива", request: "по запросу", off: "не показывать" };
const PS_KIND = { primary: "осн", extra: "доп" };
const psDay = (x) => x ? fmtDay(String(x).slice(0, 10)) : "—";
const psUsdt = (x) => x == null ? "—" : `${Number(x).toLocaleString("ru-RU", { maximumFractionDigits: 2 })} USDT`;

// «Учётки» PS: склад, заказы и выдача, прайс продажи и тексты клиенту
function psView() {
  const page = h("div", { class: "page wide" });
  const cur = () => PS_TABS.some(([v]) => v === PS.sub) ? PS.sub : PS_TABS[0][0];
  const body = h("div", {}, h("div", { class: "empty" }, "Загрузка…"));
  const tabs = h("div", { class: "seg" }, PS_TABS.map(([v, l]) => h("button", { class: v === cur() ? "on" : "", onclick: (e) => {
    PS.sub = v; savePref("panel-ps", PS);
    tabs.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b === e.target)); load();
  } }, l)));
  page.append(h("div", { class: "page-head" }, h("h1", {}, "Учётки"), h("span", { class: "dates" }, "склад учёток PS, заказы и выдача мест, прайс и тексты клиенту")),
    h("div", { class: "filters" }, tabs), body);
  async function load() {
    let d;
    try { d = await api("/api/ps"); } catch (e) { body.replaceChildren(h("div", { class: "empty" }, e.message)); return; }
    const view = { stock: psStock, orders: psOrders, prices: psPrices }[cur()];
    body.replaceChildren(psTiles(d), view(d, load));
  }
  load();
  return page;
}

// «Выдача» PS: парсер выдачи Avito собирает только запросы Xbox (market.*, ведёт Леонид)
function psSerpView() {
  return h("div", { class: "page wide" }, h("div", { class: "page-head" }, h("h1", {}, "Выдача Avito")),
    h("div", { class: "card empty" }, "Выдачу Avito по PlayStation парсер пока не собирает — в нём только запросы Xbox. Добавим запросы PS — раздел будет как у Xbox."));
}

function psTile(label, hint, value, extra, cls) {
  return h("div", { class: "tile" }, h("div", { class: "tl" }, label), h("div", { class: "th2 muted" }, hint),
    h("div", { class: "tpair" }, h("div", {}, h("div", { class: "tv " + (cls || "") }, value))), h("div", { class: "tc" }),
    h("div", { class: "tx muted" }, extra || ""));
}

function psTiles(d) {
  const free = (c) => Object.entries(d.free).filter(([k]) => k.startsWith(c + ":")).reduce((a, [, n]) => a + n, 0);
  const detail = (c) => Object.entries(d.free).filter(([k]) => k.startsWith(c + ":"))
    .map(([k, n]) => `${PS_TARIFF[k.split(":")[1].replace("+ea", "")] || "?"}${k.endsWith("+ea") ? " + EA" : ""}: ${n}`).join(" · ");
  return h("div", { class: "tiles-box" }, h("div", { class: "tiles dash-tiles" },
    psTile("Свободно PS4", "мест на действующих учётках", num(free("ps4")), detail("ps4"), free("ps4") ? "" : "bad"),
    psTile("Свободно PS5", "мест на действующих учётках", num(free("ps5")), detail("ps5"), free("ps5") ? "" : "bad"),
    psTile("Ждут выдачи", "оплачены, место не выдано", num(d.queue.length), "", d.queue.length ? "bad" : "good"),
    psTile("Кошелёк USDT", "остаток и средний курс остатка", psUsdt(d.wallet.usdt),
      d.wallet.rate ? `курс ${Number(d.wallet.rate).toLocaleString("ru-RU", { maximumFractionDigits: 4 })} ₽` : "пополнений ещё не было",
      d.wallet.usdt < 0 ? "bad" : ""),
    psTile("Продлить", "у клиента срок дольше, чем подписка на учётке", num(d.renew.length),
      d.renew.slice(0, 3).map((r) => `№${r.account_id}: PS Plus ${r.plus} дн${r.ea ? `, EA ${r.ea} дн` : ""}`).join(" · "), d.renew.length ? "bad" : "good")));
}

function psForm(title, hint, rows, submit, label = "Сохранить") {
  const err = h("div", { class: "err", hidden: true });
  const f = h("form", { class: "card", autocomplete: "off" }, h("h3", {}, title), hint ? h("div", { class: "card-hint" }, hint) : "",
    ...rows.map((r) => h("div", { class: "form-row" }, r)), err, h("button", { class: "btn primary", type: "submit" }, label));
  f.onsubmit = async (e) => {
    e.preventDefault(); err.hidden = true;
    const btn = f.querySelector("button[type=submit]"); btn.disabled = true;
    try { await submit(Object.fromEntries(new FormData(f)), f); } catch (x) { err.textContent = x.message; err.hidden = false; }
    btn.disabled = false;
  };
  return f;
}
const psIn = (label, attrs, cls) => h("label", { class: cls || "" }, label, h("input", attrs));
const psNum = (v) => v === "" || v == null ? null : +String(v).replace(",", ".");
// цена поставщика, USDT: item — тариф, "ea" или "account"
const psSupCost = (sup, region, item, months) => item === "account" ? sup.account : sup.regions?.[region]?.[item]?.[String(months)];

// ---------- склад ----------
function psStock(d, reload) {
  const sup = d.settings.supplier;
  const raw = h("textarea", { rows: 5, class: "cell-in wide", placeholder: "Deluxe 12m UA\nПочта - …\nПароль от PSN - …\nПароль от Почты - …\nДата рождения: …\n2FA : …\nРезервные коды - …" });
  const parseBtn = h("button", { class: "btn small", type: "button", onclick: async () => {
    try {
      const r = await api("/api/ps/accounts/parse", { method: "POST", body: { text: raw.value } });
      const el = form.elements;
      for (const k of ["login", "password", "mail_password", "birthday", "totp", "tariff", "months", "region"]) if (r[k] != null) el[k].value = r[k];
      if (r.ea != null) el.ea.value = r.ea ? "1" : "";
      el.codes.value = r.codes.join(" ");
      raw.value = "";
      fillCosts();
      toast(`Разобрано: ${r.codes.length} ${plural(r.codes.length, "код", "кода", "кодов")}${r.totp ? ", ключ 2FA" : ""} — проверьте и добавьте`);
    } catch (e) { alert(e.message); }
  } }, "Разобрать");
  const form = psForm("Новая учётка", "Вставьте сообщение поставщика и нажмите «Разобрать» — поля заполнятся сами. Клиенту уйдут только логин, пароль PSN и один резервный код; пароль почты, дата рождения и 2FA остаются в кабинете. Суммы в USDT подставляются из прайса поставщика (можно поправить) и пересчитываются в рубли по среднему курсу кошелька или по курсу, который укажете.",
    [[h("label", { class: "grow" }, "Сообщение поставщика", raw), parseBtn],
     [psIn("Логин (почта)", { name: "login", required: true }, "grow"), psIn("Пароль PSN", { name: "password" }), psIn("Поставщик", { name: "supplier", list: "ps-sup" })],
     [psIn("Пароль от почты", { name: "mail_password" }), psIn("Дата рождения", { name: "birthday", placeholder: "как у поставщика" }),
      psIn("Ключ 2FA", { name: "totp", placeholder: "base32" }, "grow")],
     [h("label", {}, "Регион", h("select", { name: "region" }, [["UA", "Украина"], ["TR", "Турция"]].map(([v, l]) => h("option", { value: v }, l)))),
      h("label", {}, "Тариф", h("select", { name: "tariff" }, ["deluxe", "extra"].map((t) => h("option", { value: t }, PS_TARIFF[t])))),
      h("label", {}, "EA Play", h("select", { name: "ea" }, h("option", { value: "" }, "нет"), h("option", { value: "1" }, "есть"))),
      psIn("Начало подписки", { name: "starts_on", type: "date", value: iso(mskToday()) }),
      psIn("Срок, мес", { name: "months", type: "number", min: 1, max: 24, value: 12 })],
     [psIn("PS Plus, USDT", { name: "plus_usdt", inputmode: "decimal" }),
      psIn("EA Play, USDT", { name: "ea_usdt", inputmode: "decimal" }),
      psIn("Сама учётка, USDT", { name: "account_usdt", inputmode: "decimal" }),
      psIn("Курс, ₽ (если не по кошельку)", { name: "rate", inputmode: "decimal", placeholder: d.wallet.rate ? Number(d.wallet.rate).toFixed(4) : "" })],
     [h("label", { class: "grow" }, "Резервные коды (через пробел или с новой строки)", h("textarea", { name: "codes", rows: 3, class: "cell-in wide" }))]],
    async (v, f) => {
      const usd = (x) => ({ usdt: psNum(x) });
      await api("/api/ps/accounts", { method: "POST", body: { login: v.login, password: v.password || null, supplier: v.supplier || null, region: v.region,
        mail_password: v.mail_password || null, birthday: v.birthday || null, totp: v.totp || null, months: +v.months || 12,
        tariff: v.tariff, ea: !!v.ea, starts_on: v.starts_on || null, plus: usd(v.plus_usdt), ea_cost: usd(v.ea_usdt), account: usd(v.account_usdt),
        rate: psNum(v.rate), codes: [v.codes || ""] } });
      f.reset(); toast("Учётка добавлена"); reload();
    }, "Добавить учётку");
  // суммы из прайса: подставляем, пока поле не правили руками (или оно пустое)
  const fillCosts = () => {
    const el = form.elements, region = el.region.value, months = +el.months.value || 12;
    const want = { plus_usdt: psSupCost(sup, region, el.tariff.value, months), ea_usdt: el.ea.value ? psSupCost(sup, region, "ea", months) : null,
      account_usdt: psSupCost(sup, region, "account") };
    for (const [k, x] of Object.entries(want)) {
      const inp = el[k];
      if (inp.value !== "" && inp.dataset.auto !== inp.value) continue;
      inp.value = x == null ? "" : String(x); inp.dataset.auto = inp.value;
    }
  };
  for (const k of ["region", "tariff", "ea", "months"]) form.elements[k].addEventListener("change", fillCosts);
  form.addEventListener("reset", () => setTimeout(() => { for (const k of ["plus_usdt", "ea_usdt", "account_usdt"]) delete form.elements[k].dataset.auto; fillCosts(); }));
  fillCosts();
  const suppliers = h("datalist", { id: "ps-sup" }, [...new Set(d.accounts.map((a) => a.supplier).filter(Boolean))].map((x) => h("option", { value: x })));

  const placeCell = (a) => h("div", { class: "ps-places" }, a.places.map((p) => h("span", { class: "badge" + (p.issue_id ? "" : " code"),
    title: p.issue_id ? `${p.client || "клиент"} · ${p.shop || ""} · до ${psDay(p.until)}` : "свободно" },
    `${p.console.toUpperCase()}${p.kind === "extra" ? " " + PS_KIND.extra : ""}${p.issue_id ? ": " + (p.client || "клиент") : ""}`)));
  const act = (a) => h("td", { class: "act" },
    h("button", { class: "btn small", onclick: () => psSecret(a) }, "Пароль"),
    h("button", { class: "btn small", onclick: async () => {
      const c = prompt(`Резервные коды для учётки №${a.id} (через пробел):`); if (!c) return;
      try { const r = await api(`/api/ps/accounts/${a.id}/codes`, { method: "POST", body: { codes: [c] } }); toast(`Добавлено кодов: ${r.added}`); reload(); } catch (e) { alert(e.message); }
    } }, "+ коды"),
    h("button", { class: "btn small", onclick: () => psPurchaseDialog(a, d, reload) }, "Закупка"),
    a.status === "active" ? h("button", { class: "btn small", onclick: async () => {
      if (!confirm(`Списать учётку №${a.id}? Новые места с неё выдаваться не будут.`)) return;
      try { await api(`/api/ps/accounts/${a.id}/off`, { method: "POST" }); reload(); } catch (e) { alert(e.message); }
    } }, "Списать") : "");
  const table = d.accounts.length ? flatTable({ id: "ps-acc", items: d.accounts,
    columns: [["№", (a) => a.id], ["Учётка", (a) => a.login], ["Подписка", (a) => a.plus_until ? Date.parse(a.plus_until) : 0], ["Места", (a) => a.free],
      ["Коды", (a) => +a.codes_left], ["Закупка", (a) => +a.cost], ["Продано", (a) => +a.revenue], ["Итог", (a) => +a.result], ["", null]]
      .map(([label, val], i) => ({ label, val, cls: i >= 4 && i <= 7 ? "r" : "" })),
    row: (a) => h("tr", { class: a.status === "off" ? "muted" : "" },
      h("td", {}, `№${a.id}`), h("td", {}, a.login, h("div", { class: "muted small" }, [a.region, a.supplier].filter(Boolean).join(" · "))),
      h("td", {}, a.tariff ? PS_TARIFF[a.tariff] : "—", a.ea_until ? " + EA" : "",
        h("div", { class: "muted small" }, a.status === "off" ? "списана" : a.expired ? "подписка кончилась" :
          `до ${psDay(a.plus_until)}${a.ea_until && a.ea_until !== a.plus_until ? `, EA до ${psDay(a.ea_until)}` : ""}`)),
      h("td", {}, placeCell(a)),
      h("td", { class: "r" }, +a.codes_left ? num(a.codes_left) : h("span", { class: "badge bad" }, "нет")),
      h("td", { class: "r" }, rub(+a.cost)), h("td", { class: "r" }, rub(+a.revenue)), h("td", { class: "r" }, moneyCell(+a.result)), act(a)) })
    : h("div", { class: "empty" }, "Учёток PS пока нет — добавьте первую формой выше.");
  return h("div", {}, psPlacesCard(d, reload), form, suppliers, card("Учётки PS", table),
    h("div", { class: "foot-note muted" }, "Итог учётки — выручка заказов, выданных с неё, минус вся закупка (учётка, подписки, повышения) и затраты замен. Одна продажа с учётки обычно в минусе: подбор места сначала заполняет учётки, где уже есть продажи."));
}

function psPlacesCard(d, reload) {
  const cur = d.settings.places, four = cur.length >= 4;
  const LAYOUTS = { four: [{ console: "ps4", kind: "primary" }, { console: "ps4", kind: "primary" }, { console: "ps5", kind: "primary" }, { console: "ps5", kind: "primary" }],
    two: [{ console: "ps4", kind: "primary" }, { console: "ps5", kind: "primary" }] };
  return card("Места на новой учётке", h("div", { class: "card-hint" }, "Макс 23.12: на учётку 4 консоли — 2 PS4 и 2 PS5, каждой свой резервный код; основного и дополнительного места нет, инструкция одна на PS4 и одна на PS5. Если вторая консоль вида не заработает — переключите на 1+1. Касается только новых учёток."),
    h("div", { class: "seg" }, [["four", "2 PS4 + 2 PS5"], ["two", "1 PS4 + 1 PS5"]].map(([k, l]) => h("button", { class: (k === "four") === four ? "on" : "", onclick: async () => {
      try { await api("/api/ps/settings/places", { method: "PUT", body: { value: LAYOUTS[k] } }); toast("Сохранено"); reload(); } catch (e) { alert(e.message); }
    } }, l))));
}

function psPurchaseDialog(a, d, reload) {
  const dlg = h("dialog", { class: "card ps-dlg" });
  const sup = d.settings.supplier, fee = sup.regions?.[a.region]?.upgrade_fee;
  const f = psForm(`Закупка для учётки №${a.id}`, `Продление PS Plus или EA Play (с конца текущего периода), повышение тарифа (с сегодня до конца текущего PS Plus; сумма апгрейда${fee != null ? ` + ${String(fee).replace(".", ",")} USDT` : ""} поставщику — по факту), комиссия или прочее. Серая подсказка в поле USDT — цена за 12 мес по прайсу поставщика.`,
    [[h("label", {}, "Что", h("select", { name: "kind" }, [["plus", "Продление PS Plus"], ["ea", "EA Play"], ["upgrade", "Повышение тарифа"], ["fee", "Комиссия"], ["other", "Прочее"]].map(([v, l]) => h("option", { value: v }, l)))),
      h("label", {}, "Тариф", h("select", { name: "tariff" }, ["deluxe", "extra"].map((t) => h("option", { value: t, selected: t === a.tariff }, PS_TARIFF[t]))))],
     [psIn("USDT", { name: "usdt", inputmode: "decimal" }), psIn("или рубли", { name: "rub", inputmode: "decimal" }), psIn("Курс, ₽", { name: "rate", inputmode: "decimal", placeholder: d.wallet.rate ? Number(d.wallet.rate).toFixed(4) : "" })],
     [psIn("Начало (необязательно)", { name: "starts_on", type: "date" }), psIn("Конец (необязательно)", { name: "ends_on", type: "date" }), psIn("Пометка", { name: "note" }, "grow")]],
    async (v) => {
      await api(`/api/ps/accounts/${a.id}/purchases`, { method: "POST", body: { kind: v.kind, tariff: ["plus", "upgrade"].includes(v.kind) ? v.tariff : null,
        usdt: psNum(v.usdt), rub: psNum(v.rub), rate: psNum(v.rate), starts_on: v.starts_on || null, ends_on: v.ends_on || null, note: v.note || null } });
      dlg.close(); dlg.remove(); toast("Закупка внесена"); reload();
    }, "Внести");
  const hint = () => {
    const el = f.elements, k = el.kind.value;
    const x = k === "plus" ? psSupCost(sup, a.region, el.tariff.value, 12) : k === "ea" ? psSupCost(sup, a.region, "ea", 12) : null;
    el.usdt.placeholder = x == null ? "" : String(x);
  };
  f.elements.kind.addEventListener("change", hint); f.elements.tariff.addEventListener("change", hint); hint();
  dlg.append(f, h("button", { class: "btn", type: "button", onclick: () => { dlg.close(); dlg.remove(); } }, "Закрыть"));
  document.body.append(dlg); dlg.showModal();
}

// ---------- заказы ----------
function psOrders(d, reload) {
  const live = d.prices.filter((p) => p.show !== "off" && p.price_id);
  const form = psForm("Новый заказ", "Пока бот PS не продаёт — заказ вносится здесь. Ссылка на чат: магазин и клиент подставятся сами, и данные можно отправить клиенту в чат кнопкой «Выдать».",
    [[h("label", { class: "grow" }, "Позиция", h("select", { name: "sku", required: true }, live.map((p) => h("option", { value: p.sku }, `${p.title} — ${rub(+p.price_rub)}`)))),
      psIn("Скидка, ₽", { name: "discount", inputmode: "decimal", value: "0" })],
     [psIn("Ссылка на чат Avito", { name: "chat", placeholder: "https://www.avito.ru/profile/messenger/channel/u2i-…" }, "grow"),
      h("label", {}, "Магазин (без ссылки)", h("select", { name: "shop" }, d.shops.map((s) => h("option", { value: s }, s)))),
      psIn("Клиент", { name: "client" })],
     [h("label", {}, "Оплата", h("select", { name: "paid" }, h("option", { value: "1" }, "уже оплачен"), h("option", { value: "" }, "ждёт оплаты"))),
      psIn("Куда пришла", { name: "channel", placeholder: "ИП / карта" })]],
    async (v, f) => {
      await api("/api/ps/orders", { method: "POST", body: { sku: v.sku, discount: psNum(v.discount) || 0, chat: v.chat || null, shop: v.shop,
        client: v.client || null, paid: !!v.paid, channel: v.channel || null } });
      f.reset(); toast("Заказ добавлен"); reload();
    }, "Добавить заказ");
  const btn = (label, fn) => h("button", { class: "btn small", onclick: fn }, label);
  const run = async (path, body, okText) => { try { const r = await api(path, { method: "POST", body }); if (r.texts) psTexts(r, okText); else toast(okText); reload(); } catch (e) { alert(e.message); } };
  const issueBody = (o) => ({ send: !!o.chat_id && confirm("Отправить клиенту данные и инструкцию в чат Avito? «Отмена» — только показать тексты для копирования.") });
  const acts = (o) => h("td", { class: "act" },
    o.status === "created" ? [btn("Оплачен", () => run(`/api/ps/orders/${o.id}/pay`, {}, "Оплата отмечена")),
      btn("Отменить", () => confirm(`Отменить заказ №${o.id}?`) && run(`/api/ps/orders/${o.id}/cancel`, {}, "Отменён"))] : "",
    o.status === "paid" ? btn("Выдать", () => run(`/api/ps/orders/${o.id}/issue`, issueBody(o), "Выдано")) : "",
    ["issued", "part_refunded"].includes(o.status) ? btn("Замена", () => {
      const extra = prompt("Замена: во сколько обошлась (₽), если докупали; 0 — бесплатно для учёта", "0"); if (extra == null) return;
      run(`/api/ps/orders/${o.id}/replace`, { ...issueBody(o), extra_cost: psNum(extra) || 0 }, "Замена выдана");
    }) : "",
    ["paid", "issued", "part_refunded"].includes(o.status) ? btn("Возврат", () => {
      const amount = prompt(`Сколько вернули клиенту по заказу №${o.id}, ₽`, String(+o.amount)); if (!amount) return;
      run(`/api/ps/orders/${o.id}/refund`, { amount: psNum(amount), free_place: confirm("Освободить место на учётке (клиент больше не пользуется)?") }, "Возврат внесён");
    }) : "");
  const deficit = (o) => o.deficit && (o.deficit.plus || o.deficit.ea) ? h("span", { class: "badge bad", title: "подписка на учётке кончится раньше срока клиента — продлить" },
    `не хватает ${Math.max(o.deficit.plus || 0, o.deficit.ea || 0)} дн`) : "";
  const table = d.orders.length ? flatTable({ id: "ps-orders", items: d.orders,
    columns: [["№", (o) => o.id], ["Когда", (o) => Date.parse(o.created_at)], ["Клиент", (o) => o.client || ""], ["Позиция", (o) => o.sku], ["Сумма", (o) => +o.amount],
      ["Статус", (o) => Object.keys(PS_STATUS).indexOf(o.status)], ["Место", (o) => o.account_id || 0], ["До", (o) => o.until ? Date.parse(o.until) : 0], ["", null]]
      .map(([label, val], i) => ({ label, val, cls: i === 4 ? "r" : "" })),
    row: (o) => h("tr", {}, h("td", {}, `№${o.id}`), h("td", { title: full(o.created_at) }, when(o.created_at)),
      h("td", {}, o.client || "—", h("div", { class: "muted small" }, o.shop, o.chat_id ? [" · ", h("a", { href: `https://www.avito.ru/profile/messenger/channel/${encodeURIComponent(o.chat_id)}`, target: "_blank", rel: "noopener noreferrer" }, "чат")] : "")),
      h("td", {}, `${PS_TARIFF[o.tariff]}${o.ea ? " + EA" : ""} · ${o.console.toUpperCase()}`, h("div", { class: "muted small" }, o.sku)),
      h("td", { class: "r" }, rub(+o.amount), +o.discount ? h("div", { class: "muted small" }, `скидка ${rub(+o.discount)}`) : ""),
      h("td", {}, h("span", { class: "badge " + (o.status === "paid" ? "bad" : o.status === "created" ? "warn" : "") }, PS_STATUS[o.status])),
      h("td", {}, o.account_id ? `№${o.account_id} · место ${o.n}` : "—", o.issue_kind === "replacement" ? h("div", { class: "muted small" }, "замена") : ""),
      h("td", {}, psDay(o.until), " ", deficit(o)), acts(o)) })
    : h("div", { class: "empty" }, "Заказов PS ещё не было.");
  return h("div", {}, form, card("Заказы PS", table));
}

// данные учётки для Макса: по кнопке, с записью в журнал; ключ 2FA не показываем — только текущий код
async function psSecret(a) {
  let s; try { s = await api(`/api/ps/accounts/${a.id}/secret`); } catch (e) { return toast(e.message); }
  const dlg = h("dialog", { class: "card ps-dlg" });
  const copy = (t) => navigator.clipboard.writeText(t).then(() => toast("Скопировано"), () => toast("Не скопировалось — выделите вручную"));
  const row = (k, v) => h("tr", {}, h("td", { class: "muted" }, k), h("td", { class: "wrap" }, v || "—"),
    h("td", { class: "act" }, v ? h("button", { class: "btn small", type: "button", onclick: () => copy(v) }, "Копия") : ""));
  const code = h("b", {}, ""); const left = h("span", { class: "muted small" }, "");
  const show2fa = async () => {
    try { const r = await api(`/api/ps/accounts/${a.id}/2fa`); code.textContent = r.code; left.textContent = ` ещё ${r.left} с`; copy(r.code); }
    catch (e) { toast(e.message); }
  };
  dlg.append(h("h3", {}, `Учётка №${a.id}`),
    h("table", { class: "tbl ps-rep" }, h("tbody", {}, row("Логин", s.login), row("Пароль PSN", s.password), row("Пароль от почты", s.mail_password),
      row("Дата рождения", s.birthday), row(`Свободные коды (${s.codes.length}, выдано ${s.used})`, s.codes.join(" ")))),
    s.has_2fa ? h("div", { class: "form-row" }, h("button", { class: "btn", type: "button", onclick: show2fa }, "Код 2FA"), code, left) : h("div", { class: "card-hint" }, "Ключа 2FA нет."),
    h("button", { class: "btn", type: "button", onclick: () => { dlg.close(); dlg.remove(); } }, "Закрыть"));
  document.body.append(dlg); dlg.showModal();
}

function psTexts(r, title) {
  const dlg = h("dialog", { class: "card ps-dlg" });
  const df = r.deficit && (r.deficit.plus || r.deficit.ea);
  dlg.append(h("h3", {}, `${title}: учётка №${r.place.account_id}, место ${r.place.n}${r.place.kind === "extra" ? " (доп)" : ""}, до ${psDay(r.place.until)}`),
    r.sent ? h("div", { class: "card-hint" }, "Отправлено клиенту в чат Avito.") : h("div", { class: "card-hint" }, "Скопируйте клиенту по порядку."),
    df ? h("div", { class: "err" }, `Подписки на учётке не хватает до срока клиента: PS Plus ${r.deficit.plus || 0} дн${r.deficit.ea != null ? `, EA Play ${r.deficit.ea} дн` : ""} — продлите учётку.`) : "",
    ...r.texts.map((t) => h("div", { class: "ps-text" }, h("pre", {}, t), h("button", { class: "btn small", type: "button", onclick: () => navigator.clipboard.writeText(t).then(() => toast("Скопировано"), () => toast("Не скопировалось — выделите вручную")) }, "Скопировать"))),
    h("button", { class: "btn", type: "button", onclick: () => { dlg.close(); dlg.remove(); } }, "Закрыть"));
  document.body.append(dlg); dlg.showModal();
}

// ---------- USDT ----------
function psWallet(d, reload) {
  const form = psForm("Пополнение USDT", "Сколько рублей списали и сколько USDT пришло (уже за вычетом комиссии обменника). Курс партии = рубли / USDT, комиссию второй раз не прибавляем.",
    [[psIn("Списали, ₽", { name: "rub", inputmode: "decimal", required: true }), psIn("Пришло, USDT", { name: "usdt", inputmode: "decimal", required: true }),
      psIn("Где", { name: "source", placeholder: "WhiteBird" }), psIn("Пометка", { name: "note" }, "grow")]],
    async (v, f) => {
      const r = await api("/api/ps/topups", { method: "POST", body: { rub: psNum(v.rub), usdt: psNum(v.usdt), source: v.source || null, note: v.note || null } });
      f.reset(); toast(`Курс партии ${Number(r.rate).toFixed(4)} ₽`); reload();
    }, "Внести");
  const list = card("Пополнения", h("div", { class: "empty" }, "Загрузка…"));
  api("/api/ps/topups").then((t) => list.replaceChildren(h("h3", {}, "Пополнения"), t.rows.length ? flatTable({ id: "ps-top", items: t.rows,
    columns: [["Когда", (x) => Date.parse(x.at)], ["Рубли", (x) => +x.rub], ["USDT", (x) => +x.usdt], ["Курс", (x) => +x.rate], ["Где", (x) => x.source || ""]].map(([label, val], i) => ({ label, val, cls: i && i < 4 ? "r" : "" })),
    row: (x) => h("tr", {}, h("td", {}, full(x.at)), h("td", { class: "r" }, rub(+x.rub, 2)), h("td", { class: "r" }, psUsdt(x.usdt)),
      h("td", { class: "r" }, Number(x.rate).toFixed(4)), h("td", {}, x.source || "", x.note ? h("div", { class: "muted small" }, x.note) : "")) })
    : h("div", { class: "empty" }, "Пополнений ещё не было."))).catch((e) => list.replaceChildren(h("div", { class: "empty" }, e.message)));
  return h("div", { class: "grid2" }, h("div", { class: "stack" }, form,
    card("Кошелёк", h("div", {}, `Остаток: ${psUsdt(d.wallet.usdt)}`), h("div", {}, `Во что обошёлся остаток: ${rub(+d.wallet.rub)}`),
      h("div", { class: "muted small" }, "Закупки списываются по среднему курсу остатка; курс фиксируется в каждой закупке. Остаток в минусе — закупки внесены раньше пополнений."))), list);
}

// ---------- прайс и тексты ----------
function psPrices(d, reload) {
  const row = (p) => {
    const price = h("input", { class: "cell-in", inputmode: "decimal", value: p.price_rub != null ? +p.price_rub : "" });
    const show = h("select", { class: "cell-in wide" }, Object.entries(PS_SHOW).map(([k, l]) => h("option", { value: k, selected: k === p.show }, l)));
    return h("tr", {}, h("td", {}, p.title, h("div", { class: "muted small" }, p.sku)), h("td", {}, price), h("td", {}, show),
      h("td", { class: "muted small", title: p.valid_from ? full(p.valid_from) : "" }, p.valid_from ? `с ${when(p.valid_from)}` : "нет цены"),
      h("td", { class: "act" }, h("button", { class: "btn small", onclick: async () => {
        try {
          if (psNum(price.value) !== +p.price_rub) await api("/api/ps/prices", { method: "POST", body: { sku: p.sku, price_rub: psNum(price.value) } });
          if (show.value !== p.show) await api(`/api/ps/skus/${encodeURIComponent(p.sku)}/show`, { method: "POST", body: { show: show.value } });
          toast("Сохранено"); reload();
        } catch (e) { alert(e.message); }
      } }, "Сохранить")));
  };
  const prices = card("Прайс PS Plus (Украина, П3, 12 мес)", h("div", { class: "card-hint" }, "Новая цена действует только для новых заказов; проведённые хранят свою. «Показ» — как бот будет предлагать: основной (Deluxe и Deluxe + EA), альтернатива, по запросу (Extra — если хотят дешевле)."),
    flatTable({ id: "ps:prices", cls: "ps-rep", items: d.prices, row, columns: [
      { label: "Позиция", val: (p) => p.title }, { label: "Цена, ₽", val: (p) => +p.price_rub || 0, cls: "r" },
      { label: "Показ", val: (p) => Object.keys(PS_SHOW).indexOf(p.show) }, { label: "Действует", val: (p) => p.valid_from || "" },
      { label: "" }] }));
  const NAMES = { creds: "Данные клиенту ({title} {until} {login} {password} {code})", instr_ps4: "Инструкция PS4", instr_ps5: "Инструкция PS5", rules: "Правила для клиента" };
  const tpls = Object.keys(NAMES).map((code) => {
    const ta = h("textarea", { class: "cell-in wide", rows: code === "creds" ? 6 : 14 }, d.templates[code] || "");
    return h("div", { class: "card" }, h("h3", {}, NAMES[code]), ta, h("button", { class: "btn small", onclick: async () => {
      try { await api(`/api/ps/templates/${code}`, { method: "PUT", body: { text: ta.value } }); toast("Текст сохранён"); } catch (e) { alert(e.message); }
    } }, "Сохранить"));
  });
  return h("div", {}, prices, h("div", { class: "grid2" }, ...tpls));
}

// ---------- «Расходы» PS: прайс поставщика (USDT) и кошелёк ----------
const PS_SUP_ITEMS = [["essential", "PS Plus Essential"], ["extra", "PS Plus Extra"], ["deluxe", "PS Plus Deluxe"], ["ea", "EA Play"]];
const PS_SUP_TERMS = ["1", "3", "12"];

function psSupplierEditor(sup, reload) {
  const v = JSON.parse(JSON.stringify(sup || { account: null, regions: {} }));
  const items = [];
  Object.keys(v.regions || {}).sort().forEach((reg) => PS_SUP_ITEMS.forEach(([k, label]) => items.push({ reg, k, label })));
  const cell = (obj, key) => h("input", { class: "cell-in", inputmode: "decimal", value: obj[key] ?? "", oninput: (e) => {
    const x = psNum(e.target.value); if (x == null) delete obj[key]; else obj[key] = x;
  } });
  const table = items.length ? flatTable({ id: "ps:sup", cls: "ps-rep", items,
    columns: [{ label: "Регион", val: (r) => r.reg }, { label: "Что", val: (r) => r.label },
      ...PS_SUP_TERMS.map((t) => ({ label: `${t} мес`, val: (r) => +(v.regions[r.reg][r.k] || {})[t] || 0, cls: "r" }))],
    row: (r) => {
      const obj = (v.regions[r.reg][r.k] = v.regions[r.reg][r.k] || {});
      return h("tr", {}, h("td", {}, r.reg), h("td", {}, r.label), ...PS_SUP_TERMS.map((t) => h("td", { class: "r" }, cell(obj, t))));
    } }) : h("div", { class: "empty" }, "Прайса поставщика нет.");
  const fees = Object.keys(v.regions || {}).sort().map((reg) => psIn(`Повышение тарифа, ${reg}: сверху, USDT`, { inputmode: "decimal", value: v.regions[reg].upgrade_fee ?? "",
    oninput: (e) => { v.regions[reg].upgrade_fee = psNum(e.target.value); } }));
  const err = h("div", { class: "err", hidden: true });
  const save = h("button", { class: "btn primary", onclick: async () => {
    err.hidden = true;
    try { await api("/api/ps/settings/supplier", { method: "PUT", body: { value: v } }); toast("Прайс поставщика сохранён"); reload(); }
    catch (e) { err.textContent = e.message; err.hidden = false; }
  } }, "Сохранить прайс");
  return card("Сколько стоит купить (прайс поставщика, USDT)",
    h("div", { class: "card-hint" }, "Подсказки в форме закупки и расчёт «Нужно на продление» в «Заменах». В расходы идёт то, что внесли закупкой по факту, по курсу кошелька."),
    h("div", { class: "form-row" }, psIn("Учётка под подписку, USDT", { inputmode: "decimal", value: v.account ?? "", oninput: (e) => { v.account = psNum(e.target.value); } }), ...fees),
    table, err, h("div", { class: "form-row" }, save));
}
