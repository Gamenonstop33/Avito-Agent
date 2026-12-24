// PlayStation. «Учётки» PS — та же таблица, что «Учётки» Xbox (24.12, Леонид: «то же самое, как в хбокс, только с небольшими
// правками»; «если макс продаст вручную, заполнит таблицу сам»): правка в ячейке, вкладки и поиск как у Xbox. Отличия:
// места 2 PS4 + 2 PS5 вместо основы/допа/ПК, тариф и EA, резервные коды (у места — выданный код), пароль почты, дата
// рождения и код 2FA — по кнопке 🔑 (вместо почты Xbox). Заказов и прайса в «Учётках» нет: бот выдаёт сам.
// Дашборд, реклама, аналитик, замены, карточки и расходы PS — экраны Xbox на данных PS (app.js, PLAT); здесь же блоки
// «Расходов» PS: прайс поставщика в USDT и курс USDT.
"use strict";

const PS_TARIFF = { deluxe: "Deluxe", extra: "Extra", essential: "Essential" };
const PS_TERMS = ["1", "3", "12"];
const PS_BASIS = ["", "замена", "без оплаты"];
const PS_SLOTS = [[1, "PS4 · 1"], [2, "PS4 · 2"], [3, "PS5 · 1"], [4, "PS5 · 2"]];
const PS_COLS = [
  ["id", "№", null, ""],
  ["login", "Почта", "text", ""], ["password", "Пароль", "text", ""],
  ["tariff", "Тариф", "tariff", ""], ["ea", "EA", "bool", ""],
  ["term", "Срок", "term", ""], ["activated", "Активирована", "date", ""], ["until", "До", null, ""],
  ["free_slots", "Свободно", null, ""], ["codes_left", "Коды", null, ""],
  ...PS_SLOTS.flatMap(([n, g]) => [[`s${n}_client`, "Клиент", "text", g], [`s${n}_from`, "С", "date", g], [`s${n}_months`, "Мес", "int", g],
    [`s${n}_until`, "До", null, g], [`s${n}_chat`, "Чат", "chat", g], [`s${n}_basis`, "Основание", "basis", g], [`s${n}_code`, "Код", null, g]]),
  ["written_off", "Списана", "bool", ""], ["note", "Заметка", "text", ""],
];
const PSA = { view: loadPref("panel-ps-acc", { view: "active" }).view, q: "", rows: [], timer: null };

function psView() {
  const page = h("div", { class: "page wide acc-page" });
  const tabs = h("div", { class: "seg" });
  const search = h("input", { type: "search", placeholder: "№, почта, клиент, чат…", value: PSA.q, autocomplete: "off",
    oninput: (e) => { PSA.q = e.target.value; clearTimeout(PSA.timer); PSA.timer = setTimeout(() => load(), 250); } });
  const add = h("button", { class: "btn primary", onclick: () => form.hidden = !form.hidden }, "+ Учётка");
  const form = psNewAccountForm(() => { form.hidden = true; load(); });
  form.hidden = true;
  const wrap = h("div", { class: "grid-wrap" });
  page.append(h("div", { class: "page-head" }, h("h1", {}, "Учётки"),
      h("span", { class: "muted small" }, "Правка — щелчок по ячейке, Enter — сохранить, Esc — отмена. «До», «Свободно» и коды кабинет считает сам.")),
    h("div", { class: "filters" }, tabs, h("label", { class: "search" }, svgSearch(), search), add), form, wrap);

  async function load() {
    savePref("panel-ps-acc", { view: PSA.view });
    let data;
    const st = SORTS.psacc, sort = st && st.key ? `&sort=${st.key}&dir=${st.dir > 0 ? "asc" : "desc"}` : "";
    try { data = await api(`/api/ps/sheet?view=${PSA.view}&q=${encodeURIComponent(PSA.q)}${sort}`); }
    catch (e) { wrap.replaceChildren(h("div", { class: "empty" }, e.message)); return; }
    PSA.rows = data.rows;
    tabs.replaceChildren(...[["active", "Действующие"], ["free", "Есть место"], ["all", "Все"]].map(([v, l]) =>
      h("button", { class: v === PSA.view ? "on" : "", onclick: () => { PSA.view = v; load(); } }, l, h("span", { class: "cnt" }, num(data.counts[v])))));
    wrap.replaceChildren(psTable(PSA.rows, () => load()));
  }
  load();
  return page;
}

const PS_DESC = new Set(["id", "free_slots", "codes_left", "written_off"]);
function psTable(rows, reload) {
  if (!rows.length) return h("div", { class: "empty" }, PSA.q ? "Ничего не нашлось" : "Учёток PS пока нет — добавьте кнопкой «+ Учётка».");
  const groups = [];
  PS_COLS.forEach(([, , , g]) => { const last = groups[groups.length - 1]; if (last && last.g === g) last.n++; else groups.push({ g, n: 1 }); });
  const head = sortHead("psacc", [...PS_COLS.map(([k, l]) => ({ label: l, key: k, val: (r) => r[k], cls: k === "id" ? "sticky" : "" })), { label: "" }],
    (c) => PS_DESC.has(c.key) ? -1 : 1, reload);
  return h("table", { class: "sheet" },
    h("thead", {},
      h("tr", { class: "grp" }, groups.map((x) => h("th", { colspan: x.n, class: x.g ? "g" : "" }, x.g)), h("th", {})),
      head.tr),
    h("tbody", {}, rows.map(psRow)));
}

function psRow(r) {
  const tr = h("tr", { class: r.written_off ? "off" : r.status === "free" ? "free" : "" });
  tr.dataset.id = r.id;
  PS_COLS.forEach(([k, , type]) => tr.append(psCell(r, k, type)));
  tr.append(h("td", { class: "act" }, h("button", { class: "ghost", title: "Пароль почты, дата рождения, код 2FA, резервные коды", onclick: () => psSecret(r) }, "🔑")));
  return tr;
}

function psShow(r, k) {
  const v = r[k];
  if (v == null || v === "") return "";
  if (k === "written_off" || k === "ea") return v ? "✓" : "";
  if (k === "tariff") return PS_TARIFF[v] || v;
  if (/(_from|_until|^activated|^until)$/.test(k)) { const [y, m, d] = String(v).split("-"); return `${d}.${m}.${y.slice(2)}`; }
  return String(v);
}

function psCell(r, k, type) {
  const slot = /^s(\d)_/.exec(k), none = slot && !r[`s${slot[1]}_console`];   // такого места на учётке нет
  const td = h("td", { class: (type && !none ? "ed " : "ro ") + (k === "id" ? "sticky num" : "") + (k === "password" || k.endsWith("_code") ? " mono" : "") });
  td.dataset.k = k;
  const chat = k.endsWith("_chat") && chatUrl(r[k]);
  if (chat) td.append(h("a", { href: chat, target: "_blank", rel: "noopener noreferrer", onclick: (e) => e.stopPropagation() }, "чат"));
  else td.textContent = psShow(r, k);
  if (!type || none) return td;
  if (type === "bool") {
    td.classList.add("chk");
    td.onclick = () => psSave(r, k, !r[k], td);
    return td;
  }
  td.tabIndex = 0;
  td.onclick = () => psEdit(r, k, type, td);
  td.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); psEdit(r, k, type, td); } };
  return td;
}

function psEdit(r, k, type, td) {
  if (td.querySelector("input,select")) return;
  let el;
  if (type === "term" || type === "basis" || type === "tariff") {
    const opts = type === "term" ? PS_TERMS.map((v) => [v, v]) : type === "basis" ? PS_BASIS.map((v) => [v, v || "—"])
      : ["deluxe", "extra", "essential"].map((v) => [v, PS_TARIFF[v]]);
    el = h("select", {}, opts.map(([v, l]) => h("option", { value: v, selected: String(r[k] ?? "") === v }, l)));
  } else {
    el = h("input", { type: type === "date" ? "date" : type === "int" ? "number" : "text", value: r[k] ?? "", min: type === "int" ? 1 : null });
  }
  const before = r[k] ?? "";
  let done = false;
  const finish = async (commit, move) => {
    if (done) return; done = true;
    const v = el.value;
    if (commit && String(v) !== String(before)) await psSave(r, k, v, td);
    else td.replaceWith(psCell(r, k, type));
    if (move) {
      const row = $(`tr[data-id="${r.id}"]`);
      const cells = row ? [...row.querySelectorAll("td.ed:not(.chk)")] : [];
      const i = cells.findIndex((c) => c.dataset.k === k);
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
  if (el.tagName === "SELECT") el.onchange = () => finish(true);
  td.replaceChildren(el);
  td.classList.add("editing");
  el.focus();
  if (el.select) el.select();
}

async function psSave(r, k, value, td) {
  td.classList.add("saving");
  try {
    const fresh = await api(`/api/ps/sheet/${r.id}`, { method: "PATCH", body: { field: k, value: value === "" ? null : value } });
    for (const key of Object.keys(r)) if (!(key in fresh)) delete r[key];   // стёрли клиента — колонок места больше нет
    Object.assign(r, fresh);
    toast("Сохранено");
  } catch (e) { toast(e.message); }
  const tr = $(`tr[data-id="${r.id}"]`);
  if (tr) tr.replaceWith(psRow(r));
}

// новая учётка: как у Xbox, плюс поля PS; сообщение поставщика можно вставить целиком — «Разобрать» заполнит поля.
// Закупка — сама: прайс поставщика из «Расходов» × курс USDT
function psNewAccountForm(done) {
  const err = h("div", { class: "err", hidden: true });
  const raw = h("textarea", { rows: 3, class: "cell-in wide", placeholder: "Deluxe 12m UA\nПочта - …\nПароль от PSN - …" });
  const f = h("form", { class: "card new-acc", autocomplete: "off" },
    h("h3", {}, "Новая учётка"),
    h("div", { class: "form-row" }, h("label", { class: "grow" }, "Сообщение поставщика (необязательно)", raw),
      h("button", { class: "btn small", type: "button", onclick: async () => {
        try {
          const p = await api("/api/ps/accounts/parse", { method: "POST", body: { text: raw.value } });
          for (const k of ["login", "password", "mail_password", "birthday", "totp", "tariff", "region"]) if (p[k] != null && f.elements[k]) f.elements[k].value = p[k];
          if (p.months != null) f.elements.term.value = PS_TERMS.includes(String(p.months)) ? String(p.months) : "12";
          if (p.ea != null) f.elements.ea.value = p.ea ? "1" : "";
          f.elements.codes.value = p.codes.join(" ");
          raw.value = "";
          toast(`Разобрано: кодов ${p.codes.length}${p.totp ? ", ключ 2FA" : ""} — проверьте и добавьте`);
        } catch (e) { toast(e.message); }
      } }, "Разобрать")),
    h("div", { class: "form-row" },
      h("label", {}, "Почта (логин)", h("input", { name: "login", required: true })),
      h("label", {}, "Пароль PSN", h("input", { name: "password", required: true })),
      h("label", {}, "Пароль от почты", h("input", { name: "mail_password" })),
      h("label", {}, "Дата рождения", h("input", { name: "birthday" })),
      h("label", {}, "Ключ 2FA", h("input", { name: "totp", placeholder: "base32" }))),
    h("div", { class: "form-row" },
      h("label", {}, "Регион", h("select", { name: "region" }, [["UA", "Украина"], ["TR", "Турция"]].map(([v, l]) => h("option", { value: v }, l)))),
      h("label", {}, "Тариф", h("select", { name: "tariff" }, ["deluxe", "extra"].map((t) => h("option", { value: t }, PS_TARIFF[t])))),
      h("label", {}, "EA Play", h("select", { name: "ea" }, h("option", { value: "" }, "нет"), h("option", { value: "1" }, "есть"))),
      h("label", {}, "Срок, мес", h("select", { name: "term" }, PS_TERMS.map((v) => h("option", { value: v, selected: v === "12" }, v)))),
      h("label", {}, "Активирована", h("input", { name: "starts_on", type: "date", value: iso(mskToday()) })),
      h("label", { class: "grow" }, "Заметка", h("input", { name: "note" }))),
    h("div", { class: "form-row" }, h("label", { class: "grow" }, "Резервные коды (через пробел)", h("input", { name: "codes" }))),
    err,
    h("div", { class: "form-row" }, h("button", { class: "btn primary", type: "submit" }, "Добавить"),
      h("span", { class: "muted small" }, "Места — 2 PS4 и 2 PS5. Закупка считается сама: прайс поставщика из «Расходов» × курс USDT.")));
  f.onsubmit = async (e) => {
    e.preventDefault();
    err.hidden = true;
    const v = Object.fromEntries(new FormData(f));
    try {
      const r = await api("/api/ps/accounts", { method: "POST", body: { login: v.login, password: v.password || null,
        mail_password: v.mail_password || null, birthday: v.birthday || null, totp: v.totp || null, region: v.region,
        tariff: v.tariff, ea: !!v.ea, months: +v.term, starts_on: v.starts_on || null, note: v.note || null, codes: [v.codes || ""] } });
      f.reset();
      toast(`Учётка № ${r.id} добавлена`);
      done();
    } catch (x) { err.textContent = x.message; err.hidden = false; }
  };
  return f;
}

// «Выдача» PS: парсер выдачи Avito собирает только запросы Xbox (market.*, ведёт Леонид)
function psSerpView() {
  return h("div", { class: "page wide" }, h("div", { class: "page-head" }, h("h1", {}, "Выдача Avito")),
    h("div", { class: "card empty" }, "Выдачу Avito по PlayStation парсер пока не собирает — в нём только запросы Xbox. Добавим запросы PS — раздел будет как у Xbox."));
}

const psIn = (label, attrs, cls) => h("label", { class: cls || "" }, label, h("input", attrs));
const psNum = (v) => v === "" || v == null ? null : +String(v).replace(",", ".");
// цена поставщика, USDT: item — тариф, "ea" или "account"
// данные учётки для Макса: по кнопке, с записью в журнал; ключ 2FA не показываем — только текущий код
async function psSecret(a) {
  let s; try { s = await api(`/api/ps/accounts/${a.id}/secret`); } catch (e) { return toast(e.message); }
  const dlg = h("dialog", { class: "card ps-dlg" });
  const copy = (t) => navigator.clipboard.writeText(t).then(() => toast("Скопировано"), () => toast("Не скопировалось — выделите вручную"));
  const row = (k, v) => h("tr", {}, h("td", { class: "muted" }, k), h("td", { class: "wrap" }, v || "—"),
    h("td", { class: "act" }, v ? h("button", { class: "btn small", type: "button", onclick: () => copy(v) }, "Копия") : ""));
  const addCodes = h("input", { class: "cell-in wide", placeholder: "новые резервные коды через пробел" });
  const code = h("b", {}, ""); const left = h("span", { class: "muted small" }, "");
  const show2fa = async () => {
    try { const r = await api(`/api/ps/accounts/${a.id}/2fa`); code.textContent = r.code; left.textContent = ` ещё ${r.left} с`; copy(r.code); }
    catch (e) { toast(e.message); }
  };
  dlg.append(h("h3", {}, `Учётка №${a.id}`),
    h("table", { class: "tbl ps-rep" }, h("tbody", {}, row("Логин", s.login), row("Пароль PSN", s.password), row("Пароль от почты", s.mail_password),
      row("Дата рождения", s.birthday), row(`Свободные коды (${s.codes.length}, выдано ${s.used})`, s.codes.join(" ")))),
    s.has_2fa ? h("div", { class: "form-row" }, h("button", { class: "btn", type: "button", onclick: show2fa }, "Код 2FA"), code, left) : h("div", { class: "card-hint" }, "Ключа 2FA нет."),
    h("div", { class: "form-row" }, addCodes, h("button", { class: "btn small", type: "button", onclick: async () => {
      try { const r = await api(`/api/ps/accounts/${a.id}/codes`, { method: "POST", body: { codes: [addCodes.value] } }); toast(`Добавлено кодов: ${r.added}`); dlg.close(); dlg.remove(); psSecret(a); }
      catch (e) { toast(e.message); }
    } }, "Добавить коды")),
    h("button", { class: "btn", type: "button", onclick: () => { dlg.close(); dlg.remove(); } }, "Закрыть"));
  document.body.append(dlg); dlg.showModal();
}

// ---------- курс USDT (24.12: вместо кошелька — одно число) ----------
const psRateText = (r) => Number(r).toLocaleString("ru-RU", { maximumFractionDigits: 2 });

function psRate(rate, reload) {
  const inp = h("input", { class: "cell-in", inputmode: "decimal", value: String(Number(rate).toFixed(2)).replace(".", ",") });
  const err = h("div", { class: "err", hidden: true });
  const save = h("button", { class: "btn primary", onclick: async () => {
    err.hidden = true;
    const v = psNum(inp.value);
    if (!v) { err.textContent = "Введите курс: сколько рублей за 1 USDT"; err.hidden = false; return; }
    try { await api("/api/ps/settings/rate", { method: "PUT", body: { value: v } }); toast(`Курс USDT: ${psRateText(v)} ₽`); reload(); }
    catch (e) { err.textContent = e.message; err.hidden = false; }
  } }, "Сохранить курс");
  return card("Курс USDT",
    h("div", { class: "card-hint" }, "Сколько рублей стоит 1 USDT вместе с комиссией обменника (по ТЗ: 84,40 / 0,985 ≈ 85,69). Закупка в рублях = прайс поставщика в USDT × курс. Уже внесённые закупки не пересчитываются."),
    h("div", { class: "form-row" }, h("label", {}, "₽ за 1 USDT", inp), save), err);
}

// ---------- «Расходы» PS: прайс поставщика (USDT) ----------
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
    h("div", { class: "card-hint" }, "По нему считается закупка новой учётки и пересчёт при смене срока или тарифа в «Учётках», и «Нужно на продление» в «Заменах»: USDT × курс."),
    h("div", { class: "form-row" }, psIn("Учётка под подписку, USDT", { inputmode: "decimal", value: v.account ?? "", oninput: (e) => { v.account = psNum(e.target.value); } }), ...fees),
    table, err, h("div", { class: "form-row" }, save));
}
