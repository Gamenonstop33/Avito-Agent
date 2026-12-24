// Замены (06.12): долг клиентам, кому нужна замена, сколько денег на закупку, кнопка «Выдать замену».
"use strict";

const REPL = loadPref("panel-repl", { state: "due" });
const REPL_FILTERS = [["due", "Нужна сейчас"], ["month", "За 30 дней"], ["all", "Все с долгом"]];
const SLOT_NAME = { 1: "основа", 2: "доп" };
const slotName = (n) => PLAT === "ps" ? `место ${n}` : SLOT_NAME[n] || n;   // у PS на учётке 4 места
const STATE_SHORT = { overdue: "нужна сейчас", week: "≤ 7 дней", month: "8–30 дней", later: "позже" };

function replView() {
  const page = h("div", { class: "page wide" });
  const body = h("div", {}, h("div", { class: "empty" }, "Считаю…"));
  page.append(h("div", { class: "page-head" }, h("h1", {}, "Замены"), h("span", { class: "dates" }, "долг клиентам и кому пора менять учётку")), body);
  async function load() {
    let d;
    try { d = await api("/api/replacements"); } catch (e) { body.replaceChildren(h("div", { class: "empty" }, e.message)); return; }
    renderRepl(body, d, load);
  }
  load();
  return page;
}

function replTile(label, hint, value, extra, cls) {
  return h("div", { class: "tile" }, h("div", { class: "tl" }, label), h("div", { class: "th2 muted" }, hint),
    h("div", { class: "tpair" }, h("div", {}, h("div", { class: "tv " + (cls || "") }, value))), h("div", { class: "tc" }),
    h("div", { class: "tx muted" }, extra || ""));
}

function renderRepl(body, d, reload) {
  const s = d.summary;
  const tiles = h("div", { class: "tiles dash-tiles repl-tiles" },
    replTile("Долг клиентам", "оплаченные месяцы, которые ещё не выдали: все клиенты", rub(s.amount),
      `${num(s.months)} мес у ${num(s.clients)} клиентов`),
    PLAT === "ps" ? replTile("Нужно на продление за 30 дней", "продлить подписку на учётках, где она кончится в ближайшие 30 дней раньше срока клиента", rub(s.buy30),
      `${num(s.buy30_n)} мест · по прайсу поставщика в USDT и курсу кошелька` + (s.unpriced ? ` · без цены: ${num(s.unpriced)}` : ""))
    : replTile("Нужно на замены за 30 дней", "закупка учёток на остаток срока тем, у кого учётка кончится в ближайшие 30 дней", rub(s.buy30),
      `${num(s.buy30_n)} мест · по закупочному прайсу, половина учётки на место`),
    replTile("Нужна замена сейчас", PLAT === "ps" ? "подписка на учётке кончилась или учётку списали, а клиенту положено дольше" : "учётка уже кончилась или сгорела, а клиента не пересадили", `${num(s.overdue)} мест`, "", s.overdue ? "bad" : "good"),
    replTile("Кончится за 7 дней", "менять на этой неделе — закупите заранее", `${num(s.week)} мест`, `ещё ${num(s.month)} — за 8–30 дней`));

  const filt = h("div", { class: "seg" }, REPL_FILTERS.map(([v, l]) => h("button", { class: v === REPL.state ? "on" : "", onclick: () => {
    REPL.state = v; savePref("panel-repl", REPL); renderRepl(body, d, reload);
  } }, l)));
  const pick = (r) => REPL.state === "all" || (REPL.state === "due" ? ["overdue", "week"].includes(r.state) : r.state !== "later");
  const rows = d.rows.filter(pick);
  const fmtD = (x) => x ? fmtDay(x) : "—";
  const giveBtn = (r) => h("button", { class: "btn small primary", onclick: async (e) => {
    let chat = null;
    if (!r.chat_id && PLAT !== "ps") {   // PS без чата — кабинет отдаст тексты для копирования
      chat = prompt(`У места нет чата клиента «${r.client}». Вставьте ссылку на чат Avito:`);
      if (!chat) return;
    }
    if (!confirm(`Выдать замену: ${r.client} (учётка №${r.id}, ${slotName(r.n)}) — на остаток до ${fmtD(r.u)}? ${PLAT === "ps" ? "Кабинет подберёт учётку с подпиской на этот срок и отправит клиенту данные, если есть чат." : "Бот подберёт учётку и отправит клиенту данные."}`)) return;
    e.target.disabled = true;
    try {
      const res = await api("/api/replacements", { method: "POST", body: { account_id: r.id, slot: r.n, chat } });
      alert(res.lines.join("\n\n")); reload();
    } catch (x) { e.target.disabled = false; alert(x.message); }
  } }, "Выдать замену");
  const ORDER = ["overdue", "week", "month", "later"];
  const table = rows.length ? flatTable({ id: "repl", cls: "repl-tbl", items: rows,
    columns: [["Когда", (r) => ORDER.indexOf(r.state) * 1e6 + Date.parse(r.aend) / 864e5], ["Клиент", (r) => r.client],
      ["Клиенту до", (r) => Date.parse(r.u)], ["Должны", (r) => r.debt], ["Купить сейчас", (r) => r.buy],
      ["Чат", (r) => r.chat_id ? r.shop || "чат" : ""], ["", null]].map(([label, val], i) => ({ label, val, cls: i === 3 || i === 4 ? "r" : "" })),
    row: (r) => h("tr", {},
      h("td", {}, h("span", { class: "badge " + (r.state === "overdue" ? "bad" : r.state === "week" ? "warn" : ""), title: d.states[r.state] || "" }, STATE_SHORT[r.state] || r.state),
        h("div", { class: "muted small" }, (r.burned ? "сгорела " : "учётка до ") + fmtD(r.aend))),
      h("td", {}, r.client, h("div", { class: "muted small" }, `№${r.id} · ${slotName(r.n)}` + (r.basis ? ` · ${r.basis}` : ""))),
      h("td", {}, fmtD(r.u)),
      h("td", { class: "r" }, h("b", {}, rub(r.debt)), h("div", { class: "muted small" }, `${(r.owed || 0).toLocaleString("ru-RU", { maximumFractionDigits: 1 })} мес`)),
      h("td", { class: "r" }, rub(r.buy), h("div", { class: "muted small" }, PLAT === "ps" ? `подписка ${r.term} мес` : `учётка ${r.term} мес`)),
      h("td", {}, r.chat_id ? h("a", { href: `https://www.avito.ru/profile/messenger/channel/${encodeURIComponent(r.chat_id)}`, target: "_blank", rel: "noopener noreferrer" }, r.shop || "чат") : h("span", { class: "muted small" }, "нет ссылки")),
      h("td", { class: "act" }, ["overdue", "week", "month"].includes(r.state) ? giveBtn(r) : "")) })
    : h("div", { class: "empty" }, REPL.state === "due" ? "Сейчас менять никого не нужно 👍" : "Нет мест в этом списке");
  const done = d.done.length ? card("Последние замены", flatTable({ id: "repl-done", items: d.done,
    columns: [["Когда", (x) => Date.parse(x.at)], ["Клиент", (x) => x.client], ["С учётки", (x) => x.old_account], ["На учётку", (x) => x.new_account],
      ["Клиенту до", (x) => Date.parse(x.until)], ["Магазин", (x) => x.shop], ["Кто", (x) => x.who]].map(([label, val]) => ({ label, val })),
    row: (x) => h("tr", {}, h("td", {}, full(x.at)), h("td", {}, x.client), h("td", {}, `№${x.old_account}/${slotName(x.old_slot)}`),
      h("td", {}, `№${x.new_account} · ${x.months} мес`), h("td", {}, fmtD(x.until)), h("td", {}, x.shop || ""), h("td", { class: "muted" }, x.who || "")) })) : "";
  const note = PLAT === "ps" ? h("div", { class: "foot-note muted" },
    "Место — клиент на учётке PS. Долг — сколько клиенту положено сверх того, до какого дня на его учётке оплачены PS Plus нужного тарифа (и EA Play, если брал), по цене месяца его заказа. ",
    "Закрыть можно продлением подписки на той же учётке (закупка в «Учётках») или заменой: «Выдать замену» освобождает место и выдаёт другое, где подписки хватает до срока клиента.")
    : h("div", { class: "foot-note muted" },
    "Место — клиент на консольной учётке (основа или доп). Долг — сколько месяцев клиенту ещё положено сверх срока его учётки, по цене месяца места на учётке, которой остаток закроют (2, 4, 6 или 10 мес — самая длинная, не длиннее остатка). ",
    `Учётки, кончившиеся до ${fmtDay(s.cutoff)} без видимой замены (${num(s.legacy)} мест), считаем заменёнными. `,
    "«Выдать замену»: бот берёт свободную учётку того же места на остаток срока, вписывает клиента с прежним сроком «до» и основанием «замена», клиенту отправляет логин, пароль и инструкцию.");
  body.replaceChildren(h("div", { class: "tiles-box" }, tiles), card("Кому нужна замена", h("div", { class: "filters" }, filt), table), done, note);
}
