"""Conservative, read-only market evidence for bidder rules; no bid decisions here.

SERP completeness is inferred from the configured 60 groups and all positions 1..30.
The parser starts each full round with Moscow / the first configured query. We use
that explicit anchor instead of mixing individually-latest snapshots from two runs.
Public view counters are global per listing: neither city nor query gets its own
copy of a counter. They are an observational demand proxy, not sales attribution.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import math
import re

MSK = timezone(timedelta(hours=3))
HISTORY = timedelta(hours=4)
FRESH = timedelta(minutes=45)
MAX_ROUND_SPAN = timedelta(minutes=15)
MIN_SPAN = timedelta(minutes=20)
MAX_POSITION_SPAN = timedelta(minutes=90)
MIN_INTERVAL = timedelta(minutes=5)
MAX_INTERVAL = timedelta(minutes=45)
COUNTER_WINDOW = timedelta(minutes=15)
MIN_COHORT = 5
MIN_BASELINE_VIEWS = 5
MAX_ITEMS = 2000


def _scope():
    # Lazy import keeps the analysis helper stdlib-only and independent of config/.env.
    from services.panel.market import TARGET_QUERIES, CITY, RIVALS, OURS
    return list(TARGET_QUERIES), list(CITY), set(RIVALS), set(OURS)


def _date(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("aware_timestamp_required")
    return value.astimezone(timezone.utc)


def _iso(value):
    return value.isoformat() if value is not None else None


def _counter(value):
    return type(value) is int and value >= 0


def _subscription(title):
    text = (title or "").casefold().replace("ё", "е")
    if re.search(r"playstation|play\s*station|\bps\s*[345]\b|ps\s*plus|плейст[еэ]йш|roblox|роблокс|robux|blox\s*fruits", text):
        return False
    if re.search(r"только\s*(пк|pc)\b|\(\s*на\s*(пк|pc)\s*\)", text):
        return False
    game_pass = bool(re.search(r"game\s*pass|г[еэ]йм\s*пас", text))
    return game_pass or bool(re.search(r"xbox|икс\s*бокс", text) and re.search(r"подписк|продлен|subscription", text))


def _rounds(snapshots, now, queries, cities):
    expected = {(city, query) for city in cities for query in queries}
    anchor = ("moskva", queries[0])
    rounds, current = [], None
    for source in sorted(snapshots, key=lambda x: (_date(x["at"]), x["id"])):
        row = dict(source, at=_date(source["at"]))
        key = row["city"], row["query"]
        if key not in expected or not now - HISTORY <= row["at"] <= now:
            continue
        if key == anchor:
            if current:
                rounds.append(current)
            current = {"groups": {}, "rows": [], "duplicates": [], "start": row["at"], "end": row["at"]}
        if current is None:
            continue  # history window can start in the middle of an old round
        if key in current["groups"]:
            current["duplicates"].append(key)
        current["groups"][key] = row
        current["rows"].append(row)
        current["end"] = row["at"]
    if current:
        rounds.append(current)
    for round_ in rounds:
        round_["metadata_complete"] = (set(round_["groups"]) == expected and not round_["duplicates"]
                                       and round_["end"] - round_["start"] <= MAX_ROUND_SPAN)
    return rounds


def _hold(reason, audit=None):
    return {"ready": False, "reason": reason, "position_lost": False, "position_top": False,
            "position_stable": False, "demand_ratio": None, "demand_confirmed": False,
            "cohort_size": 0, "today": None, "today_observed_at": None, "audit": audit or {}}


def _cohort(rounds, segments, by_snapshot, rivals):
    candidates = []
    for round_ in rounds:
        found = set()
        for segment in segments:
            for row in by_snapshot[round_["groups"][segment]["id"]]:
                if 1 <= row["pos"] <= 30 and row.get("seller_url") in rivals and _subscription(row.get("title")):
                    found.add(row["item_id"])
        candidates.append(found)
    return set.intersection(*candidates) if candidates else set()


def _demand(rounds, segments, by_snapshot, views, rivals, now):
    """Use exactly the same unique IDs across all adjacent counter intervals."""
    candidates = _cohort(rounds, segments, by_snapshot, rivals)
    series, excluded = {}, defaultdict(int)
    for identifier in sorted(candidates):
        history = views.get(identifier, [])
        selected = []
        for index, round_ in enumerate(rounds):
            end = min(round_["end"] + COUNTER_WINDOW, now)
            next_start = rounds[index + 1]["start"] if index + 1 < len(rounds) else None
            sample = next((r for r in history if round_["end"] <= r["at"] <= end
                           and (next_start is None or r["at"] < next_start)), None)
            if sample is None:
                break
            selected.append(sample)
        if len(selected) != len(rounds):
            excluded["missing_round_counter"] += 1
            continue
        if any(not _counter(r.get("total")) or r.get("closed") for r in selected):
            excluded["invalid_or_closed_counter"] += 1
            continue
        relevant = [r for r in history if selected[0]["at"] <= r["at"] <= selected[-1]["at"]]
        known = [r for r in relevant if _counter(r.get("total"))]
        if any(b["total"] < a["total"] for a, b in zip(known, known[1:])):
            excluded["counter_reset"] += 1
            continue
        gaps = [b["at"] - a["at"] for a, b in zip(selected, selected[1:])]
        if any(not MIN_INTERVAL <= gap <= MAX_INTERVAL for gap in gaps) or max(gaps) / min(gaps) > 1.5:
            excluded["incomparable_intervals"] += 1
            continue
        series[identifier] = selected
    audit = {"rounds": len(rounds), "candidate_ids": len(candidates), "excluded": dict(excluded),
             "cohort_ids": sorted(series), "cohort_size": len(series)}
    if len(series) < MIN_COHORT:
        return None, False, len(series), audit, "insufficient_counter_cohort"
    rates, deltas, interval_audit = [], [], []
    for index in range(len(rounds) - 1):
        pairs = [(r[index], r[index + 1]) for r in series.values()]
        delta = sum(b["total"] - a["total"] for a, b in pairs)
        rate = sum((b["total"] - a["total"]) * 3600 / (b["at"] - a["at"]).total_seconds() for a, b in pairs)
        rates.append(rate)
        deltas.append(delta)
        interval_audit.append({"start_first": _iso(min(a["at"] for a, _ in pairs)),
            "start_last": _iso(max(a["at"] for a, _ in pairs)), "end_first": _iso(min(b["at"] for _, b in pairs)),
            "end_last": _iso(max(b["at"] for _, b in pairs)), "total_delta": delta, "rate_per_hour": rate})
    audit["intervals"] = interval_audit
    if rates[-2] <= 0 or deltas[-2] < MIN_BASELINE_VIEWS:
        return None, False, len(series), audit, "insufficient_baseline_activity"
    ratio = rates[-1] / rates[-2]
    confirmed = len(rates) >= 3 and rates[-3] > 0 and deltas[-3] >= MIN_BASELINE_VIEWS and rates[-2] / rates[-3] <= .8 and ratio <= .8
    audit["ratios"] = [b / a if a > 0 else None for a, b in zip(rates, rates[1:])]
    return ratio, confirmed, len(series), audit, None


def _history_rounds(snapshots, now, queries, cities, verified_rounds=(), requested_round_at=None):
    """Manifest refs define verified rounds; only older unregistered data is inferred.

    The Moscow/first-query timestamp identifies the event, but a repaired anchor
    need not be the earliest response. Quality uses the real min/max response span.
    """
    cutoff = _date(requested_round_at) if requested_round_at is not None else now
    verified = [dict(r, round_at=_date(r["round_at"])) for r in verified_rounds
                if now-HISTORY <= _date(r["round_at"]) <= cutoff]
    owned = {identifier for r in verified for identifier in r["snapshot_ids"]}
    verified_start = min((_date(r["at"]) for r in snapshots if r["id"] in owned),default=None)
    inferred = [r for r in snapshots if r["id"] not in owned
                and (verified_start is None or _date(r["at"]) < verified_start)]
    rounds = _rounds(inferred,now,queries,cities)
    expected = {(c,q) for c in cities for q in queries}
    for manifest in verified:
        anchor = manifest["round_at"]
        refs = set(manifest["snapshot_ids"])
        rows = [dict(r,at=_date(r["at"])) for r in snapshots if r["id"] in refs]
        groups = {(r["city"],r["query"]):r for r in rows}
        first = min((r["at"] for r in rows),default=anchor)
        end = max((r["at"] for r in rows),default=anchor)
        anchor_row = groups.get(("moskva",queries[0]))
        complete = (len(rows)==len(refs)==len(manifest["snapshot_ids"])==len(expected)==len(groups)
                    and set(groups)==expected and end-first <= MAX_ROUND_SPAN
                    and anchor_row is not None and anchor_row["at"]==anchor and end<=now)
        rounds.append({"start":anchor,"first_at":first,"end":end,"groups":groups,"rows":rows,
                       "metadata_complete":complete,"verified":True})
    return sorted((r for r in rounds if r["start"]<=cutoff),key=lambda r:r["start"])


def analyze_market_history(now, item_ids, snapshots, items, counter_rows, ad_rows, *, queries, cities, rivals, ours, requested_round_at=None, verified_snapshot_ids=None, verified_rounds=None):
    """Pure stdlib analysis. Every missing/partial/stale condition fails closed."""
    now = _date(now)
    identifiers = sorted(set(item_ids))
    verified = list(verified_rounds or [])
    if requested_round_at is not None and verified_snapshot_ids is not None:
        verified = [r for r in verified if _date(r["round_at"]) != _date(requested_round_at)]
        verified.append({"round_at":requested_round_at,"snapshot_ids":verified_snapshot_ids})
    rounds = _history_rounds(snapshots,now,queries,cities,verified,requested_round_at)
    by_snapshot = defaultdict(list)
    for row in items:
        by_snapshot[row["serp_id"]].append(dict(row))
    for round_ in rounds:
        round_["incomplete_item_groups"] = [key for key, s in round_["groups"].items()
            if {r["pos"] for r in by_snapshot[s["id"]] if 1 <= r["pos"] <= 30} != set(range(1, 31))]
        round_["complete"] = round_["metadata_complete"] and not round_["incomplete_item_groups"]
    if requested_round_at is not None:
        requested_round_at = _date(requested_round_at)
    completed = [r for r in rounds if r["complete"]]
    latest = completed[-1] if completed else None
    reason = None
    if requested_round_at is not None and (latest is None or latest["start"] != requested_round_at):
        reason = "requested_round_incomplete"
    elif latest is None:
        reason = "insufficient_complete_rounds"
    elif now - latest.get("first_at",latest["start"]) > FRESH:
        reason = "stale_scope"
    elif len(completed) < 3:
        reason = "insufficient_complete_rounds"
    elif latest["start"] - completed[-3]["start"] < MIN_SPAN:
        reason = "insufficient_position_span"
    elif latest["end"] - completed[-3]["start"] > MAX_POSITION_SPAN:
        reason = "old_position_baseline"
    summary = {"as_of": _iso(now), "history_hours": 4, "expected_groups": len(queries)*len(cities),
        "observed_rounds": len(rounds), "complete_rounds": len(completed), "scope_ready": reason is None,
        "reason": reason or "scope_complete", "round_id": _iso(latest["start"]) if latest else None,
        "round_at": _iso(latest["start"]) if latest else None,
        "ignored_partial_rounds": len(rounds)-len(completed),
        "rounds": [{"start": _iso(r["start"]), "end": _iso(r["end"]), "groups": len(r["groups"]),
                    "complete":r["complete"]} for r in rounds],
        "completeness_basis":"coherent completed rounds; triggered round pinned to validated snapshot IDs"}
    if reason:
        return {i: _hold(reason, {"scope_groups":summary["expected_groups"]}) | {
            "round_id": summary["round_id"], "round_at": summary["round_at"]} for i in identifiers}, summary
    selected = completed[-3:]
    eligible_four = len(completed) >= 4 and completed[-1]["end"]-completed[-4]["start"] <= HISTORY
    rounds = completed
    views = defaultdict(list)
    for source in counter_rows:
        row = dict(source, at=_date(source["at"]))
        if now - HISTORY <= row["at"] <= now:
            views[row["item_id"]].append(row)
    for rows in views.values():
        rows.sort(key=lambda r: r["at"])
    titles = {r["item_id"]: r.get("title") for r in ad_rows}
    result = {}
    for identifier in identifiers:
        segments = []
        rank_evidence = []
        matched_rows = []
        for segment in selected[-1]["groups"]:
            positions, segment_rows, times = [], [], []
            for round_ in selected:
                snap = round_["groups"][segment]
                own_rows = [r for r in by_snapshot[snap["id"]] if r["item_id"] == identifier]
                positions.append(min((r["pos"] for r in own_rows), default=None))
                segment_rows.extend(own_rows)
                times.append(snap["at"])
            if any(p is not None for p in positions):
                segments.append(segment)
                matched_rows.extend(segment_rows)
                rank_evidence.append({"city": segment[0], "query": segment[1], "ranks": positions,
                                      "at": [_iso(t) for t in times]})
        title = titles.get(identifier) or (matched_rows[-1].get("title") if matched_rows else None)
        audit = {"scope_groups": summary["expected_groups"], "scope_latest_start": _iso(rounds[-1]["start"]),
                 "position_segments": rank_evidence, "title_scope": "xbox_game_pass_subscriptions"}
        feature = _hold("not_observed", audit)
        own_views = views.get(identifier, [])
        if own_views:
            last = own_views[-1]
            feature["today_observed_at"] = _iso(last["at"])
            if last["at"].astimezone(MSK).date() == now.astimezone(MSK).date() and _counter(last.get("today")):
                feature["today"] = last["today"]
        if not _subscription(title):
            feature["reason"] = "out_of_scope"
        elif any(r.get("seller_url") not in ours or not _subscription(r.get("title")) for r in matched_rows):
            feature["reason"] = "inconsistent_item_scope"
        else:
            # Compare every usable segment. Missing rank is censored at observed depth,
            # never position 0/51. A few absent groups cannot veto all valid evidence.
            evidence = []
            for segment, ranks in zip(segments, rank_evidence):
                old, previous, current = ranks["ranks"]
                baseline = old if old is not None else previous
                latest_rows = by_snapshot[selected[-1]["groups"][segment]["id"]]
                known_positions = {r["pos"] for r in latest_rows}
                depth = 0
                while depth + 1 in known_positions:
                    depth += 1
                censor_base = min((p for p in (old,previous) if p is not None),default=None)
                loss = baseline is not None and ((current is not None and current >= baseline + 3)
                        or (current is None and censor_base is not None and depth >= censor_base + 3))
                gain = baseline is not None and current is not None and current <= baseline - 3
                stable = previous is not None and current is not None and abs(current - previous) <= 2
                top = previous is not None and current is not None and max(previous,current) <= 3
                if loss or gain or stable:
                    evidence.append({"loss":loss,"gain":gain,"stable":stable,"top":top,
                                     "censored":current is None,"depth":depth})
            n = len(evidence)
            missing = not segments
            lost = n >= 3 and sum(e["loss"] for e in evidence)/n >= .6 and sum(e["gain"] for e in evidence)/n <= .2
            stable = n >= 3 and sum(e["stable"] for e in evidence)/n >= .8 and not any(e["loss"] for e in evidence)
            top = n >= 3 and sum(e["top"] for e in evidence)/n >= .8 and not lost
            audit["position_quality"] = {"comparable_segments":n,"observed_segments":len(segments),
                "loss_segments":sum(e["loss"] for e in evidence),"gain_segments":sum(e["gain"] for e in evidence),
                "censored_segments":sum(e["censored"] for e in evidence)}
            demand_segments = segments or list(selected[-1]["groups"])
            demand_rounds = completed[-4:] if eligible_four else selected
            ratio, confirmed, size, demand_audit, failure = _demand(demand_rounds, demand_segments, by_snapshot, views, rivals, now)
            if failure and eligible_four:
                ratio, confirmed, size, demand_audit, failure = _demand(selected, demand_segments, by_snapshot, views, rivals, now)
            audit["demand"] = demand_audit
            feature.update(position_lost=lost, position_top=top, position_stable=stable, position_missing=missing,
                           demand_ratio=ratio,demand_confirmed=confirmed,cohort_size=size)
            feature["reason"] = failure or ("outside_observed_depth" if missing else "ready" if lost or stable or top else "position_conflict")
            feature["ready"] = feature["reason"] in ("ready","outside_observed_depth") and ratio is not None and math.isfinite(ratio)
        feature.update(round_id=summary["round_id"], round_at=summary["round_at"])
        result[identifier] = feature
    summary["ready_items"] = sum(f["ready"] for f in result.values())
    return result, summary


async def market_features(d, now, item_ids, requested_round_at=None):
    """Bounded asyncpg reads; unavailable evidence returns hold, never a positive signal."""
    identifiers = sorted({i for i in item_ids if type(i) is int and i > 0})
    if not identifiers:
        return {}, {"scope_ready": False, "reason": "no_items"}
    if len(identifiers) > MAX_ITEMS:
        return {i: _hold("item_limit") for i in identifiers}, {"scope_ready": False, "reason": "item_limit"}
    try:
        now = _date(now)
        queries, cities, rivals, ours = _scope()
        snapshots = await d.fetch("""
            SELECT id,at,city,query,pages,total FROM market.serp
            WHERE at >= $1 AND at <= $2 AND query = ANY($3::text[]) AND city = ANY($4::text[])
            ORDER BY at,id LIMIT 4001""", now - HISTORY, now, queries, cities)
        if len(snapshots) > 4000:
            raise ValueError("snapshot_limit")
        verified = await d.fetch("SELECT round_at,snapshot_ids FROM market.full_rounds "
            "WHERE round_at >= $1 AND round_at <= $2 AND finished_at <= $3 ORDER BY round_at LIMIT 513",
            now-HISTORY,_date(requested_round_at) if requested_round_at is not None else now,now)
        if len(verified)>512:
            raise ValueError("verified_round_limit")
        if requested_round_at is not None:
            requested_round_at = _date(requested_round_at)
            if not any(_date(r["round_at"])==requested_round_at for r in verified):
                return {i:_hold("unregistered_round") for i in identifiers}, {"scope_ready":False,"reason":"unregistered_round"}
        recent = _history_rounds(snapshots,now,queries,cities,verified,requested_round_at)[-12:]
        retained = {r["start"] for r in recent if r.get("verified")}
        verified = [r for r in verified if _date(r["round_at"]) in retained]
        snapshots = [s for round_ in recent for s in round_["rows"]]
        snapshots = list({r["id"]:r for r in snapshots}.values())
        snapshot_ids = [r["id"] for r in snapshots]
        items = await d.fetch("""
            SELECT serp_id,pos,item_id,seller_url,title FROM market.serp_items
            WHERE serp_id = ANY($1::bigint[]) AND (pos <= 50 OR item_id = ANY($2::bigint[]))
            ORDER BY serp_id,pos LIMIT 40001""", snapshot_ids, identifiers)
        if len(items) > 40000:
            raise ValueError("serp_item_limit")
        counter_ids = sorted(set(identifiers) | {r["item_id"] for r in items if r["seller_url"] in rivals and _subscription(r["title"])})
        counters = await d.fetch("""
            SELECT item_id,at,total,today,closed FROM market.views
            WHERE item_id = ANY($1::bigint[]) AND at >= $2 AND at <= $3
            ORDER BY item_id,at LIMIT 50001""", counter_ids, now - HISTORY, now)
        if len(counters) > 50000:
            raise ValueError("counter_limit")
        ads = await d.fetch("SELECT item_id,title FROM panel.avito_ads WHERE item_id = ANY($1::bigint[])", identifiers)
        return analyze_market_history(now, identifiers, snapshots, items, counters, ads,
                                      queries=queries, cities=cities, rivals=rivals, ours=ours,
                                      requested_round_at=requested_round_at, verified_rounds=verified)
    except Exception as error:
        return {i: _hold("market_data_unavailable") for i in identifiers}, {
            "scope_ready": False, "reason": "market_data_unavailable", "error_type": type(error).__name__}


# ---------- 11.12: спрос рынка и позиции для правил bidder_market_rules (переделка по вводным Макса) ----------
# Два крупных конкурента (Макс 11.12 00:41): «когда спроса нет — одно объявление в топе, остальные спускают ниже;
# 3 и больше в топ-8 — спрос высокий». Просмотры рынка — к тем же часам прошлых дней, а не к прошлым 30 минутам.
LEAD_RIVALS = ("/brands/e11e8e45511548fe57a02cce78a54f1e", "/brands/5bb49dff8b188a2fbf3896bbe2e1066c")  # INFINITY, RemyPlays
LEAD_TOP = 8
RATE_WINDOW = timedelta(minutes=75)
RATE_MIN_SPAN = timedelta(minutes=20)
RATE_MIN_ITEMS = 10
BASE_DAYS = 7
HIGH_SHARE, LOW_LEADERS, HIGH_RATIO, LOW_RATIO = 0.5, 1.0, 0.9, 0.7
# наши просмотры против рынка (Макс 07.12: «сколько просмотров у каждого конкурента и у нас — сравнивает»): за 3 часа
# прирост просмотров магазина (Avito API, panel.avito_intraday) к тем же часам прошлых дней против того же у рынка
SHARE_WINDOW = timedelta(hours=3)
SHARE_MIN_BASE = 10
LOSE_REL, AHEAD_REL = 0.7, 1.3


def view_rate(rows, start, end):
    """Средний прирост просмотров в час на одно объявление в окне [start, end]; None — мало данных."""
    by_item = defaultdict(list)
    for r in rows:
        at = _date(r["at"])
        if start <= at <= end and _counter(r.get("total")) and not r.get("closed"):
            by_item[r["item_id"]].append((at, r["total"]))
    rates = []
    for points in by_item.values():
        points.sort()
        (a, va), (b, vb) = points[0], points[-1]
        if b - a >= RATE_MIN_SPAN and vb >= va:
            rates.append((vb - va) * 3600 / (b - a).total_seconds())
    return (sum(rates) / len(rates), len(rates)) if len(rates) >= RATE_MIN_ITEMS else (None, len(rates))


def demand_level(lead_counts, rate_now, rate_base):
    """lead_counts — по каждому запросу Москвы {продавец: объявлений в топ-8}. Возвращает (level, why, numbers)."""
    if not lead_counts:
        return None, "нет снимков Москвы", {}
    share = sum(max(c.values(), default=0) >= 3 for c in lead_counts) / len(lead_counts)
    leaders = sum(sum(c.values()) for c in lead_counts) / len(lead_counts)
    ratio = rate_now / rate_base if rate_now is not None and rate_base else None
    nums = {"lead_high_share": round(share, 2), "lead_top8": round(leaders, 1),
            "view_ratio": round(ratio, 2) if ratio is not None else None}
    parts = [f"у двух крупных конкурентов в топ-8 в среднем {leaders:.1f} объявл., 3+ у одного — в {round(share * 100)}% запросов"]
    parts.append(f"просмотры рынка ×{ratio:.2f} к тем же часам прошлых дней" if ratio is not None
                 else "просмотров прошлых дней к этому часу нет")
    why = "; ".join(parts)
    if leaders < LOW_LEADERS or (ratio is not None and ratio <= LOW_RATIO):
        return "low", why, nums
    if share >= HIGH_SHARE and (ratio is None or ratio >= HIGH_RATIO):
        return "high", why, nums
    return "normal", why, nums


def round_positions(rounds_items, ids):
    """Лучшее место объявления в Москве в каждом из последних обходов → медиана; нет в топ-30 — None."""
    out = {}
    for i in ids:
        best = [min((p for (item, p) in items if item == i), default=None) for items in rounds_items]
        seen = sorted(p for p in best if p is not None)
        if len(seen) >= 2 and len(seen) * 2 > len(best):
            out[i] = float(seen[len(seen) // 2])
    return out


async def market_state(d, now, item_ids, requested_round_at=None):
    """Спрос рынка (на магазин) и медианное место наших объявлений в Москве по последним полным обходам."""
    ids = sorted({i for i in item_ids if type(i) is int and i > 0})
    hold = lambda reason: ({"ready": False, "reason": reason}, {})
    try:
        now = _date(now)
        queries, cities, rivals, ours = _scope()
        rounds = await d.fetch("SELECT round_at, snapshot_ids FROM market.full_rounds WHERE round_at <= $1 "
                               "AND round_at > $1::timestamptz - interval '4 hours' ORDER BY round_at DESC LIMIT 3",
                               _date(requested_round_at) if requested_round_at is not None else now)
        if not rounds:
            return hold("нет полного обхода за 4 часа")
        latest = rounds[0]
        if now - _date(latest["round_at"]) > FRESH:
            return hold("последний полный обход старше 45 минут")
        snap_ids = sorted({s for r in rounds for s in r["snapshot_ids"]})
        snaps = {r["id"]: r for r in await d.fetch(
            "SELECT id, city, query FROM market.serp WHERE id = ANY($1::bigint[]) AND city = 'moskva'", snap_ids)}
        rows = await d.fetch("SELECT serp_id, pos, item_id, seller_url, title FROM market.serp_items "
                             "WHERE serp_id = ANY($1::bigint[]) AND pos <= 30", list(snaps))
        by_snap = defaultdict(list)
        for r in rows:
            by_snap[r["serp_id"]].append(r)
        lead_counts = []
        for s in latest["snapshot_ids"]:
            if s in snaps:
                c = {u: 0 for u in LEAD_RIVALS}
                for r in by_snap[s]:
                    if r["seller_url"] in c and r["pos"] <= LEAD_TOP:
                        c[r["seller_url"]] += 1
                lead_counts.append(c)
        rounds_items = [[(r["item_id"], r["pos"]) for s in rnd["snapshot_ids"] if s in snaps for r in by_snap[s]]
                        for rnd in rounds]
        positions = round_positions(rounds_items, ids)
        market_ids = sorted({r["item_id"] for r in rows if _subscription(r["title"])})
        start = now - RATE_WINDOW
        vrows = await d.fetch(
            "SELECT item_id, at, total, closed FROM market.views WHERE item_id = ANY($1::bigint[]) AND ("
            + " OR ".join(f"(at BETWEEN $2::timestamptz - interval '{k} days' AND $3::timestamptz - interval '{k} days')"
                          for k in range(BASE_DAYS + 1)) + ")", market_ids, now - SHARE_WINDOW, now)
        long_now, _ = view_rate(vrows, now - SHARE_WINDOW, now)
        long_base = sorted(r for k in range(1, BASE_DAYS + 1)
                           if (r := view_rate(vrows, now - SHARE_WINDOW - timedelta(days=k), now - timedelta(days=k))[0]))
        market_ratio_3h = long_now / long_base[len(long_base) // 2] if long_now is not None and long_base else None
        rate_now, n_now = view_rate(vrows, start, now)
        base = []
        for k in range(1, BASE_DAYS + 1):
            rate, _ = view_rate(vrows, start - timedelta(days=k), now - timedelta(days=k))
            if rate:
                base.append(rate)
        base.sort()
        rate_base = base[len(base) // 2] if base else None
        level, why, nums = demand_level(lead_counts, rate_now, rate_base)
        demand = {"ready": level is not None, "level": level, "why": why, "reason": None if level else why,
                  "round_id": _iso(_date(latest["round_at"])), "round_at": _iso(_date(latest["round_at"])),
                  "rate_now": rate_now, "rate_items": n_now, "rate_base": rate_base, "base_days": len(base),
                  "market_ratio_3h": market_ratio_3h, **nums}
        return demand, positions
    except Exception as error:
        return {"ready": False, "reason": "нет данных рынка: " + type(error).__name__}, {}


def share_state(gain_now, gains_base, market_ratio):
    """Наш прирост просмотров за 3 часа к тем же часам прошлых дней против того же у рынка → losing / ahead / None."""
    base = sorted(g for g in gains_base if g is not None)
    if gain_now is None or not base or market_ratio is None or market_ratio <= 0:
        return {"state": None, "why": "мало данных для сравнения с рынком"}
    median = base[len(base) // 2]
    if median < SHARE_MIN_BASE:
        return {"state": None, "why": f"у магазина мало просмотров в эти часы ({median:g} за 3 ч)"}
    ours = gain_now / median
    rel = ours / market_ratio
    why = f"наши просмотры ×{ours:.2f}, рынок ×{market_ratio:.2f} к тем же часам прошлых дней"
    state = "losing" if rel <= LOSE_REL else "ahead" if rel >= AHEAD_REL else None
    return {"state": state, "why": why, "ours": round(ours, 2), "market": round(market_ratio, 2), "rel": round(rel, 2)}


async def _ours_at(d, shop, at):
    """Просмотры магазина за день к моменту at (МСК), по замерам раз в 30 мин; None — замера рядом нет."""
    at = at.astimezone(MSK)
    near = await d.fetchval("SELECT max(at) FROM panel.avito_intraday_runs WHERE shop=$1 AND at <= $2 "
                            "AND at > $2::timestamptz - interval '40 minutes'", shop, at)
    if near is None or near.astimezone(MSK).date() != at.date():
        return None
    return await d.fetchval(
        "SELECT coalesce(sum(v), 0) FROM (SELECT DISTINCT ON (item_id) views AS v FROM panel.avito_intraday "
        "WHERE shop=$1 AND day=$2 AND at <= $3 ORDER BY item_id, at DESC) x", shop, at.date(), at)


async def shop_share(d, shop, now, market_ratio):
    try:
        now = _date(now).astimezone(MSK)
        if (now - SHARE_WINDOW).date() != now.date():
            return {"state": None, "why": "окно 3 ч начинается вчера — не сравниваем"}
        gains = []
        for k in range(BASE_DAYS + 1):
            end = now - timedelta(days=k)
            a, b = await _ours_at(d, shop, end - SHARE_WINDOW), await _ours_at(d, shop, end)
            gains.append(b - a if a is not None and b is not None and b >= a else None)
        return share_state(gains[0], gains[1:], market_ratio)
    except Exception as error:
        return {"state": None, "why": "нет данных: " + type(error).__name__}
