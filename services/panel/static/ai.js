// ИИ-аналитик: чат по данным обоих магазинов (DeepSeek пишет запрос, кабинет считает) и сводки за день.
"use strict";

const CHAT = { msgs: [] };
try { CHAT.msgs = JSON.parse(sessionStorage.getItem("panel-chat") || "[]"); } catch {}
const HINTS = [
  "Выручка и прибыль по месяцам за год по обоим магазинам",
  "Какие объявления принесли больше всего денег за 3 месяца?",
  "Сколько стоила одна продажа на Avito по месяцам?",
  "Сравни GameNonStop и PREMIUM за ноябрь",
  "Какой срок покупают чаще всего и какой приносит больше денег?",
  "Сколько клиентов купили повторно за год?",
];

function aiView() {
  const page = h("div", { class: "page wide ai-page" });
  const log = h("div", { class: "chat" });
  const input = h("textarea", { rows: 2, placeholder: "Спросите про выручку, расходы, объявления, клиентов…",
    onkeydown: (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } } });
  const btn = h("button", { class: "btn primary", onclick: () => send() }, "Спросить");
  const clear = h("button", { class: "btn", onclick: () => { CHAT.msgs = []; keep(); draw(); } }, "Новый разговор");
  const sums = h("div", {});
  page.append(h("div", { class: "page-head" }, h("h1", {}, "Аналитик"), h("span", { class: "muted small" }, "DeepSeek по данным обоих магазинов за всё время")),
    h("div", { class: "ai-grid" },
      h("section", { class: "card chat-card" }, log, h("div", { class: "ask" }, input, h("div", { class: "ask-btns" }, btn, clear))),
      h("section", { class: "card" }, h("h3", {}, "Сводки за день"), sums)));

  function keep() { try { sessionStorage.setItem("panel-chat", JSON.stringify(CHAT.msgs.slice(-20))); } catch {} }
  function draw() {
    if (!CHAT.msgs.length) {
      log.replaceChildren(h("div", { class: "hints" }, h("div", { class: "muted small" }, "Например:"),
        HINTS.map((q) => h("button", { class: "chip", onclick: () => { input.value = q; send(); } }, q))));
      return;
    }
    log.replaceChildren(...CHAT.msgs.map(bubble));
    log.scrollTop = log.scrollHeight;
  }
  async function send() {
    const q = input.value.trim();
    if (!q || btn.disabled) return;
    input.value = "";
    CHAT.msgs.push({ role: "user", content: q });
    draw();
    const wait = h("div", { class: "msg bot wait" }, "Считаю…");
    log.append(wait); log.scrollTop = log.scrollHeight;
    btn.disabled = true;
    try {
      const r = await api("/api/ai/ask", { method: "POST", body: { messages: CHAT.msgs.map(({ role, content }) => ({ role, content })) } });
      CHAT.msgs.push({ role: "assistant", content: r.answer, table: r.table });
    } catch (e) {
      CHAT.msgs.push({ role: "assistant", content: "⚠ " + e.message, error: true });
    }
    btn.disabled = false;
    keep(); draw(); input.focus();
  }
  async function loadSums() {
    let d;
    try { d = await api("/api/ai/summary"); } catch (e) { sums.replaceChildren(h("div", { class: "empty" }, e.message)); return; }
    const refresh = h("button", { class: "btn small-btn", onclick: async () => {
      refresh.disabled = true; refresh.textContent = "Пишу…";
      try { await api("/api/ai/summary", { method: "POST" }); loadSums(); } catch (e) { toast(e.message); refresh.disabled = false; refresh.textContent = "Обновить за вчера"; }
    } }, "Обновить за вчера");
    sums.replaceChildren(h("div", { class: "muted small" }, "Каждый день в 11:00 — за вчера. ", refresh),
      ...(d.items.length ? d.items.map((x) => h("div", { class: "sum" }, h("div", { class: "sum-d" }, fmtDay(x.day)), h("div", { class: "md" }, ...md(x.text))))
        : [h("div", { class: "empty" }, "Первая сводка появится завтра в 11:00 — или нажмите «Обновить».")]));
  }
  draw(); loadSums();
  return page;
}

function bubble(m) {
  if (m.role === "user") return h("div", { class: "msg mine" }, m.content);
  const el = h("div", { class: "msg bot" + (m.error ? " error" : "") }, h("div", { class: "md" }, ...md(m.content)));
  if (m.table && m.table.rows && m.table.rows.length) {
    const t = m.table;
    el.append(h("details", { class: "data" }, h("summary", {}, `Данные (${t.rows.length}${t.more ? "+" : ""} строк)`),
      h("div", { class: "tbl-wrap" }, h("table", { class: "tbl" }, h("thead", {}, h("tr", {}, t.columns.map((c) => h("th", {}, c)))),
        h("tbody", {}, t.rows.slice(0, 100).map((r) => h("tr", {}, r.map((v) => h("td", { class: typeof v === "number" ? "r" : "" },
          typeof v === "number" ? v.toLocaleString("ru-RU", { maximumFractionDigits: 2 }) : v == null ? "" : String(v)))))))),
      h("pre", { class: "sql" }, t.sql)));
  }
  return el;
}
