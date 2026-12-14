"""Сборщик выдачи Avito (08.12) — работает на отдельном VPS, шлёт снимки в кабинет Макса (services/panel/market.py).

Один браузер, одна вкладка, страницы по очереди с паузой PAUSE — быстрее не разгоняем. Что собирать, решает очередь
по приоритету (меньше — важнее); не успеваем — реже выходят просмотры и города, позиции Москвы не страдают:
  0 — позиции Москвы, 7 запросов: каждые 10 мин первая страница (топ-50); раз в час — дальше, пока не увидим оба
      магазина, не больше MAX_PAGES страниц;
  1 — просмотры объявлений топ-30 по последним снимкам Москвы, раз в час;
  2 — позиции в 5 городах, 7 запросов, раз в 3 часа (правило то же, что у часового снимка Москвы);
  3 — отзывы конкурентов и наши — раз в сутки (00:30 МСК); карточки продавцов — раз в неделю (пн 03:00 МСК).
Проверку (капчу) не проходим. Avito закрыл IP («Доступ ограничен») — ждём 15 мин, потом 30, 60, до 2 ч, и пробуем
одной страницей; темп после каждого блока × 1,5 (не больше × 4), через 6 ч без блоков понемногу возвращаем. 08.12:
~145 страниц за 31 мин (Москва до 3 стр. + просмотры топ-30) — блок, снялся сам за ~3 мин. Короткий блок — только в
журнал; не снялся за 15 мин — в кабинет (status), там сообщение админам, и снова, когда снимется.
Кабинет недоступен — снимки копятся в spool.jsonl и уходят позже.

    python3 runner.py            # работать
    python3 runner.py --once     # один круг: позиции Москвы + просмотры (проверка)"""
import asyncio
import hashlib
import heapq
import itertools
import json
import logging
import os
import random
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from cdp import Tab
from serp import EXTRACT

HERE = Path(__file__).parent
MSK = timezone(timedelta(hours=3))
QUERIES = ["Xbox Game Pass Ultimate", "Гейм пасс", "Геймпасс", "Подписка гейм пасс ультимейт",
           "Game Pass Ultimate 12 месяцев", "Game Pass Ultimate 6 месяцев", "Продление Game Pass Ultimate"]
CITIES = ["sankt-peterburg", "ekaterinburg", "kazan", "krasnodar", "voronezh"]
OURS = {"/brands/137i": "GameNonStop", "/brands/14161c8ce57f651fe306b00ae8d98fda": "PREMIUM MARKET"}
RIVALS = {"/brands/e11e8e45511548fe57a02cce78a54f1e": "INFINITY SHOP", "/brands/5bb49dff8b188a2fbf3896bbe2e1066c": "RemyPlays",
          "/brands/trustcoshop": "TrustCo", "/brands/b1b27f8281d12c3deeca670590b599c1": "SIBA SHOP",
          "/brands/008e0b025e4519ea9596d068c3f2b1eb": "MoonlightStore",
          "/brands/479f7e5a59487f71f92d3b6cdf6fa659": "malinka gameshop", "/brands/i224623163": "GAMEPASSULTIMATE"}
TOP, KEEP, MAX_PAGES = 30, 50, 3
PAUSE = (7, 13)
EVERY = {"msk": 600, "msk_deep": 3600, "views": 3600, "cities": 3 * 3600}
SPOOL = HERE / "spool.jsonl"
MONTHS = {m: i + 1 for i, m in enumerate("января февраля марта апреля мая июня июля августа сентября октября ноября "
                                          "декабря".split())}
log = logging.getLogger("market")

SERP_READY = ("!!document.querySelector('[data-marker=\"item\"]') || /Доступ ограничен/.test(document.title) || "
              "!!document.querySelector('iframe[src*=captcha], #h-captcha') || /ничего не найдено/i.test(document.body.innerText)")
ITEM_READY = ("!!document.querySelector('[data-marker=\"item-view/total-views\"]') || /Доступ ограничен/.test(document.title) || "
              "/Объявление (закрыто|снято|не посмотреть)|Ошибка 404/.test(document.body.innerText + document.title)")
PAGE_READY = "document.readyState === 'complete'"
ITEM = r"""(() => {
  const t = s => document.querySelector(s)?.innerText || '';
  const body = document.body.innerText;
  return {total: t('[data-marker="item-view/total-views"]'), today: t('[data-marker="item-view/today-views"]'),
          reply: (body.match(/Отвечает[^\n]{0,40}/) || [''])[0],
          closed: !document.querySelector('[data-marker="item-view/total-views"]') &&
                  /Объявление (закрыто|снято|не посмотреть)|Ошибка 404/.test(body + document.title),
          badges: [...document.querySelectorAll('[data-marker^="badge-title-"]')].map(b => b.innerText.trim())};
})()"""
SELLER = r"""(() => {
  const body = document.body.innerText;
  const g = re => (body.match(re) || [, ''])[1].trim();
  return {name: document.querySelector('h1')?.innerText || '',
          since: g(/На Авито с ([^∙\n]+)/), subscribers: g(/([\d\s ]+)\s+подписчик/),
          score: document.querySelector('[data-marker="profile/score"]')?.innerText || '',
          reviews: document.querySelector('[data-marker="profile/summary"]')?.innerText || '',
          active: g(/Активные\s*([\d\s ]+)/), done: g(/Завершённые\s*([\d\s ]+)/)};
})()"""
REVIEWS = r"""[...document.querySelectorAll('[data-marker^="review("][data-marker$="/body"]')].map(b => {
  const i = b.dataset.marker.match(/review\((\d+)\)/)[1];
  const q = k => document.querySelector(`[data-marker="review(${i})/${k}"]`);
  return {who: q('header/title')?.innerText || '', sub: q('header/subtitle')?.innerText || '',
          stage: q('stage')?.innerText || '', body: b.innerText,
          score: +(q('score')?.querySelector('meta[itemprop="ratingValue"]')?.content || 0)};
})"""


class Blocked(Exception):
    pass


def num(s) -> int | None:
    d = re.sub(r"\D", "", str(s or ""))
    return int(d) if d else None


def score(s) -> float | None:
    m = re.search(r"\d+[,.]\d+|\d+", s or "")
    return float(m[0].replace(",", ".")) if m else None


def review_day(sub: str, today: date) -> date | None:
    """«сегодня · Покупатель», «вчера», «6 декабря», «29 ноября 2025» → дата."""
    s = sub.split("·")[0].strip().lower()
    if s.startswith("сегодня"):
        return today
    if s.startswith("вчера"):
        return today - timedelta(days=1)
    m = re.match(r"(\d{1,2}) (\w+)(?: (\d{4}))?", s)
    if not m or m[2] not in MONTHS:
        return None
    d = date(int(m[3]) if m[3] else today.year, MONTHS[m[2]], int(m[1]))
    return d.replace(year=d.year - 1) if not m[3] and d > today else d


def keep(items: list[dict]) -> list[dict]:
    """В кабинет: места до KEEP все, дальше — только наши и конкуренты."""
    return [i for i in items if i["pos"] <= KEEP or i["seller_url"] in OURS or i["seller_url"] in RIVALS]


def serp_url(city: str, q: str, page: int = 1) -> str:
    return f"https://www.avito.ru/{city}?q={urllib.parse.quote_plus(q.lower())}" + (f"&p={page}" if page > 1 else "")


class Cabinet:
    def __init__(self):
        self.url, self.token = os.environ.get("MARKET_URL", "").rstrip("/"), os.environ.get("MARKET_TOKEN", "")

    def _post(self, path: str, body: dict) -> None:
        req = urllib.request.Request(f"{self.url}/{path}", data=json.dumps(body, ensure_ascii=False, default=str).encode(),
                                     method="POST", headers={"Content-Type": "application/json", "X-Market-Token": self.token})
        with urllib.request.urlopen(req, timeout=20) as r:
            r.read()

    def send(self, path: str, body: dict) -> None:
        try:
            self.flush()
            self._post(path, body)
        except Exception as e:
            log.warning("кабинет недоступен (%s) — в очередь: %s", e, path)
            with SPOOL.open("a") as f:
                f.write(json.dumps({"path": path, "body": body}, ensure_ascii=False, default=str) + "\n")

    def flush(self) -> None:
        if not SPOOL.exists():
            return
        rows = [json.loads(x) for x in SPOOL.read_text().splitlines() if x.strip()]
        left = []
        for i, r in enumerate(rows):
            try:
                self._post(r["path"], r["body"])
            except Exception:
                left = rows[i:]
                break
        SPOOL.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in left))
        if left:
            raise RuntimeError(f"в очереди ещё {len(left)}")


class Collector:
    def __init__(self, tab: Tab, cab: Cabinet):
        self.t, self.cab = tab, cab
        self.queue, self.queued, self.seq = [], set(), itertools.count()
        self.top: dict[str, list[int]] = {}       # запрос → объявления топ-30 последнего снимка Москвы
        self.next = {k: 0.0 for k in EVERY}
        self.daily: dict[str, date] = {}
        self.pages = 0
        self.slow, self.calm_since = 1.0, time.time()      # множитель пауз и с какого момента без блоков
        self.blocked_at, self.wait, self.told = None, 0, False

    def put(self, prio: int, unit: tuple) -> None:
        if unit not in self.queued:
            self.queued.add(unit)
            heapq.heappush(self.queue, (prio, next(self.seq), unit))

    def plan(self, now: float) -> None:
        if now >= self.next["msk"]:
            deep = now >= self.next["msk_deep"]
            for q in QUERIES:
                self.put(0, ("serp", "moskva", q, deep))
            self.next["msk"] = now + EVERY["msk"]
            if deep:
                self.next["msk_deep"] = now + EVERY["msk_deep"]
        if now >= self.next["views"] and len(self.top) == len(QUERIES):   # просмотры — когда есть топ всех запросов
            for iid in sorted({i for ids in self.top.values() for i in ids}):
                self.put(1, ("view", iid))
            self.next["views"] = now + EVERY["views"]
        if now >= self.next["cities"]:
            for c in CITIES:
                for q in QUERIES:
                    self.put(2, ("serp", c, q, True))
            self.next["cities"] = now + EVERY["cities"]
        msk = datetime.now(MSK)
        if (msk.hour, msk.minute) >= (0, 30) and self.daily.get("reviews") != msk.date():
            self.daily["reviews"] = msk.date()
            for su in [*OURS, *RIVALS]:
                self.put(3, ("reviews", su))
        week = msk.date() - timedelta(days=msk.weekday())
        if msk.hour >= 3 and self.daily.get("sellers") != week:
            self.daily["sellers"] = week
            for su in [*OURS, *RIVALS]:
                self.put(3, ("seller", su))

    async def load(self, url: str, ready: str) -> None:
        await self.t.load(url, ready)
        self.pages += 1
        if "Доступ ограничен" in (await self.t.js("document.title") or "") or \
                await self.t.js("!!document.querySelector('iframe[src*=captcha], #h-captcha')"):
            raise Blocked(url)

    async def serp(self, city: str, q: str, deep: bool) -> None:
        at, items, total, pages = datetime.now(timezone.utc), [], None, 0
        for p in range(1, (MAX_PAGES if deep else 1) + 1):
            if p > 1:
                await asyncio.sleep(random.uniform(*PAUSE))
            await self.load(serp_url(city, q, p), SERP_READY)
            if p == 1:
                total = num(await self.t.js("document.querySelector('[data-marker=\"page-title/count\"]')?.innerText"))
            found = await self.t.js(EXTRACT) or []
            for i, it in enumerate(found):
                it["pos"] = len(items) + i + 1
            items += found
            pages = p
            seen = {i["seller_url"] for i in items}
            if len(items) >= TOP and all(s in seen for s in OURS) or len(found) < 40:
                break
        if city == "moskva":
            self.top[q] = [i["id"] for i in items[:TOP]]
        self.cab.send("serp", {"at": at, "city": city, "query": q, "pages": pages, "total": total,
                               "items": [{k: i[k] for k in ("pos", "id", "seller", "seller_url", "title", "price",
                                                            "promoted", "xl")} for i in keep(items)]})

    async def view(self, iid: int) -> None:
        await self.load(f"https://www.avito.ru/{iid}", ITEM_READY)
        d = await self.t.js(ITEM) or {}
        self.cab.send("views", {"at": datetime.now(timezone.utc), "rows": [{
            "item_id": iid, "total": num(d.get("total")), "today": num(d.get("today")) or (None if d.get("closed") else 0),
            "reply": (d.get("reply") or "")[:100], "badges": (d.get("badges") or [])[:20], "closed": bool(d.get("closed"))}]})

    async def seller(self, su: str) -> None:
        await self.load("https://www.avito.ru" + su, PAGE_READY)
        d = await self.t.js(SELLER) or {}
        self.cab.send("sellers", {"at": datetime.now(timezone.utc), "rows": [{
            "seller_url": su, "name": (d.get("name") or OURS.get(su) or RIVALS.get(su, ""))[:200], "since": d.get("since", "")[:60],
            "subscribers": num(d.get("subscribers")), "score": score(d.get("score")), "reviews": num(d.get("reviews")),
            "active": num(d.get("active")), "done": num(d.get("done"))}]})

    async def reviews(self, su: str) -> None:
        """Отзывы за вчера и сегодня (сначала новые): листаем, пока не дойдём до позавчера, не больше 6 раз."""
        await self.load("https://www.avito.ru" + su, PAGE_READY)
        await self.t.js("[...document.querySelectorAll('button')].find(e => /^Отзывы/.test(e.innerText.trim()))?.click()")
        await asyncio.sleep(5)
        today = datetime.now(MSK).date()
        rows = []
        for _ in range(6):
            rows = await self.t.js(REVIEWS) or []
            days = [review_day(r["sub"], today) for r in rows]
            if not rows or any(d and d < today - timedelta(days=1) for d in days):
                break
            await self.t.js("window.scrollBy(0, document.body.scrollHeight)")
            await asyncio.sleep(random.uniform(3, 5))
        out = []
        for r in rows:
            d = review_day(r["sub"], today)
            if not d or d < today - timedelta(days=1):
                continue
            key = hashlib.sha256(f"{su}|{r['who']}|{d}|{r['stage']}|{r['body']}".encode()).hexdigest()[:32]
            title = re.sub(r"^Сделка состоялась\s*·\s*", "", r["stage"]).strip()
            out.append({"seller_url": su, "key": key, "day": d, "item_title": title[:300],
                        "score": r["score"] if 1 <= r["score"] <= 5 else None})
        if out:
            self.cab.send("reviews", {"rows": out})

    async def run_unit(self, unit: tuple) -> None:
        kind, *args = unit
        await getattr(self, kind)(*args)

    async def loop(self, once: bool = False) -> None:
        while True:
            self.plan(time.time())
            if not self.queue:
                if once:
                    return
                await asyncio.sleep(5)
                continue
            prio, _, unit = heapq.heappop(self.queue)
            self.queued.discard(unit)
            t0 = time.time()
            try:
                await self.run_unit(unit)
            except Blocked as e:
                if once:
                    raise
                self.put(prio, unit)
                await self.on_block(e)
                continue
            except Exception:
                log.exception("не собрал %s", unit)
            if self.blocked_at:
                self.on_unblock()
            if self.slow > 1 and time.time() - self.calm_since > 6 * 3600:
                self.slow, self.calm_since = max(1.0, self.slow / 1.25), time.time()
            log.info("%s %.0f с, в очереди %d, темп ×%.2f", unit, time.time() - t0, len(self.queue), self.slow)
            await asyncio.sleep(random.uniform(*PAUSE) * self.slow)

    async def on_block(self, e: Blocked) -> None:
        if not self.blocked_at:
            self.blocked_at, self.wait = time.time(), 15 * 60
            self.slow = min(4.0, self.slow * 1.5)
            self.told = False
            log.error("Avito закрыл IP на %s после %d страниц — ждём, темп ×%.2f", e, self.pages, self.slow)
        else:
            if not self.told:
                self.told = True
                self.cab.send("status", {"state": "blocked", "detail": f"держится больше 15 мин; парсер ждёт и пробует "
                                                                        f"снова, темп ×{self.slow:.2f}"})
            self.wait = min(self.wait * 2, 2 * 3600)
        await asyncio.sleep(self.wait)

    def on_unblock(self) -> None:
        mins = (time.time() - self.blocked_at) / 60
        log.info("блок снят через %.0f мин", mins)
        if self.told:
            self.cab.send("status", {"state": "ok", "detail": f"блок снят через {mins:.0f} мин"})
        self.blocked_at, self.calm_since = None, time.time()


def load_env() -> None:
    for line in (HERE / ".env").read_text().splitlines() if (HERE / ".env").exists() else []:
        k, _, v = line.partition("=")
        if k.strip() and not k.startswith("#"):
            os.environ.setdefault(k.strip(), v.strip())


async def main(once: bool) -> int:
    load_env()
    cab = Cabinet()
    t = await Tab.open()
    col = Collector(t, cab)
    if once:   # проверка: один снимок Москвы (до обоих магазинов) и просмотры его топ-30
        col.daily.update(reviews=datetime.now(MSK).date(), sellers=datetime.now(MSK).date() - timedelta(
            days=datetime.now(MSK).weekday()))
        col.next.update(cities=float("inf"))
        col.plan(time.time())
        col.next.update(msk=float("inf"), msk_deep=float("inf"))
    try:
        cab.send("status", {"state": "ok"})
        await col.loop(once)
        return 0
    except Blocked as e:   # только --once: проверка закончилась блоком
        log.error("Avito закрыл IP на %s после %d страниц", e, col.pages)
        return 1
    finally:
        await t.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    sys.exit(asyncio.run(main("--once" in sys.argv)))
