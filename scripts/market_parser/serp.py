"""Снимок выдачи Avito: позиции, продавцы, цены, продвижение. Страницы по очереди, пока не найдены нужные продавцы.
Проверку (капчу) не проходим: увидели — останавливаемся."""
import asyncio, json, random, sys, time
from cdp import Tab

EXTRACT = r"""
[...document.querySelectorAll('[data-marker="item"]')].map(e => {
  const s = e.querySelector('a[href*="/brands/"], a[href*="/user/"]');
  return {
    id: +e.dataset.itemId,
    xl: e.hasAttribute('data-is-xl') && e.dataset.isXl !== 'false',
    title: e.querySelector('[data-marker="item-title"]')?.title || '',
    price: +(e.querySelector('meta[itemprop="price"]')?.content || 0),
    promoted: /Продвинуто/.test(e.innerText),
    seller: s?.querySelector('p')?.innerText || '',
    seller_url: (s?.getAttribute('href') || '').split('?')[0],
    reviews: e.querySelector('[data-marker="seller-info/summary"]')?.innerText || '',
  };
})
"""


async def snapshot(url: str, want: list[str], max_pages: int = 6) -> dict:
    t = await Tab.open()
    items, pages = [], 0
    for p in range(1, max_pages + 1):
        await t.goto(url + (f"&p={p}" if p > 1 else ""), wait=random.uniform(10, 14))
        title = await t.js("document.title") or ""
        if "Доступ ограничен" in title or await t.js("!!document.querySelector('iframe[src*=captcha], #h-captcha')"):
            return {"url": url, "blocked": True, "page": p, "items": items}
        found = await t.js(EXTRACT) or []
        for i, it in enumerate(found):
            it["pos"] = len(items) + i + 1
            it["page"] = p
        items += found
        pages = p
        sellers = {it["seller"].lower() for it in items}
        if p >= 2 and all(w.lower() in sellers for w in want):
            break
        await asyncio.sleep(random.uniform(8, 15))
    return {"url": url, "blocked": False, "pages": pages, "at": time.strftime("%Y-%m-%d %H:%M:%S"), "items": items}


if __name__ == "__main__":
    url = sys.argv[1]
    want = sys.argv[2].split(",") if len(sys.argv) > 2 else []
    print(json.dumps(asyncio.run(snapshot(url, want)), ensure_ascii=False))
