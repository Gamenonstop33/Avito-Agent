// Карточки (24.12): новые объявления — текст и фото делает нейросеть, человек проверяет и жмёт «Выложить»,
// дальше автозагрузка и ведение по правилу Макса (4 ₽ → 9 ₽ → 18 ₽, без контактов 3 дня или 500 ₽ — снимаем). API — /api/cards.
// Сверху — правка действующих объявлений (название, цена, описание, фото, ставка), API — /api/cards/ads (adedit.py).
"use strict";

const CARD_STATUS = { queued: "в очереди", generating: "рисуется", limit: "ждёт лимита", draft: "черновик", failed: "ошибка",
  approved: "ждёт выкладки", publishing: "выкладывается", live: "работает", removing: "снимается", removed: "снято" };
const CARD_PRODUCT = { console: "консоль", pc: "ПК", personal: "на аккаунт клиента" };
// товар карточки: у Xbox — код прайса, у PlayStation — позиция кабинета PS (UA-P3-PS5-D-EA-12)
function cardProduct(code) {
  const m = /-PS([45])-([DXE])(-EA)?-/.exec(code || "");
  if (m) return `PS Plus ${{ D: "Deluxe", X: "Extra", E: "Essential" }[m[2]]}${m[3] ? " + EA Play" : ""} · PS${m[1]}`;
  return CARD_PRODUCT[code] || code;
}
const CARD_OTHER = "__other";
const usd = (x) => `$${Number(x || 0).toLocaleString("ru-RU", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

// описание из нейросети/кабинета — только разрешённые теги, через DOM, без innerHTML
function cardHtml(s) {
  const allowed = new Set(["P", "BR", "STRONG", "EM", "UL", "OL", "LI", "B", "I"]);
  const doc = new DOMParser().parseFromString(`<div>${s || ""}</div>`, "text/html");
  const walk = (node) => [...node.childNodes].map((n) => {
    if (n.nodeType === 3) return document.createTextNode(n.textContent);
    if (n.nodeType !== 1) return null;
    if (["SCRIPT", "STYLE", "TEMPLATE"].includes(n.tagName)) return null;
    if (!allowed.has(n.tagName)) return walk(n);
    const el = document.createElement(n.tagName === "B" ? "strong" : n.tagName === "I" ? "em" : n.tagName.toLowerCase());
    el.append(...walk(n).flat().filter(Boolean));
    return el;
  }).flat().filter(Boolean);
  return h("div", { class: "card-desc" }, walk(doc.body.firstChild));
}

// описание правится прямо в том виде, как в Avito, без тегов (26.12, Леонид: «описание через html убери»);
// в разрешённые теги собираем сами, сервер ещё раз чистит (clean_html). Не трогали — уходит как было.
function cardEditor(html) {
  const el = cardHtml(html);
  el.contentEditable = "true";
  el.classList.add("card-edit");
  const ed = { el, dirty: false, value: () => ed.dirty ? cardSerialize(el) : (html || "") };
  el.addEventListener("focus", () => document.execCommand("defaultParagraphSeparator", false, "p"));
  el.addEventListener("input", () => { ed.dirty = true; });
  el.addEventListener("paste", (e) => {      // вставка — только текстом, без чужого оформления
    e.preventDefault();
    document.execCommand("insertText", false, (e.clipboardData || window.clipboardData).getData("text/plain"));
  });
  return ed;
}

function cardSerialize(root) {
  const TAG = { P: "p", DIV: "p", BR: "br", STRONG: "strong", B: "strong", EM: "em", I: "em", UL: "ul", OL: "ol", LI: "li" };
  const BLOCK = new Set(["P", "DIV", "UL", "OL"]);
  const esc = (x) => x.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  const walk = (node) => [...node.childNodes].map((n) => {
    if (n.nodeType === 3) return esc(n.textContent.replace(/\u00a0/g, " "));
    if (n.nodeType !== 1) return "";
    const t = TAG[n.tagName];
    if (t === "br") return "<br>";
    const inner = walk(n);
    if (!t) return inner;
    if (t === "p" && [...n.children].some((c) => BLOCK.has(c.tagName))) return inner;   // абзац в абзаце — не вкладываем
    if ((t === "p" || t === "li") && !inner.replace(/<br>/g, "").trim()) return "";      // пустые строки от Enter
    return `<${t}>${inner}</${t}>`;
  }).join("");
  return walk(root).trim();
}

const cardDescBox = (ed) => h("div", { class: "cards-descbox" },
  h("span", { class: "muted" }, "Описание — как будет в Avito, правьте прямо здесь"), ed.el);

function cardsView() {
  const page = h("div", { class: "page wide" });
  const body = h("div", {}, h("div", { class: "empty" }, "Загрузка…"));
  // правка действующих — вне body: body перерисовывается каждые 15 с, пока что-то рисуется, а правку терять нельзя
  page.append(h("div", { class: "page-head" }, h("h1", {}, "Карточки"),
    h("span", { class: "dates" }, "новые объявления: нейросеть пишет и рисует, вы проверяете, дальше выкладка и ставки сами")), cardsAds(), body);
  let timer = null;
  async function load() {
    clearTimeout(timer);
    let d;
    try { d = await api("/api/cards"); } catch (e) { body.replaceChildren(h("div", { class: "empty" }, e.message)); return; }
    body.replaceChildren(...cardsBody(d, load));
    // пока что-то рисуется или выкладывается — обновляем сами
    if (d.items.some((i) => ["queued", "generating", "publishing", "approved", "removing"].includes(i.status)))
      timer = setTimeout(() => page.isConnected && load(), 15000);
  }
  load();
  return page;
}

function cardsBody(d, reload) {
  const by = (...st) => d.items.filter((i) => st.includes(i.status));
  const cfg = d.settings;
  const out = [];
  const warn = (text, btn) => h("div", { class: "card cards-warn" }, h("span", {}, text), btn || "");
  if (!d.openai) out.push(warn("Нет ключа OpenAI (LLM_BACKUP_KEY) — картинки не рисуются."));
  if (cfg.paused) out.push(warn("Выкладка новых на паузе: Avito списал деньги не из пакета. Проверьте пакет размещений и снимите паузу.",
    h("button", { class: "btn small", onclick: () => cardsSave({ paused: false }, reload, "Пауза снята") }, "Снять паузу")));
  for (const e of d.errors) out.push(warn(`${when(e.at)} · ${e.ref}: ${e.detail?.msg || ""}`));
  const live = by("live", "removing");
  out.push(h("div", { class: "tiles-box" }, h("div", { class: "tiles dash-tiles" },
    cardTile("Картинки сегодня", `лимит ${usd(cfg.day_limit_usd)} в день (МСК)`, usd(d.spent_today),
      `≈ ${usd(d.est_photo)} за картинку, хватит ещё на ${Math.max(0, Math.floor((cfg.day_limit_usd - d.spent_today) / d.est_photo))}`),
    cardTile("На проверке", "черновики ждут «Выложить»", num(by("draft").length), by("failed").length ? `ошибок: ${by("failed").length}` : ""),
    cardTile("В работе", "рисуются и выкладываются", num(by("queued", "generating", "limit", "approved", "publishing").length),
      by("limit").length ? `ждут лимита: ${by("limit").length}` : ""),
    cardTile("Работают", "новые объявления в Avito", num(live.length),
      live.length ? `контактов ${num(live.reduce((a, i) => a + (i.stats?.contacts || 0), 0))}, потрачено ${rub(live.reduce((a, i) => a + (i.stats?.spend || 0), 0))}` : ""))));
  out.push(cardsForm(d, reload));
  const work = by("queued", "generating", "limit");
  if (work.length) out.push(h("div", { class: "card" }, h("h3", {}, "Рисуются"), cardsTable(work, false, reload)));
  const drafts = by("draft", "failed");
  if (drafts.length) out.push(h("h2", { class: "cards-h" }, `На проверке: ${drafts.length}`), ...drafts.map((i) => cardDraft(i, d, reload)));
  const wait = by("approved", "publishing");
  if (wait.length) out.push(h("div", { class: "card" }, h("h3", {}, "Выкладка"),
    h("div", { class: "card-hint" }, "Фид уходит в Avito не чаще раза в час; номер объявления появляется, когда Avito его обработает. " +
      "В Avito уходит весь фид магазина: названия и цены старых объявлений берутся из Avito, описания и фото — из фида, поэтому правки описаний, сделанные прямо на сайте Avito, перезапишутся."), cardsTable(wait, false, reload)));
  if (live.length) out.push(h("div", { class: "card" }, h("h3", {}, "Работают"),
    h("div", { class: "card-hint" }, `Первые ${cfg.start_hours / 24} дня ${cfg.start_bid} ₽; контакт и больше ${cfg.t1_views} просмотров — ${cfg.t1_bid} ₽ и догружаем фото до ${cfg.full_photos}; ` +
      `от ${cfg.t2_views} просмотров и ${cfg.t2_contacts}+ контактов — ${cfg.t2_bid} ₽; без контактов ${cfg.stop_hours / 24} дня или ${cfg.stop_spend} ₽ — снимаем. ` +
      `Ставку поменяли руками — больше не трогаем; ${cfg.handoff_sales}+ продажи за 30 дней — ведёт биддер.`), cardsTable(live, true, reload)));
  const gone = by("removed");
  if (gone.length) out.push(h("details", { class: "card" }, h("summary", {}, `Снятые за 14 дней: ${gone.length}`), cardsTable(gone, true, reload)));
  out.push(cardsSettings(d, reload), cardsUploads(d));
  return out;
}

function cardTile(label, hint, value, extra) {
  return h("div", { class: "tile" }, h("div", { class: "tl" }, label), h("div", { class: "th2 muted" }, hint),
    h("div", { class: "tpair" }, h("div", {}, h("div", { class: "tv" }, value))), h("div", { class: "tc" }), h("div", { class: "tx muted" }, extra || ""));
}

async function cardsSave(values, reload, msg) {
  try { await api("/api/cards/settings", { method: "PUT", body: { values } }); toast(msg || "Сохранено"); reload(); } catch (e) { alert(e.message); }
}

async function cardAct(path, body, reload, msg) {
  try { await api(path, { method: "POST", body: body || {} }); toast(msg); reload(); } catch (e) { alert(e.message); }
}

const cardSel = (name, opts, value) => h("select", { name }, opts.map(([v, l]) => h("option", { value: v, selected: String(v) === String(value) }, l)));
const cardLbl = (label, el, cls) => h("label", { class: cls || "" }, label, el);

// поле-список с вариантом «Свой…»: выбрали — рядом появляется текстовое поле
function cardPick(name, list, value) {
  const sel = cardSel(name + "_sel", [...list.map((x) => [x, x || "без адреса"]), [CARD_OTHER, "Свой…"]], value);
  const own = h("input", { name: name + "_own", placeholder: "свой вариант", hidden: true, maxlength: 60 });
  sel.onchange = () => { own.hidden = sel.value !== CARD_OTHER; if (!own.hidden) own.focus(); };
  return [sel, own, () => sel.value === CARD_OTHER ? own.value.trim() : sel.value];
}

function cardsForm(d, reload) {
  const cfg = d.settings;
  const err = h("div", { class: "err", hidden: true });
  const shop = cardSel("shop", d.shops.map((s) => [s.shop, s.shop]), d.shops[0]?.shop);
  const product = h("select", { name: "product" });
  // срок и цену Макс ставит любые (26.12, Леонид); подсказка и цена по умолчанию — из прайса
  const months = h("input", { name: "months", type: "number", min: 1, max: 24, step: 1, value: 12, required: true, class: "cell-in", list: "cards-months" });
  const mlist = h("datalist", { id: "cards-months" });
  const price = h("input", { name: "price", type: "number", min: 1, max: 100000, step: 1, required: true, class: "cell-in cards-w110" });
  const [occ, occOwn, occVal] = cardPick("occasion", cfg.occasions, cfg.occasions[0]);
  const [hl, hlOwn, hlVal] = cardPick("highlight", ["", ...cfg.highlights], cfg.highlights[0]);
  hl.querySelector("option").textContent = "ничего особого";
  let city, cityOwn, cityVal;
  const cityBox = h("span", { class: "cards-inline" });
  const count = h("input", { name: "count", type: "number", min: 1, max: 20, value: 1, class: "cell-in" });
  const photos = h("input", { name: "photos", type: "number", min: 1, max: 5, value: cfg.test_photos, class: "cell-in" });
  // название пишет Макс (26.12): бот и разделы PS узнают объявление по названию
  const title = h("input", { name: "title", class: "cell-in wide cards-title", maxlength: 50, required: true, minlength: 10,
    placeholder: d.plat === "ps" ? "например: PS Plus Deluxe PS5 на 12 месяцев" : "например: Xbox Game Pass Ultimate на 12 месяцев" });
  const tcnt = h("span", { class: "muted" }, " · 0/50");
  title.oninput = () => { tcnt.textContent = ` · ${title.value.length}/50`; };
  const wishes = h("textarea", { name: "wishes", rows: 2, class: "cell-in wide", maxlength: 1500,
    placeholder: "необязательно: о чём ещё сказать в тексте или что нарисовать (например: «акцент на семейный подарок», «больше снега»)" });
  const S = () => d.shops.find((s) => s.shop === shop.value) || d.shops[0];
  const fillProducts = () => {
    product.replaceChildren(...S().products.map((p) => h("option", { value: p.code }, CARD_PRODUCT[p.code] ? `${CARD_PRODUCT[p.code]} — ${p.title}` : p.title)));
    [city, cityOwn, cityVal] = cardPick("city", S().cities, S().cities[0]);
    cityBox.replaceChildren(city, cityOwn);
    fillMonths();
  };
  const list = () => S().products.find((x) => x.code === product.value)?.months || [];
  const fillMonths = () => {
    const l = list();
    mlist.replaceChildren(...l.map((m) => h("option", { value: m.months }, `${m.months} мес — ${rub(m.price)}`)));
    if (l.length && !l.some((m) => m.months === +months.value)) months.value = (l.find((m) => m.months === 12) || l[l.length - 1]).months;
    fillPrice();
  };
  // цена из прайса подставляется сама; своя (набрали руками) — не трогаем; срока нет в прайсе — пусто, вписать свою
  const fillPrice = () => {
    const m = list().find((x) => x.months === +months.value);
    if (m && (price.dataset.auto || !price.value)) { price.value = m.price; price.dataset.auto = "1"; }
    else if (!m && price.dataset.auto) { price.value = ""; delete price.dataset.auto; }
  };
  price.oninput = () => { delete price.dataset.auto; };
  shop.onchange = fillProducts; product.onchange = fillMonths;
  months.oninput = fillPrice;
  fillProducts();
  const f = h("form", { class: "card", autocomplete: "off" }, h("h3", {}, "Новые объявления"),
    h("div", { class: "card-hint" }, `Тест — ${cfg.test_photos} фото; если пойдут просмотры и контакты, остальные фото дорисуются и догрузятся сами. ` +
      "Сначала черновик: проверьте текст и фото, потом «Выложить». Только в пакет размещений: если Avito спишет деньги отдельно, выкладка встанет на паузу. " +
      "Выкладка отправляет в Avito весь фид магазина: описания старых объявлений, поправленные прямо на сайте Avito, вернутся к тексту из фида."),
    h("div", { class: "form-row" }, cardLbl("Магазин", shop), cardLbl("Товар", product), cardLbl("Срок, мес", h("span", { class: "cards-inline" }, months, mlist)), cardLbl("Цена, ₽", price)),
    h("div", { class: "form-row" }, cardLbl(h("span", {}, d.plat === "ps" ? "Название — с PS Plus / PS4 / PS5, без Xbox" : "Название", tcnt), title, "grow")),
    h("div", { class: "form-row" }, cardLbl("Повод", h("span", { class: "cards-inline" }, occ, occOwn)),
      cardLbl("Что выделить", h("span", { class: "cards-inline" }, hl, hlOwn)), cardLbl("Город", cityBox)),
    h("div", { class: "form-row" }, cardLbl("Сколько объявлений", count), cardLbl("Фото в каждом", photos), cardLbl("Пожелания", wishes, "grow")),
    err, h("button", { class: "btn primary", type: "submit" }, "Сделать черновики"));
  f.onsubmit = async (e) => {
    e.preventDefault(); err.hidden = true;
    const btn = f.querySelector("button[type=submit]"); btn.disabled = true;
    try {
      const r = await api("/api/cards/new", { method: "POST", body: { shop: shop.value, product: product.value, months: +months.value, price_rub: +price.value, title: title.value.trim(),
        occasion: occVal() || "Без повода", highlight: hlVal(), city: cityVal(), count: +count.value, photos: +photos.value, wishes: wishes.value } });
      toast(`В очереди: ${r.ids.length}`); if (r.warn) alert(r.warn); reload();
    } catch (x) { err.textContent = x.message; err.hidden = false; }
    btn.disabled = false;
  };
  return f;
}

function cardPhotos(i, reload, editable) {
  return h("div", { class: "cards-photos" }, i.photos.map((p) => h("figure", {},
    p.status === "ready" ? h("a", { href: `/api/cards/photo/${p.id}`, target: "_blank", rel: "noopener" }, h("img", { src: `/api/cards/photo/${p.id}`, loading: "lazy", alt: p.role_name }))
      : h("div", { class: "cards-ph " + (p.status === "failed" ? "bad" : "") }, p.status === "failed" ? `не получилось: ${p.error || ""}` : CARD_STATUS[p.status] || p.status),
    h("figcaption", {}, `${p.n}. ${p.role_name}`, p.note ? h("span", { class: "muted" }, ` · «${p.note}»`) : "",
      editable && p.status !== "generating" && p.status !== "queued" ? h("button", { class: "btn small", type: "button", onclick: () => {
        const note = prompt("Что поправить на картинке? Можно оставить пустым — нарисует заново.", p.note || "");
        if (note !== null) cardAct(`/api/cards/${i.id}/photo/${p.n}/redo`, { note }, reload, "Перерисовывается");
      } }, "Перерисовать") : ""))));
}

function cardDraft(i, d, reload) {
  const title = h("input", { class: "cell-in wide cards-title", value: i.title || "", maxlength: 50 });
  const ed = cardEditor(i.description);
  const at = h("input", { type: "datetime-local", class: "cell-in cards-w-auto" });
  const ready = i.photos.length && i.photos.every((p) => p.status === "ready");
  const save = async () => { await api(`/api/cards/${i.id}`, { method: "PUT", body: { title: title.value, description: ed.value() } }); };
  const approve = async (when_) => {
    try {
      if (title.value !== (i.title || "") || ed.dirty) await save();
      await api(`/api/cards/${i.id}/approve`, { method: "POST", body: { at: when_ } });
      toast(when_ ? "Выложится в указанное время" : "Уйдёт в ближайшую выкладку"); reload();
    } catch (e) { alert(e.message); }
  };
  return h("div", { class: "card cards-draft" },
    h("h3", {}, `№${i.id} · ${i.shop} · ${cardProduct(i.product)}, ${i.months} мес, ${rub(i.price_rub)}`,
      h("span", { class: "badge" + (i.status === "failed" ? " off" : "") }, CARD_STATUS[i.status]),
      h("span", { class: "more muted" }, [i.occasion, i.highlight, i.city].filter(Boolean).join(" · ") + ` · картинки ${usd(i.cost_usd)}`)),
    i.error ? h("div", { class: "err" }, i.error) : "",
    cardPhotos(i, reload, true),
    i.description != null ? h("div", { class: "cards-text one" },
      cardLbl("Название (до 50 знаков)", title), cardDescBox(ed)) : "",
    h("div", { class: "form-row cards-acts" },
      i.description != null ? h("button", { class: "btn small", onclick: async () => { try { await save(); toast("Текст сохранён"); reload(); } catch (e) { alert(e.message); } } }, "Сохранить текст") : "",
      i.description != null ? h("button", { class: "btn small", title: "Нейросеть дорисует фото до полного набора", onclick: () => cardAct(`/api/cards/${i.id}/more`, {}, reload, "Дорисовываются") }, "Ещё фото") : "",
      ready && i.status === "draft" ? h("button", { class: "btn primary", onclick: () => approve(null) }, "Выложить") : "",
      ready && i.status === "draft" ? h("span", { class: "cards-inline" }, at, h("button", { class: "btn small", onclick: () => {
        if (!at.value) return alert("Выберите дату и время (МСК)");
        approve(`${at.value}:00+03:00`);
      } }, "Выложить в это время (МСК)")) : "",
      h("button", { class: "btn small", onclick: () => confirm("Удалить черновик?") && cardAct(`/api/cards/${i.id}/remove`, {}, reload, "Удалён") }, "Удалить")));
}

function cardsTable(items, withStats, reload) {
  const st = (i) => i.stats || {};
  const columns = [{ label: "№", val: (i) => i.id }, { label: "Магазин", val: (i) => i.shop }, { label: "Объявление", val: (i) => i.title || "" },
    { label: "Статус", val: (i) => CARD_STATUS[i.status] || i.status },
    ...(withStats ? [{ label: "Выложено", val: (i) => i.published_at || "" }, { label: "Просмотры", val: (i) => st(i).views ?? -1 },
      { label: "Контакты", val: (i) => st(i).contacts ?? -1 }, { label: "Потрачено", val: (i) => st(i).spend ?? -1 },
      { label: "Ставка", val: (i) => st(i).cur_bid ?? -1 }, { label: "Этап", val: (i) => i.stage || "" }]
      : [{ label: "Фото" }, { label: "Когда", val: (i) => i.publish_at || i.created_at }]), { label: "" }];
  const row = (i) => {
    const s = st(i);
    const name = i.url ? h("a", { href: i.url, target: "_blank", rel: "noopener" }, i.title || i.ad_key) : (i.description != null ? i.title : `${i.title || ""} — пишется текст…`);
    const ready = i.photos.filter((p) => p.status === "ready").length;
    const acts = [];
    if (i.status === "live") {
      if (i.photos.length < 5) acts.push(h("button", { class: "btn small", onclick: () => cardAct(`/api/cards/${i.id}/more`, {}, reload, "Дорисуются и догрузятся") }, "Догрузить фото"));
      acts.push(h("button", { class: "btn small", onclick: () => confirm(`Снять объявление «${i.title}» с Avito?`) && cardAct(`/api/cards/${i.id}/remove`, {}, reload, "Снимется в ближайшей выкладке") }, "Снять"));
    } else if (["queued", "limit", "approved"].includes(i.status)) {
      acts.push(h("button", { class: "btn small", onclick: () => confirm("Убрать из очереди?") && cardAct(`/api/cards/${i.id}/remove`, {}, reload, "Убрано") }, "Убрать"));
    }
    return h("tr", {}, h("td", {}, i.id), h("td", {}, i.shop === "GameNonStop" ? "ГНС" : "Премиум"),
      h("td", { class: "wrap cards-minw240" }, name, h("div", { class: "muted" }, `${cardProduct(i.product)}, ${i.months} мес, ${rub(i.price_rub)}`)),
      h("td", { class: "wrap" }, CARD_STATUS[i.status] || i.status, i.reason && i.status !== "live" ? h("div", { class: "muted" }, i.reason) : "",
        i.error ? h("div", { class: "err" }, i.error) : "", i.need_upload ? h("div", { class: "muted" }, "правки уйдут в ближайшую выкладку") : ""),
      ...(withStats ? [h("td", {}, i.published_at ? when(i.published_at) : "—"), h("td", {}, num(s.views)), h("td", {}, num(s.contacts)),
        h("td", {}, s.spend != null ? rub(s.spend) : "—"),
        h("td", {}, s.cur_bid != null ? `${num(s.cur_bid)} ₽` : "—", i.bid_manual ? h("div", { class: "muted" }, "руками — не трогаем") : ""),
        h("td", {}, i.stage || "—")]
        : [h("td", {}, `${ready}/${i.photos.length || i.photos_planned}`), h("td", {}, i.publish_at ? full(i.publish_at) : when(i.created_at))]),
      h("td", { class: "act" }, acts));
  };
  return flatTable({ id: withStats ? "cards-live" : "cards-work", columns, items, row });
}

function cardsSettings(d, reload) {
  const c = d.settings;
  const n = (k, label, attrs = {}) => cardLbl(label, h("input", { name: k, type: "number", value: c[k], class: "cell-in", step: "any", ...attrs }));
  const t = (k, label, value) => cardLbl(label, h("input", { name: k, value, class: "cell-in wide" }), "grow");
  const f = h("form", { class: "card" }, h("h3", {}, "Настройки"),
    h("div", { class: "card-hint" }, "Списки — через запятую."),
    h("div", { class: "form-row" }, n("day_limit_usd", "Лимит на картинки в день, $"), n("test_photos", "Фото на тест", { min: 1, max: 5 }),
      n("full_photos", "Полный набор фото", { min: 1, max: 5 })),
    h("div", { class: "form-row" }, n("start_bid", "Старт, ₽"), n("start_hours", "Старт, часов"), n("t1_bid", "Есть отклик, ₽"), n("t1_views", "…просмотров больше"),
      n("t2_bid", "Разгон, ₽"), n("t2_views", "…просмотров от"), n("t2_contacts", "…контактов от")),
    h("div", { class: "form-row" }, n("stop_spend", "Снять без контактов: потрачено, ₽"), n("stop_hours", "…или часов"), n("handoff_sales", "Передать биддеру: продаж за 30 дней")),
    h("div", { class: "form-row" }, t("occasions", "Поводы", c.occasions.join(", ")), t("highlights", "Что выделить", c.highlights.join(", "))),
    h("div", { class: "form-row" }, ...d.shops.map((s) => t("city_" + s.code, `Города ${s.shop} (пусто — без адреса)`, (c.cities[s.shop] || [""]).join(", ")))),
    h("button", { class: "btn primary", type: "submit" }, "Сохранить настройки"));
  f.onsubmit = (e) => {
    e.preventDefault();
    const v = Object.fromEntries(new FormData(f)), out = {};
    const list = (s) => s.split(",").map((x) => x.trim()).filter(Boolean);
    for (const k of ["day_limit_usd", "test_photos", "full_photos", "start_bid", "start_hours", "t1_bid", "t1_views", "t2_bid", "t2_views", "t2_contacts",
      "stop_spend", "stop_hours", "handoff_sales"]) if (v[k] !== "" && +v[k] !== +c[k]) out[k] = +v[k];
    for (const k of ["occasions", "highlights"]) if (list(v[k]).join("|") !== c[k].join("|")) out[k] = list(v[k]);
    const cities = Object.fromEntries(d.shops.map((s) => [s.shop, v["city_" + s.code].split(",").map((x) => x.trim())]));
    if (JSON.stringify(cities) !== JSON.stringify(c.cities)) out.cities = cities;
    if (!Object.keys(out).length) return toast("Ничего не изменилось");
    cardsSave(out, reload);
  };
  return f;
}

function cardsUploads(d) {
  if (!d.uploads.length) return "";
  const ST = { sent: "идёт", done: "готово", failed: "не началась" };
  return h("details", { class: "card" }, h("summary", {}, "Выкладки фида"),
    flatTable({ id: "cards-up", items: d.uploads,
      columns: [{ label: "Когда", val: (u) => u.at }, { label: "Магазин", val: (u) => u.shop }, { label: "Статус", val: (u) => ST[u.status] || u.status },
        { label: "Объявлений в фиде", val: (u) => u.ads || 0 }, { label: "Новых", val: (u) => (u.new_keys || []).length },
        { label: "Снято", val: (u) => (u.removed_keys || []).length }],
      row: (u) => h("tr", {}, h("td", {}, full(u.at)), h("td", {}, u.shop), h("td", {}, ST[u.status] || u.status),
        h("td", {}, num(u.ads)), h("td", {}, num((u.new_keys || []).length)), h("td", {}, num((u.removed_keys || []).length))) }));
}

// ---------- правка действующих объявлений ----------
const ADS_OPEN = "cards-ads-open";
const ADS_EDIT_ST = { pending: "ждёт выкладки", sent: "ушла в Avito", done: "применена", failed: "не прошла" };
const ADS_FIELD = { title: "название", description: "описание", price: "цена", images: "фото" };

function cardsAds() {
  const box = h("div", {});
  const det = h("details", { class: "card ads-edit" },
    h("summary", {}, h("b", {}, "Действующие объявления"), h("span", { class: "muted" }, " — правка названия, цены, описания, фото и ставки")), box);
  let loaded = false;
  det.addEventListener("toggle", () => {
    try { localStorage.setItem(ADS_OPEN, det.open ? "1" : ""); } catch {}
    if (det.open && !loaded) { loaded = true; adsLoad(box); }
  });
  try { if (localStorage.getItem(ADS_OPEN)) det.open = true; } catch {}
  return det;
}

async function adsLoad(box, openId) {
  box.replaceChildren(h("div", { class: "empty" }, "Загрузка…"));
  let d;
  try { d = await api("/api/cards/ads"); } catch (e) { box.replaceChildren(h("div", { class: "empty" }, e.message)); return; }
  const editor = h("div", {});
  const q = h("input", { class: "cell-in cards-maxw260", placeholder: "поиск: название или номер" });
  const shop = cardSel("shop", [["", "Оба магазина"], ...Object.keys(d.next).map((s) => [s, s])], "");
  const list = h("div", {});
  const reopen = (id) => adsLoad(box, id);
  const draw = () => {
    const s = q.value.trim().toLowerCase();
    const items = d.items.filter((i) => (!shop.value || i.shop === shop.value) &&
      (!s || (i.title || "").toLowerCase().includes(s) || String(i.avito_id).includes(s)));
    list.replaceChildren(adsTable(items, (i) => adsEdit(i.avito_id, editor, reopen)));
  };
  q.oninput = draw; shop.onchange = draw;
  box.replaceChildren(
    h("div", { class: "card-hint" }, "Цена и ставка меняются в Avito сразу. Название, описание и фото уходят с фидом автозагрузки — " +
      "не чаще раза в час, в Avito уходит весь фид магазина; правки, сделанные прямо на сайте Avito, перезапишутся. ",
      Object.entries(d.next).map(([s, t]) => `${s}: ближайшая выкладка ${t}. `).join("")),
    ...d.errors.map((e) => h("div", { class: "err" }, e)),
    editor,
    h("div", { class: "form-row" }, q, shop, h("span", { class: "muted" }, `активных объявлений: ${d.items.length}`)),
    list);
  draw();
  if (openId) adsEdit(openId, editor, reopen);
}

function adsTable(items, onEdit) {
  return flatTable({ id: "ads-edit", items,
    columns: [{ label: "Объявление", val: (i) => i.title || "" }, { label: "Магазин", val: (i) => i.shop }, { label: "Цена", val: (i) => i.price ?? -1 },
      { label: "Ставка", val: (i) => i.bid ?? -1 }, { label: "Контакты за 7 дней", val: (i) => i.contacts7 }, { label: "Фото", val: (i) => i.photos },
      { label: "Правка", val: (i) => i.edit?.status || "" }, { label: "" }],
    row: (i) => h("tr", {},
      h("td", { class: "wrap cards-minw260" },
        i.url ? h("a", { href: i.url, target: "_blank", rel: "noopener" }, i.title || i.avito_id) : (i.title || i.avito_id),
        h("div", { class: "muted" }, `№${i.avito_id}`, i.card ? ` · новая карточка №${i.card}` : "",
          i.in_feed === false ? " · выложено на сайте вручную: только цена и ставка" : "")),
      h("td", {}, i.shop === "GameNonStop" ? "ГНС" : "Премиум"),
      h("td", {}, i.price != null ? rub(i.price) : "—"),
      h("td", {}, i.bid != null ? `${num(i.bid)} ₽` : i.mode === "auto" ? "автостратегия" : "—"),
      h("td", {}, num(i.contacts7)),
      h("td", {}, i.in_feed ? num(i.photos) : "—"),
      h("td", { class: "wrap" }, i.edit ? h("span", { class: "badge" + (i.edit.status === "failed" ? " bad" : i.edit.status === "done" ? "" : " warn"),
        title: i.edit.error || "" }, ADS_EDIT_ST[i.edit.status] || i.edit.status) : ""),
      h("td", { class: "act" }, h("button", { class: "btn small", onclick: () => onEdit(i) }, "Править"))) });
}

const readFile = (f) => new Promise((ok, bad) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = bad; r.readAsDataURL(f); });

async function adsEdit(id, box, reopen) {
  box.replaceChildren(h("div", { class: "card" }, "Загрузка объявления…"));
  box.scrollIntoView({ behavior: "smooth", block: "start" });
  let a;
  try { a = await api(`/api/cards/ads/${id}`); } catch (e) { box.replaceChildren(h("div", { class: "card err" }, e.message)); return; }
  const locked = !a.in_feed, card = a.card != null, photoEdit = !locked && !card;
  const title = h("input", { class: "cell-in wide cards-title", value: a.title || "", maxlength: 50 });
  const cnt = h("span", { class: "muted" });
  const count = () => { cnt.textContent = ` · ${title.value.length}/50`; };
  title.oninput = count; count();
  const price = h("input", { class: "cell-in cards-w140", type: "number", min: 1, step: 1, value: a.price ?? "" });
  const ed = cardEditor(a.description);

  // фото: порядок, убрать, добавить своё (первое — обложка)
  let imgs = a.images.map((x) => ({ ...x }));
  const photos = h("div", { class: "cards-photos ads-photos" });
  const file = h("input", { type: "file", accept: "image/jpeg,image/png,image/webp", multiple: true, hidden: true });
  const move = (n, k) => { [imgs[n], imgs[n + k]] = [imgs[n + k], imgs[n]]; drawPhotos(); };
  const drawPhotos = () => photos.replaceChildren(...imgs.map((x, n) => h("figure", {},
    h("img", { src: x.thumb, loading: "lazy", referrerpolicy: "no-referrer", alt: `фото ${n + 1}`,
      onerror: (e) => e.target.replaceWith(h("div", { class: "cards-ph" }, h("span", {}, "миниатюра не загрузилась — в Avito фото на месте",
        x.url ? [" · ", h("a", { href: x.url.replace(/^http:/, "https:"), target: "_blank", rel: "noopener noreferrer" }, "открыть")] : ""))) }),
    h("figcaption", {}, `${n + 1}${n === 0 ? " · обложка" : ""}`, photoEdit ? [
      n > 0 ? h("button", { class: "btn small", type: "button", title: "Левее", onclick: () => move(n, -1) }, "←") : "",
      n < imgs.length - 1 ? h("button", { class: "btn small", type: "button", title: "Правее", onclick: () => move(n, 1) }, "→") : "",
      h("button", { class: "btn small", type: "button", title: "Убрать фото", onclick: () => {
        if (imgs.length <= 1) return alert("Нужно хотя бы одно фото");
        imgs.splice(n, 1); drawPhotos();
      } }, "✕")] : ""))),
    photoEdit && imgs.length < 10 ? h("label", { class: "cards-ph ads-add" }, "+ Добавить фото", file) : "");
  file.onchange = async () => {
    for (const f of [...file.files].slice(0, 10 - imgs.length)) {
      try {
        const p = await api("/api/cards/ads/photo", { method: "POST", body: { shop: a.shop, data: await readFile(f) } });
        imgs.push({ photo: p.photo, thumb: p.thumb });
      } catch (e) { alert(`${f.name}: ${e.message}`); }
    }
    file.value = ""; drawPhotos();
  };
  drawPhotos();

  const save = async (ev) => {
    const btn = ev.currentTarget;
    const body = { price: price.value ? Math.round(+price.value) : null };
    if (!locked) Object.assign(body, { title: title.value, description: ed.value() });
    if (photoEdit) body.images = imgs.map((x) => x.photo ? { photo: x.photo } : { url: x.url });
    btn.disabled = true;
    try {
      const r = await api(`/api/cards/ads/${id}`, { method: "PUT", body });
      const parts = [];
      if (r.price === "сразу") parts.push("цена уже в Avito");
      if (r.price === "с фидом") parts.push("цену Avito через API не принял — уйдёт с фидом");
      if (r.feed.length) parts.push(`остальное уйдёт с фидом ${r.next}`);
      toast(parts.join("; ") || "Ничего не изменилось");
      reopen(id);
    } catch (e) { alert(e.message); btn.disabled = false; }
  };
  const cancel = async () => {
    if (!confirm("Отменить правку? В Avito останется как сейчас.")) return;
    try { await api(`/api/cards/ads/${id}/edit`, { method: "DELETE" }); toast("Правка отменена"); reopen(id); } catch (e) { alert(e.message); }
  };

  const b = a.bid;
  const bid = h("input", { class: "cell-in cards-w100", type: "number", min: b.min || 1, max: b.max || 500, step: 1, value: b.bid ?? "" });
  const setBid = async (ev) => {
    const v = +bid.value;
    if (!v) return alert("Введите ставку");
    if (!confirm(`Поставить ставку ${num(v)} ₽? Биддер дальше ведёт от неё.`)) return;
    const btn = ev.currentTarget; btn.disabled = true;
    try { await api(`/api/cards/ads/${id}/bid`, { method: "POST", body: { bid: v } }); toast("Ставка в Avito"); reopen(id); }
    catch (e) { alert(e.message); btn.disabled = false; }
  };
  const bidNow = b.bid != null ? `${num(b.bid)} ₽` : b.mode === "auto" ? "автостратегия Avito" : "без продвижения";

  const e = a.edit;
  const fields = e ? e.fields.map((f) => ADS_FIELD[f] || f).join(", ") : "";
  const state = !e ? "" : e.status === "pending" ? `Правка (${fields}) ждёт выкладки — уйдёт ${a.next}.`
    : e.status === "sent" ? `Правка (${fields}) ушла в Avito — ждём, пока он обработает фид.`
    : e.status === "done" ? `Правка (${fields}) применена ${when(e.done_at)}.${e.error ? " " + e.error : ""}`
    : `Правка (${fields}) не прошла: ${e.error || "ошибка выгрузки"}`;

  box.replaceChildren(h("div", { class: "card ads-editor" },
    h("h3", {}, a.url ? h("a", { href: a.url, target: "_blank", rel: "noopener" }, a.title || id) : (a.title || id),
      h("span", { class: "muted" }, `№${a.avito_id} · ${a.shop}`),
      h("button", { class: "btn small ads-close", type: "button", onclick: () => box.replaceChildren() }, "Закрыть")),
    locked ? h("div", { class: "card-hint" }, "Объявление выложено на сайте Avito вручную, его нет в автозагрузке — здесь меняются только цена и ставка.") : "",
    card ? h("div", { class: "card-hint" }, `Это новая карточка №${a.card}: текст и цена правятся здесь, фото — в её блоке ниже («Перерисовать», «Догрузить фото»).`) : "",
    state ? h("div", { class: e.status === "failed" ? "err" : "card-hint ads-state" }, state,
      e.status === "pending" ? h("button", { class: "btn small", type: "button", onclick: cancel }, "Отменить правку") : "") : "",
    locked ? "" : photos,
    h("div", { class: "cards-text one" },
      locked ? "" : cardLbl(h("span", {}, "Название", cnt), title),
      cardLbl("Цена, ₽", price),
      locked ? "" : cardDescBox(ed)),
    h("div", { class: "form-row cards-acts" }, h("button", { class: "btn primary", type: "button", onclick: save }, "Сохранить")),
    h("div", { class: "form-row cards-acts ads-bid" }, h("b", {}, "Ставка, ₽"), bid,
      h("button", { class: "btn small", type: "button", onclick: setBid }, "Поставить"),
      h("span", { class: "muted" }, `сейчас ${bidNow}`, b.rec ? ` · рекомендует Avito ${num(b.rec)} ₽` : "",
        b.min && b.max ? ` · Avito принимает ${num(b.min)}–${num(b.max)} ₽` : ""))));
}
