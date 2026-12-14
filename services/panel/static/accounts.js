// Учётки — та же таблица, что в NocoDB: правка прямо в ячейке, расчётные колонки считает база.
"use strict";

const TERMS = Array.from({ length: 12 }, (_, i) => String(i + 1));
const BASIS = ["", "продажа", "замена", "без оплаты"];   // основание места (06.12): пусто — продажа
const OLD_BASIS = "диман";   // 14.12: только у старых мест (Димана больше не подключаем), новым не ставим
// колонка → заголовок, тип правки (нет — только чтение), группа шапки
const ACC_COLS = [
  ["id", "№", null, ""],
  ["email", "Почта", "text", ""], ["password", "Пароль", "text", ""], ["recovery_email", "Резервная", "text", ""],
  ["term", "Срок", "term", ""], ["activated", "Активирована", "date", ""], ["until", "До", null, ""],
  ["platform", "Платформа", "platform", ""], ["free_slots", "Свободно", null, ""],
  ["slot1_client", "Клиент", "text", "Основа"], ["slot1_from", "С", "date", "Основа"], ["slot1_months", "Мес", "int", "Основа"],
  ["slot1_until", "До", null, "Основа"], ["slot1_chat", "Чат", "chat", "Основа"], ["slot1_basis", "Основание", "basis", "Основа"],
  ["slot2_client", "Клиент", "text", "Доп"], ["slot2_from", "С", "date", "Доп"], ["slot2_months", "Мес", "int", "Доп"],
  ["slot2_until", "До", null, "Доп"], ["slot2_chat", "Чат", "chat", "Доп"], ["slot2_basis", "Основание", "basis", "Доп"],
  ["slot3_client", "Клиент", "text", "ПК"], ["slot3_from", "С", "date", "ПК"], ["slot3_months", "Мес", "int", "ПК"],
  ["slot3_until", "До", null, "ПК"], ["slot3_basis", "Основание", "basis", "ПК"],
  ["written_off", "Списана", "bool", ""], ["note", "Заметка", "text", ""],
];
const ACC = { view: loadPref("panel-acc", { view: "active" }).view, q: "", rows: [], more: false, timer: null };

function accountsView(rest) {
  if (rest && rest[0]) ACC.q = decodeURIComponent(rest[0]);
  const page = h("div", { class: "page wide acc-page" });
  const tabs = h("div", { class: "seg" });
  const search = h("input", { type: "search", placeholder: "№, почта, клиент, чат…", value: ACC.q, autocomplete: "off",
    oninput: (e) => { ACC.q = e.target.value; clearTimeout(ACC.timer); ACC.timer = setTimeout(() => load(), 250); } });
  const add = h("button", { class: "btn primary", onclick: () => form.hidden = !form.hidden }, "+ Учётка");
  const form = newAccountForm(() => { form.hidden = true; load(); });
  form.hidden = true;
  const wrap = h("div", { class: "grid-wrap" });
  const more = h("button", { class: "btn", hidden: true, onclick: () => load(true) }, "Показать ещё");
  page.append(h("div", { class: "page-head" }, h("h1", {}, "Учётки"),
      h("span", { class: "muted small" }, "Правка — щелчок по ячейке, Enter — сохранить, Esc — отмена. Срок, «до» и «Свободно» база считает сама.")),
    h("div", { class: "filters" }, tabs, h("label", { class: "search" }, svgSearch(), search), add), form, wrap, more);

  async function load(append) {
    savePref("panel-acc", { view: ACC.view });
    let data;
    const st = SORTS.acc, sort = st && st.key ? `&sort=${st.key}&dir=${st.dir > 0 ? "asc" : "desc"}` : "";
    try { data = await api(`/api/accounts?view=${ACC.view}&q=${encodeURIComponent(ACC.q)}&offset=${append ? ACC.rows.length : 0}${sort}`); }
    catch (e) { wrap.replaceChildren(h("div", { class: "empty" }, e.message)); return; }
    ACC.rows = append ? ACC.rows.concat(data.rows) : data.rows;
    ACC.more = data.more;
    tabs.replaceChildren(...[["active", "Действующие"], ["free", "Есть место"], ["all", "Все"]].map(([v, l]) =>
      h("button", { class: v === ACC.view ? "on" : "", onclick: () => { ACC.view = v; load(); } }, l, h("span", { class: "cnt" }, num(data.counts[v])))));
    wrap.replaceChildren(accTable(ACC.rows, () => load()));
    more.hidden = !data.more;
  }
  load();
  return page;
}

// сортирует база, а не страница: строк больше, чем загружено (по 300)
const ACC_DESC = new Set(["id", "free_slots", "written_off"]);
function accTable(rows, reload) {
  if (!rows.length) return h("div", { class: "empty" }, "Ничего не нашлось");
  const groups = [];
  ACC_COLS.forEach(([, , , g]) => { const last = groups[groups.length - 1]; if (last && last.g === g) last.n++; else groups.push({ g, n: 1 }); });
  const head = sortHead("acc", [...ACC_COLS.map(([k, l]) => ({ label: l, key: k, val: (r) => r[k], cls: k === "id" ? "sticky" : "" })), { label: "" }],
    (c) => ACC_DESC.has(c.key) ? -1 : 1, reload);
  const table = h("table", { class: "sheet" },
    h("thead", {},
      h("tr", { class: "grp" }, groups.map((x) => h("th", { colspan: x.n, class: x.g ? "g" : "" }, x.g)), h("th", {})),
      head.tr),
    h("tbody", {}, rows.map(accRow)));
  return table;
}

function accRow(r) {
  const tr = h("tr", { class: r.written_off ? "off" : r.status === "free" ? "free" : "" });
  tr.dataset.id = r.id;
  ACC_COLS.forEach(([k, , type]) => tr.append(accCell(r, k, type)));
  tr.append(h("td", { class: "act" }, h("a", { href: `#/mail/${r.id}`, title: "Почта учётки", class: "ghost" }, "✉")));
  return tr;
}

function show(r, k) {
  const v = r[k];
  if (v == null || v === "") return "";
  if (k === "written_off") return v ? "✓" : "";
  if (/(_from|_until|^activated|^until)$/.test(k)) { const [y, m, d] = String(v).split("-"); return `${d}.${m}.${y.slice(2)}`; }
  return String(v);
}

// в таблице бывает и номер чата, и полная ссылка (её вставляют руками и пишет бот) — берём из неё номер
function chatUrl(v) {
  const m = /u2[a-z]-[A-Za-z0-9_~-]+/.exec(v || "");
  return m ? `https://www.avito.ru/profile/messenger/channel/${m[0]}` : null;
}

function accCell(r, k, type) {
  const td = h("td", { class: (type ? "ed " : "ro ") + (k === "id" ? "sticky num" : "") + (k === "password" ? " mono" : "") });
  const chat = k.endsWith("_chat") && chatUrl(r[k]);
  if (chat) {
    td.append(h("a", { href: chat, target: "_blank", rel: "noopener noreferrer", onclick: (e) => e.stopPropagation() }, "чат"));
  } else td.textContent = show(r, k);
  if (k === "id") td.title = "Скопировать №";
  if (!type) return td;
  if (type === "bool") {
    td.classList.add("chk");
    td.onclick = () => save(r, k, !r[k], td);
    return td;
  }
  td.tabIndex = 0;
  td.onclick = () => edit(r, k, type, td);
  td.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); edit(r, k, type, td); } };
  return td;
}

function edit(r, k, type, td) {
  if (td.querySelector("input,select")) return;
  let el;
  if (type === "term" || type === "platform" || type === "basis") {
    const opts = type === "term" ? TERMS : type === "basis" ? (r[k] === OLD_BASIS ? [...BASIS, OLD_BASIS] : BASIS) : ["консоль", "пк"];
    el = h("select", {}, opts.map((v) => h("option", { value: v, selected: String(r[k] ?? "") === v }, v || "—")));
  } else {
    el = h("input", { type: type === "date" ? "date" : type === "int" ? "number" : "text", value: r[k] ?? "", min: type === "int" ? 1 : null });
  }
  const before = r[k] ?? "";
  let done = false;
  const finish = async (commit, move) => {
    if (done) return; done = true;
    const v = el.value;
    if (commit && String(v) !== String(before)) await save(r, k, v, td);
    else td.replaceWith(accCell(r, k, type));
    if (move) {
      const row = $(`tr[data-id="${r.id}"]`);
      const cells = row ? [...row.querySelectorAll("td.ed:not(.chk)")] : [];
      const i = ACC_COLS.filter(([, , t]) => t && t !== "bool").findIndex(([c]) => c === k);
      const next = cells[i + (move > 0 ? 1 : -1)];
      if (next) next.click();
    }
  };
  el.onkeydown = (e) => {
    if (e.key === "Enter") { e.preventDefault(); finish(true); }
    else if (e.key === "Escape") { e.preventDefault(); finish(false); }
    else if (e.key === "Tab") { e.preventDefault(); finish(true, e.shiftKey ? -1 : 1); }
  };
  el.onblur = () => finish(true);
  if (type === "term" || type === "platform" || type === "basis") el.onchange = () => finish(true);
  td.replaceChildren(el);
  td.classList.add("editing");
  el.focus();
  if (el.select) el.select();
}

async function save(r, k, value, td) {
  td.classList.add("saving");
  try {
    const fresh = await api(`/api/accounts/${r.id}`, { method: "PATCH", body: { field: k, value: value === "" ? null : value } });
    Object.assign(r, fresh);
    const tr = $(`tr[data-id="${r.id}"]`);
    if (tr) tr.replaceWith(accRow(r));
    toast("Сохранено");
  } catch (e) {
    toast(e.message);
    const tr = $(`tr[data-id="${r.id}"]`);
    if (tr) tr.replaceWith(accRow(r));
  }
}

function newAccountForm(done) {
  const err = h("div", { class: "err", hidden: true });
  const f = h("form", { class: "card new-acc", autocomplete: "off" },
    h("h3", {}, "Новая учётка"),
    h("div", { class: "form-row" },
      h("label", {}, "Почта (логин)", h("input", { name: "email", required: true })),
      h("label", {}, "Пароль", h("input", { name: "password", required: true })),
      h("label", {}, "Резервная почта", h("input", { name: "recovery_email", placeholder: "пусто — acc<№>@" + (ME ? ME.mail_domain : "") })),
      h("label", {}, "Срок, мес", h("select", { name: "term" }, TERMS.map((v) => h("option", { value: v, selected: v === "2" }, v)))),
      h("label", {}, "Платформа", h("select", { name: "platform" }, h("option", { value: "консоль" }, "консоль"), h("option", { value: "пк" }, "пк"))),
      h("label", { class: "grow" }, "Заметка", h("input", { name: "note" }))),
    err,
    h("div", { class: "form-row" }, h("button", { class: "btn primary", type: "submit" }, "Добавить"),
      h("span", { class: "muted small" }, "Резервную почту можно не заполнять — кабинет сам поставит адрес acc<номер>@ для кодов.")));
  f.onsubmit = async (e) => {
    e.preventDefault();
    err.hidden = true;
    const v = Object.fromEntries(new FormData(f));
    try {
      const r = await api("/api/accounts", { method: "POST", body: { ...v, term: +v.term } });
      f.reset();
      toast(`Учётка № ${r.id} добавлена${r.recovery_email ? ", резервная " + r.recovery_email : ""}`);
      done();
    } catch (x) { err.textContent = x.message; err.hidden = false; }
  };
  return f;
}
