// Кабинет магазина. Без сборки и внешних библиотек. Текст писем чужой — в страницу только через textContent.
"use strict";
const $ = (s, el = document) => el.querySelector(s);

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of kids.flat()) if (c != null && c !== false) el.append(c.nodeType ? c : String(c));
  return el;
}

// раздел PlayStation (24.12): те же экраны, что у Xbox; запросы с ?plat=ps — кабинет отвечает данными PS (psdb.py)
let PLAT = "";
const navHref = (v) => (PLAT ? `#/${PLAT}/` : "#/") + v;

async function api(path, opts = {}) {
  if (PLAT && path.startsWith("/api/") && !path.startsWith("/api/ps")) path += (path.includes("?") ? "&" : "?") + "plat=" + PLAT;
  if (window.MIRROR) return window.MIRROR(path, opts);      // копия в бакете, только просмотр (mirror.js)
  const r = await fetch(path, {
    method: opts.method || "GET", credentials: "same-origin",
    headers: { "X-Requested-With": "panel", ...(opts.body ? { "Content-Type": "application/json" } : {}) },
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (r.status === 401 && path !== "/api/login") { showLogin(); throw new Error("нужен вход"); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || `ошибка ${r.status}`);
  return data;
}

const MSK = { timeZone: "Europe/Moscow" };
function when(iso) {
  if (!iso) return "";
  const d = new Date(iso), now = new Date();
  const day = (x) => x.toLocaleDateString("ru-RU", MSK);
  if (day(d) === day(now)) return d.toLocaleTimeString("ru-RU", { ...MSK, hour: "2-digit", minute: "2-digit" });
  return d.toLocaleDateString("ru-RU", { ...MSK, day: "numeric", month: "short", ...(d.getFullYear() !== now.getFullYear() ? { year: "numeric" } : {}) });
}
const full = (iso) => iso ? new Date(iso).toLocaleString("ru-RU", { ...MSK, day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" }) + " МСК" : "";

function toast(text) {
  let t = $(".toast");
  if (!t) document.body.append(t = h("div", { class: "toast" }));
  t.textContent = text; t.classList.add("on");
  clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("on"), 1600);
}
function copyable(text) {
  return h("span", { class: "copy", title: "Скопировать", onclick: () => navigator.clipboard.writeText(text).then(() => toast("Скопировано")) }, text);
}

// ---------- тема ----------
const THEME_KEY = "panel-theme";
function applyTheme(t) { if (t) document.documentElement.dataset.theme = t; else delete document.documentElement.dataset.theme; }
try { applyTheme(localStorage.getItem(THEME_KEY)); } catch {}
$("#theme").onclick = () => {
  const dark = document.documentElement.dataset.theme
    ? document.documentElement.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  const t = dark ? "light" : "dark";
  applyTheme(t); try { localStorage.setItem(THEME_KEY, t); } catch {}
};

// ---------- вход ----------
let ME = null;
function showLogin() { ME = null; $("#app").hidden = true; $("#pw").hidden = true; $("#login").hidden = false; $("#login input").focus(); }
function showPassword() {
  const f = $("#pw-form");
  f.reset(); f.username.value = ME.login;
  $("#pw-note").hidden = !ME.must_change; $("#pw-cancel").hidden = ME.must_change; $("#pw-err").hidden = true;
  $("#app").hidden = true; $("#pw").hidden = false; f.old.focus();
}
$("#pw-form").onsubmit = async (e) => {
  e.preventDefault();
  const f = e.target, err = $("#pw-err");
  err.hidden = true;
  if (f.new.value !== f.new2.value) { err.textContent = "Новые пароли не совпали"; err.hidden = false; return; }
  try {
    await api("/api/password", { method: "POST", body: { old: f.old.value, new: f.new.value } });
    f.reset(); toast("Пароль сменён"); start();
  } catch (x) { err.textContent = x.message; err.hidden = false; }
};
$("#pw-cancel").onclick = () => { $("#pw").hidden = true; $("#app").hidden = false; };
$("#me").onclick = () => showPassword();
$("#login-form").onsubmit = async (e) => {
  e.preventDefault();
  const f = new FormData(e.target), err = $("#login-err");
  err.hidden = true;
  try {
    await api("/api/login", { method: "POST", body: { login: f.get("login"), password: f.get("password") } });
    e.target.reset(); start();
  } catch (x) { err.textContent = x.message; err.hidden = false; }
};
// копия для телефона, когда мобильный оператор пускает не везде: ссылка уже с ключом
$("#mob").onclick = async () => { try { location.href = (await api("/api/mirror")).url; } catch (e) { toast(e.message); } };
$("#logout").onclick = async () => { await api("/api/logout", { method: "POST" }).catch(() => {}); showLogin(); };

async function start() {
  try { ME = await api("/api/me"); } catch { return showLogin(); }
  $("#login").hidden = true;
  if (ME.must_change) return showPassword();
  $("#pw").hidden = true; $("#app").hidden = false;
  $("#me").textContent = ME.name;
  route();
}

// ---------- разделы ----------
// 24.12 (Леонид): две раскрывающиеся группы, Xbox и PS. У PS те же экраны на данных PS («плитки на даше, как все выглядит,
// тоже самое»), свои — только учётки (склад, заказы и выдача) и выдача Avito; почты у PS нет
const VIEWS = { dash: dashView, ads: adsView, serp: serpView, accounts: accountsView, mail: mailView, costs: costsView, ai: aiView, repl: replView, ps: psView, cards: cardsView, edit: adsPageView };
const PS_VIEWS = { dash: dashView, ads: adsView, serp: psSerpView, accounts: psView, ai: aiView, repl: replView, edit: adsPageView, cards: cardsView, costs: costsView };
const NAV_KEY = "panel-nav";
(function buildNav() {
  const xbox = $('.nav-grp[data-grp="xbox"] .nav-items'), ps = $('.nav-grp[data-grp="ps"] .nav-items');
  ps.replaceChildren(...[...xbox.querySelectorAll("a")].filter((a) => PS_VIEWS[a.dataset.view]).map((a) => {
    const b = a.cloneNode(true);
    b.href = `#/ps/${a.dataset.view}`; b.dataset.view = `ps/${a.dataset.view}`;
    return b;
  }));
  let open = {};
  try { open = JSON.parse(localStorage.getItem(NAV_KEY) || "{}"); } catch {}
  document.querySelectorAll(".nav-grp").forEach((g) => {
    g.classList.toggle("open", open[g.dataset.grp] ?? g.dataset.grp === "xbox");
    g.querySelector(".nav-head").onclick = () => {
      if (matchMedia("(max-width: 860px)").matches) location.hash = g.dataset.grp === "ps" ? "#/ps/dash" : "#/dash";
      else navOpen(g.dataset.grp, !g.classList.contains("open"));
    };
  });
})();
function navOpen(grp, on = true) {
  const mobile = matchMedia("(max-width: 860px)").matches;      // на телефоне — одна группа, вторая кнопкой-переключателем
  const state = {};
  document.querySelectorAll(".nav-grp").forEach((g) => {
    const want = g.dataset.grp === grp ? on : mobile ? false : g.classList.contains("open");
    g.classList.toggle("open", want); state[g.dataset.grp] = want;
  });
  try { localStorage.setItem(NAV_KEY, JSON.stringify(state)); } catch {}
}
function route() {
  if (!ME) return;
  const [, view = "dash", ...rest] = location.hash.split("/");
  const v = VIEWS[view] && !(window.MIRROR && !["dash", "ads"].includes(view)) ? view : "dash";
  const key = v === "ps" ? `ps/${PS_VIEWS[rest[0]] ? rest[0] : "dash"}` : v;
  PLAT = v === "ps" ? "ps" : "";
  document.querySelectorAll(".side a").forEach((a) => a.classList.toggle("on", a.dataset.view === key));
  const grp = $(`.nav-grp[data-grp="${v === "ps" ? "ps" : "xbox"}"]`);
  if (grp && (!grp.classList.contains("open") || matchMedia("(max-width: 860px)").matches)) navOpen(grp.dataset.grp);
  const main = $("#view");
  if (main.dataset.view !== key || v !== "mail") {
    const page = v === "ps" ? PS_VIEWS[key.slice(3)]() : VIEWS[v](rest);
    const title = PLAT && page.querySelector(".page-head h1");
    if (title) title.textContent = `PlayStation · ${title.textContent}`;
    main.replaceChildren(page); main.dataset.view = key;
  }
  if (v === "mail") mailRoute(rest);
}
addEventListener("hashchange", route);

// ---------- почта ----------
const mail = { q: "", box: null, msg: null, timer: null };

function mailView() {
  const search = h("input", { placeholder: "Номер учётки, логин или адрес", type: "search", autocomplete: "off",
    oninput: (e) => { mail.q = e.target.value; clearTimeout(mail.timer); mail.timer = setTimeout(loadBoxes, 200); },
    onkeydown: (e) => { if (e.key === "Enter") { const first = $(".c-boxes .item"); if (first) first.click(); } } });
  return h("div", { class: "mail", "data-step": "boxes" },
    h("section", { class: "col c-boxes" },
      h("div", { class: "col-head" }, h("h2", {}, "Ящики"),
        h("label", { class: "search" }, svgSearch(), search),
        h("div", { class: "muted small" }, `acc<номер>@${ME.mail_domain}`)),
      h("div", { class: "list", id: "boxes" })),
    h("section", { class: "col c-msgs" },
      h("div", { class: "col-head", id: "box-head" }, h("h2", {}, "Письма")),
      h("div", { class: "list", id: "msgs" }, h("div", { class: "empty" }, "Выберите ящик слева"))),
    h("section", { class: "col c-read" }, h("div", { class: "read", id: "read" }, h("div", { class: "empty" }, "Письмо не выбрано"))));
}
function svgSearch() {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", "0 0 24 24");
  s.innerHTML = '<path d="M10 3a7 7 0 015.6 11.2l4.6 4.6-1.4 1.4-4.6-4.6A7 7 0 1110 3zm0 2a5 5 0 100 10 5 5 0 000-10z"/>';
  return s;
}
function backBtn(to, label) { return h("a", { class: "ghost back", href: to }, "← ", label); }

async function mailRoute([box, msg]) {
  const root = $(".mail");
  if (!$("#boxes").childElementCount) loadBoxes();
  root.dataset.step = msg ? "read" : box ? "msgs" : "boxes";
  if (box && box !== mail.box) await loadBox(box);
  if (!box) mail.box = null;
  if (msg && msg !== mail.msg) loadMsg(msg);
  if (!msg) mail.msg = null;
  document.querySelectorAll("#boxes .item").forEach((el) => el.classList.toggle("on", el.dataset.box === box));
  document.querySelectorAll("#msgs .item").forEach((el) => el.classList.toggle("on", el.dataset.msg === msg));
}

async function loadBoxes() {
  const list = $("#boxes");
  if (!list) return;
  const q = mail.q;
  let data;
  try { data = await api("/api/mail/boxes?q=" + encodeURIComponent(q)); } catch (e) { return list.replaceChildren(h("div", { class: "empty" }, e.message)); }
  if (q !== mail.q) return;   // пока ждали, ввели другое
  const items = data.boxes.map((b) => h("div", {
      class: "item" + (b.unseen ? " unread" : "") + (String(b.id) === mail.box ? " on" : ""), "data-box": String(b.id),
      onclick: () => { location.hash = `#/mail/${b.id}`; } },
    h("div", { class: "row" }, h("span", { class: "t" }, `№ ${b.id}`), h("span", { class: "d" }, when(b.last_at))),
    h("div", { class: "row" }, h("span", { class: "s grow" }, b.login || b.recovery_email || "—"),
      b.last_code ? h("span", { class: "badge code" }, b.last_code) : null,
      b.status === "off" ? h("span", { class: "badge off" }, "списана") : null),
    h("div", { class: "s" }, b.n ? `${b.n} ${plural(b.n, "письмо", "письма", "писем")}${b.unseen ? `, новых ${b.unseen}` : ""}` : "писем нет")));
  if (!q && data.orphan.n) items.unshift(h("div", {
      class: "item" + (data.orphan.unseen ? " unread" : "") + (mail.box === "none" ? " on" : ""), "data-box": "none",
      onclick: () => { location.hash = "#/mail/none"; } },
    h("div", { class: "row" }, h("span", { class: "t" }, "Без учётки"), h("span", { class: "d" }, when(data.orphan.last_at))),
    h("div", { class: "s" }, `${data.orphan.n} — адрес не совпал ни с одной учёткой`)));
  list.replaceChildren(...(items.length ? items : [h("div", { class: "empty" }, q ? "Ничего не нашлось" : "Ящиков пока нет")]));
}

async function loadBox(box) {
  mail.box = box;
  const list = $("#msgs"), head = $("#box-head");
  list.replaceChildren(h("div", { class: "empty" }, "Загрузка…"));
  let data;
  try { data = await api(`/api/mail/boxes/${encodeURIComponent(box)}`); } catch (e) { return list.replaceChildren(h("div", { class: "empty" }, e.message)); }
  if (mail.box !== box) return;
  const a = data.account;
  const addr = a ? `acc${a.id}@${ME.mail_domain}` : null;
  head.replaceChildren(
    backBtn("#/mail", "Ящики"),
    h("h2", {}, a ? `Учётка № ${a.id}` : "Без учётки", a && a.status === "off" ? h("span", { class: "badge off" }, "списана") : null,
      a ? h("a", { class: "more", href: `#/accounts/${a.id}` }, "в таблице →") : null),
    a ? h("div", { class: "acc" },
      h("div", {}, "Логин: ", a.login ? copyable(a.login) : "—"),
      h("div", {}, "Резервная: ", a.recovery_email ? copyable(a.recovery_email) : h("span", { class: "muted" }, "не указана")),
      a.recovery_email && a.recovery_email.toLowerCase() !== addr ? h("div", { class: "muted" }, "Наш адрес: ", copyable(addr)) : null,
      h("div", { class: "muted" }, [a.product === "pc" ? "ПК" : "консоль", a.months && `${a.months} мес`,
        a.expires_at && `до ${new Date(a.expires_at).toLocaleDateString("ru-RU", MSK)}`].filter(Boolean).join(" · ")),
      [a.slot1_client, a.slot2_client, a.slot3_client].some(Boolean)
        ? h("div", { class: "muted" }, "Клиенты: " + [a.slot1_client, a.slot2_client, a.slot3_client].filter(Boolean).join(", ")) : null)
      : h("div", { class: "muted small" }, "Письма на адреса, которых нет в таблице учёток"));
  list.replaceChildren(...(data.messages.length ? data.messages.map((m) => h("div", {
      class: "item" + (m.seen ? "" : " unread"), "data-msg": String(m.id),
      onclick: () => { location.hash = `#/mail/${box}/${m.id}`; } },
    h("div", { class: "row" }, h("span", { class: "t" }, m.mail_from || "без отправителя"), h("span", { class: "d" }, when(m.received_at))),
    h("div", { class: "row" }, h("span", { class: "s grow strong" }, m.subject || "(без темы)"),
      m.code ? h("span", { class: "badge code" }, m.code) : null),
    h("div", { class: "s" }, (m.snippet || "").replace(/\s+/g, " ")))) : [h("div", { class: "empty" }, "Писем ещё не было")]));
}

async function loadMsg(id) {
  mail.msg = id;
  const read = $("#read");
  read.replaceChildren(h("div", { class: "empty" }, "Загрузка…"));
  let m;
  try { m = await api(`/api/mail/messages/${encodeURIComponent(id)}`); } catch (e) { return read.replaceChildren(h("div", { class: "empty" }, e.message)); }
  if (mail.msg !== id) return;
  const row = $(`#msgs .item[data-msg="${CSS.escape(id)}"]`);
  if (row) row.classList.remove("unread");
  read.replaceChildren(backBtn(`#/mail/${mail.box}`, "Письма"), h("article", { class: "mail-card" },
    h("header", {}, h("h3", {}, m.subject || "(без темы)"),
      h("div", { class: "meta" }, h("span", {}, "От: ", m.mail_from || "—"), h("span", {}, "Кому: ", m.rcpt), h("span", {}, full(m.received_at)))),
    m.code ? h("div", { class: "code-box" }, h("span", {}, "Код"), h("span", { class: "v" }, m.code),
      h("button", { class: "btn", onclick: () => navigator.clipboard.writeText(m.code).then(() => toast("Код скопирован")) }, "Скопировать")) : null,
    m.sent_chat || m.note ? h("div", { class: "sent" },
      m.sent_chat ? ["Код отправлен клиенту ", m.sent_at ? full(m.sent_at) : "", " — ",
        h("a", { href: `https://www.avito.ru/profile/messenger/channel/${encodeURIComponent(m.sent_chat)}`, target: "_blank", rel: "noopener noreferrer" }, "чат Avito"),
        m.sent_ns === "2" ? " (PREMIUM MARKET)" : ""] : null,
      m.note ? h("div", {}, m.note) : null) : null,
    h("div", { class: "body" }, ...withCode(m.body || "", m.code))));
  loadBoxes();
}

// код в тексте письма — подсветкой, остальное — как текст
function withCode(text, code) {
  if (!code) return [text];
  const parts = text.split(code), out = [];
  parts.forEach((p, i) => { out.push(p); if (i < parts.length - 1) out.push(h("mark", {}, code)); });
  return out;
}
function plural(n, one, few, many) {
  const m10 = n % 10, m100 = n % 100;
  return m10 === 1 && m100 !== 11 ? one : m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14) ? few : many;
}

start();
