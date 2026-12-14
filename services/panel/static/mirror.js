// Копия кабинета в бакете Яндекса, только просмотр (services/panel/mirror.py). Подключается только там и первым: app.js и
// dash.js видят window.MIRROR и берут ответы отсюда. Ключ — в ссылке после «#k=», запоминается в этом браузере.
"use strict";
(() => {
  const KEY = "panel-mirror-key", FRESH = 5 * 60 * 1000;
  let key = (/^#k=([\w-]{43})/.exec(location.hash) || [])[1];
  try { if (key) localStorage.setItem(KEY, key); else key = localStorage.getItem(KEY); } catch {}
  document.documentElement.classList.add("mirror");

  let data = null, at = 0, wait = null;
  const bytes = (s) => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
  async function load() {
    const r = await fetch("data.bin", { cache: "no-store" });
    if (!r.ok) throw new Error("данные ещё не загружены, зайдите через 15 минут");
    const buf = new Uint8Array(await r.arrayBuffer());
    const k = await crypto.subtle.importKey("raw", bytes(key), "AES-GCM", false, ["decrypt"]);
    let zip;
    try { zip = await crypto.subtle.decrypt({ name: "AES-GCM", iv: buf.slice(0, 12) }, k, buf.slice(12)); }
    catch { throw new Error("ссылка устарела — возьмите новую в полном кабинете (значок телефона)"); }
    const text = await new Response(new Blob([zip]).stream().pipeThrough(new DecompressionStream("gzip"))).text();
    data = JSON.parse(text); at = Date.now();
    const [y, m, d] = data.today.split("-").map(Number);
    window.MIRROR_TODAY = new Date(y, m - 1, d);
    banner();
  }
  async function fresh() {
    if (data && Date.now() - at < FRESH) return;
    wait = wait || load().finally(() => { wait = null; });
    try { await wait; } catch (e) { if (!data) throw e; }      // не обновилось — показываем прежнее, время в строке сверху
  }
  function banner() {
    let b = document.getElementById("mirror-note");
    if (!b) { b = document.createElement("div"); b.id = "mirror-note"; document.body.prepend(b); }
    const t = new Date(data.at), old = Date.now() - t > 45 * 60 * 1000;
    b.className = old ? "old" : "";
    b.textContent = `Только просмотр · данные на ${t.toLocaleString("ru-RU", { timeZone: "Europe/Moscow", day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" })} МСК`
      + (old ? " — давно не обновлялись" : "");
  }
  function stop(text) {
    const box = document.createElement("div"), card = document.createElement("div");
    box.className = "login"; card.className = "login-card"; card.textContent = text;
    box.append(card); document.body.replaceChildren(box);
    return new Promise(() => {});
  }
  const name = (path) => {
    const u = new URL(path, "https://x"), q = [...u.searchParams].filter(([, v]) => v !== "").sort(([a], [b]) => (a < b ? -1 : 1));
    return u.pathname + (q.length ? "?" + q.map(([k, v]) => `${k}=${v}`).join("&") : "");
  };
  window.MIRROR = async (path, opts) => {
    if ((opts.method || "GET") !== "GET") throw new Error("Здесь только просмотр. Изменить можно в полном кабинете");
    if (path === "/api/me") {
      if (!key) return stop("Откройте копию по ссылке из полного кабинета: значок телефона внизу меню.");
      try { await fresh(); } catch (e) { return stop("Не получилось открыть: " + e.message); }
      return { login: "mirror", name: "Только просмотр", must_change: false, mail_domain: "" };
    }
    await fresh();
    const r = data.answers[name(path)];
    if (r === undefined) throw new Error("Этого нет в копии — откройте полный кабинет");
    return structuredClone(r);
  };
})();
