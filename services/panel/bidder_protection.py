"""Read-only leader protection for a bidder launch and its apply recheck.

``ready=False`` means that no bid may be changed for the shop. A missing
leader is never interpreted as an empty exclusion list. The one SQL statement
reads inventory, statistics and their availability from one PostgreSQL snapshot.
"""
from datetime import datetime, time, timedelta, timezone


MSK = timezone(timedelta(hours=3))
ADS_MAX_AGE = timedelta(hours=6)       # The inventory normally refreshes every 3 hours.
TODAY_MAX_AGE = timedelta(hours=3)     # Today's successful measurements normally run every 30 minutes.


LEADER_SQL = """
WITH active AS (
    SELECT item_id, updated_at FROM panel.avito_ads
    WHERE shop=$1 AND status='active'
), daily AS (
    SELECT day, item_id, views FROM panel.avito_items_daily
    WHERE shop=$1 AND day >= $2::date AND day < $3::date
), inventory AS (
    SELECT count(*) AS active_count, max(updated_at) AS ads_updated_at,
           min(updated_at) AS oldest_ad_updated_at FROM active
), availability AS (
    SELECT count(DISTINCT day) FILTER (WHERE views IS NOT NULL AND views >= 0) AS item_days,
           count(*) FILTER (WHERE (views IS NULL OR views < 0)
               AND item_id IN (SELECT item_id FROM active)) AS invalid_item_views
    FROM daily
), shop_days AS (
    SELECT count(*) FILTER (WHERE views IS NOT NULL AND views >= 0) AS shop_days,
           count(*) FILTER (WHERE views IS NULL OR views < 0) AS invalid_shop_views
    FROM panel.avito_daily WHERE shop=$1 AND day >= $2::date AND day < $3::date
), recent_run AS (
    SELECT max(at) AS last_today_at FROM panel.avito_intraday_runs
    WHERE shop=$1 AND at >= $5::timestamptz AND at <= $4::timestamptz
), totals AS (
    SELECT item_id, sum(views)::bigint AS views FROM daily GROUP BY item_id
)
SELECT a.item_id, coalesce(t.views, 0)::bigint AS views,
       i.active_count, i.ads_updated_at, i.oldest_ad_updated_at,
       v.item_days, v.invalid_item_views, s.shop_days, s.invalid_shop_views,
       r.last_today_at
FROM inventory i CROSS JOIN availability v CROSS JOIN shop_days s CROSS JOIN recent_run r
LEFT JOIN active a ON true LEFT JOIN totals t ON t.item_id=a.item_id
ORDER BY a.item_id
"""


def _result(period, reason, *, ready=False, ids=None, views=None):
    return {"ready": ready, "ids": ids or [], "reason": reason, "period": period, "views": views}


def _aware(value):
    return isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is not None


async def protected_leader(d, shop: str, now: datetime, period: str) -> dict:
    """Protect every active ad tied for the most views in the requested period.

    ``7d`` comprises the previous seven complete Moscow calendar days;
    ``today`` is the current Moscow day, backed by a recent successful run.
    Daily item statistics are sparse (zero-only rows are not stored), so
    absent item rows can be zero only after shop-level availability checks.
    Explicit NULL counters are always unknown and fail the protection check.
    """
    if not isinstance(period, str) or period not in ("7d", "today"):
        return _result(period if isinstance(period, str) else None, "Неизвестный период защиты лидера")
    if not _aware(now):
        return _result(period, "Для защиты лидера требуется время с часовым поясом")
    if not isinstance(shop, str) or not shop:
        return _result(period, "Магазин для защиты лидера не задан")
    today = now.astimezone(MSK).date()
    start, stop = (today - timedelta(days=7), today) if period == "7d" else (today, today + timedelta(days=1))
    midnight = datetime.combine(today, time.min, tzinfo=MSK)
    try:
        rows = await d.fetch(LEADER_SQL, shop, start, stop, now, midnight)
    except Exception:
        # Database exception messages can contain connection details.
        return _result(period, "Не удалось прочитать данные для защиты лидера")
    if not rows:
        return _result(period, "Нет данных для определения защищённого лидера")
    meta = rows[0]
    if not meta["active_count"]:
        return _result(period, "Нет актуального списка активных объявлений")
    latest, oldest = meta["ads_updated_at"], meta["oldest_ad_updated_at"]
    if (not _aware(latest) or not _aware(oldest) or latest > now or oldest > latest
            or now - latest > ADS_MAX_AGE or now - oldest > ADS_MAX_AGE):
        return _result(period, "Список активных объявлений устарел или обновлён не полностью")
    if meta["invalid_item_views"]:
        return _result(period, "У активных объявлений есть неизвестные просмотры")
    if period == "7d":
        if meta["shop_days"] != 7 or meta["invalid_shop_views"] or meta["item_days"] != 7:
            return _result(period, "Нет статистики за все семь полных дней МСК")
    else:
        last = meta["last_today_at"]
        if not _aware(last) or last < midnight or last > now or now - last > TODAY_MAX_AGE:
            return _result(period, "Сегодняшняя статистика не подтверждена свежим сбором")
        if meta["item_days"] != 1:
            return _result(period, "Нет сегодняшних просмотров для определения лидера")
    values = {}
    for row in rows:
        identifier, views = row["item_id"], row["views"]
        if (type(identifier) is not int or identifier <= 0 or identifier in values
                or type(views) is not int or views < 0):
            return _result(period, "Некорректные данные объявлений для защиты лидера")
        values[identifier] = views
    if len(values) != meta["active_count"]:
        return _result(period, "Список кандидатов в лидеры неполный")
    maximum = max(values.values(), default=0)
    if maximum <= 0:
        return _result(period, "За выбранный период нет лидера с положительными просмотрами", views=0)
    ids = sorted(identifier for identifier, views in values.items() if views == maximum)
    label = "семь полных дней МСК" if period == "7d" else "сегодня"
    reason = f"Защищён лидер по просмотрам за {label}: {maximum}"
    if len(ids) > 1:
        reason += f"; равенство у {len(ids)} объявлений — защищены все"
    return _result(period, reason, ready=True, ids=ids, views=maximum)
