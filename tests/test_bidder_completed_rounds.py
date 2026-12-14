import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from bidder_market_fixture import market, history, analyze, CITIES, QUERIES, OURS, RIVALS
from bidder_test_support import bidder, item, context, config, NOW, MSK


def signal(**kw):
    return dict(ready=True, round_id=NOW.isoformat(), round_at=NOW.isoformat(),
        position_lost=True, position_top=False, position_stable=False, position_missing=False,
        demand_ratio=1.1, cohort_size=8, demand_confirmed=False) | kw


def direct(it=None, ctx=None, cfg=None, lim=60):
    return bidder.market_decision(it or item(market=signal()),ctx or context(),cfg or config(),lim)


def test_three_complete_rounds_survive_interleaved_and_latest_partial_rounds():
    d=history()
    anchor=d['snapshots'][0]
    for identifier,minutes in ((9991,32),(9992,5)):
        d['snapshots'].append(dict(anchor,id=identifier,at=d['now']-timedelta(minutes=minutes)))
        d['items'].extend([dict(r,serp_id=identifier) for r in d['items'][:30]])
    features,summary=analyze(d)
    assert summary['scope_ready'] and summary['complete_rounds']==3
    assert summary['ignored_partial_rounds']==2
    assert features[1]['ready']
    assert features[1]['round_at']==(d['now']-timedelta(minutes=10)).isoformat()


def test_explicit_completion_pins_snapshot_refs_and_excludes_later_round():
    d=history(round_count=4)
    refs=[r['id'] for r in d['snapshots'] if 121<=r['id']<=180]
    target=next(r['at'] for r in d['snapshots'] if r['id']==121)
    features,summary=market.analyze_market_history(**d,queries=QUERIES,cities=CITIES,rivals=RIVALS,ours=OURS,
        requested_round_at=target,verified_snapshot_ids=refs)
    assert summary['round_at']==target.isoformat() and summary['scope_ready']
    assert features[1]['round_at']==target.isoformat()
    bad,_=market.analyze_market_history(**d,queries=QUERIES,cities=CITIES,rivals=RIVALS,ours=OURS,
        requested_round_at=target,verified_snapshot_ids=refs[:-1])
    assert not bad[1]['ready']


def manifest_for(d, ordinal, late_anchor=False):
    rows=[r for r in d['snapshots'] if ordinal*60 < r['id'] <= (ordinal+1)*60]
    anchor=next(r for r in rows if r['city']=='moskva' and r['query']==QUERIES[0])
    if late_anchor:
        old_anchor=anchor['at']
        anchor['at']+=timedelta(minutes=4)
        # A completion includes successful card counters collected after the repair.
        for r in d['counter_rows']:
            if old_anchor<=r['at']<old_anchor+timedelta(minutes=10):
                r['at']+=timedelta(minutes=2)
    return {'round_at':anchor['at'],'snapshot_ids':[r['id'] for r in reversed(rows)]}


def verified_analyze(d, manifests):
    return market.analyze_market_history(**d,queries=QUERIES,cities=CITIES,rivals=RIVALS,ours=OURS,
        requested_round_at=manifests[-1]['round_at'],verified_rounds=manifests)


def test_late_anchor_and_unordered_refs_use_real_span_and_preserve_old_baseline():
    d=history()
    manifest=manifest_for(d,2,late_anchor=True)
    d['snapshots'].reverse()
    features,summary=verified_analyze(d,[manifest])
    assert summary['scope_ready'] and summary['complete_rounds']==3
    assert features[1]['ready'] and features[1]['round_at']==manifest['round_at'].isoformat()


def test_late_anchor_cannot_hide_a_long_actual_response_span():
    d=history()
    manifest=manifest_for(d,2,late_anchor=True)
    next(r for r in d['snapshots'] if r['id']==122)['at']=manifest['round_at']-timedelta(minutes=16)
    features,summary=verified_analyze(d,[manifest])
    assert not summary['scope_ready'] and not features[1]['ready']
    assert features[1]['reason']=='requested_round_incomplete'


def test_late_anchor_cannot_hide_stale_oldest_response():
    d=history()
    manifest=manifest_for(d,2,late_anchor=True)
    d['now']+=timedelta(minutes=37)
    assert d['now']-manifest['round_at']<timedelta(minutes=45)
    features,summary=verified_analyze(d,[manifest])
    assert not summary['scope_ready'] and features[1]['reason']=='stale_scope'


def test_previous_verified_late_anchor_remains_usable_for_next_normal_completion():
    d=history(round_count=4)
    repaired=manifest_for(d,2,late_anchor=True)
    latest=manifest_for(d,3)
    features,summary=verified_analyze(d,[repaired,latest])
    assert summary['scope_ready'] and summary['complete_rounds']==4
    assert features[1]['ready'] and features[1]['round_at']==latest['round_at'].isoformat()


def test_censored_loss_has_no_fabricated_position():
    f=analyze(history(positions=[5,8,50]))[0][1]
    assert f['ready'] and f['position_lost']
    assert f['audit']['position_quality']['censored_segments']==60
    assert all(r['ranks'][-1] is None for r in f['audit']['position_segments'])


def test_never_observed_is_explicit_probe_evidence_not_a_fake_rank():
    f=analyze(history(positions=[50,50,50],totals=[100,110,125]))[0][1]
    assert f['ready'] and f['position_missing'] and not f['position_lost']
    assert f['cohort_size']==5 and f['demand_ratio']==pytest.approx(1.5)
    assert f['audit']['position_segments']==[]


def test_unknown_or_other_product_cannot_use_xbox_probe():
    for title in (None,'','PS Plus Deluxe','Roblox Robux'):
        d=history(positions=[50,50,50],totals=[100,110,125])
        d['ad_rows'][0]['title']=title
        f=analyze(d)[0][1]
        assert not f['ready'] and f['reason']=='out_of_scope'


def move_own(d, snapshot_id, target_pos):
    rows=[r for r in d['items'] if r['serp_id']==snapshot_id]
    own=next(r for r in rows if r['item_id']==1)
    other=next(r for r in rows if r['pos']==target_pos)
    own['pos'],other['pos']=other['pos'],own['pos']


def test_one_conflicting_segment_does_not_veto_59_good_segments():
    d=history(positions=[5,8,12])
    move_own(d,121,2)
    f=analyze(d)[0][1]
    assert f['ready'] and f['position_lost']
    assert f['audit']['position_quality']['gain_segments']==1


def test_divided_positions_do_not_cherry_pick_the_best_query():
    d=history(positions=[5,8,12])
    for sid in range(121,151): move_own(d,sid,2)
    f=analyze(d)[0][1]
    assert not f['ready'] and f['reason']=='position_conflict'


def test_lifetime_demand_can_cross_midnight_without_using_today_difference():
    d=history()
    shift=timedelta(hours=9,minutes=10)
    d['now']+=shift
    for r in d['snapshots']+d['counter_rows']: r['at']+=shift
    for r in d['counter_rows']: r['today']=0 if r['at'].astimezone(MSK).day==10 else 999
    f=analyze(d)[0][1]
    assert f['ready'] and f['demand_ratio']==pytest.approx(1.) and f['today']==0


def test_counter_reset_and_insufficient_cohort_still_hold():
    d=history(totals=[100,110,90])
    f=analyze(d)[0][1]
    assert not f['ready'] and f['reason']=='insufficient_counter_cohort'


def test_stale_completed_round_still_holds():
    d=history();d['now']+=timedelta(minutes=50)
    assert analyze(d)[1]['reason']=='stale_scope'


















def test_shared_protection_and_manual_change_precede_rules():
    for it,cfg,rule in [(item(protected=True),config(),'market_top1'),
                       (item(),config(exclude=[1]),'exclude'),
                       (item(manual_at=NOW-timedelta(minutes=1)),config(),'manual'),
                       (item(bid=8.1,last_set=8.,last_set_at=NOW-timedelta(minutes=2)),config(),'manual')]:
        assert bidder.decide(it,context(),cfg).rule==rule


def test_config_accepts_event_cadence_and_displays_only_public_actor():
    assert bidder.clean_config({'market_hold_minutes':0,'market_day_floor_rub':1})=={'market_hold_minutes':0,'market_day_floor_rub':1.}
    for actor in ('codex:x','chatgpt','OpenAI script','system:test','script_update','user-authorized-live-all'):
        assert bidder.public_actor(actor)=='служебное обновление'
    assert bidder.public_actor('Настройки пользователя')=='Настройки пользователя'


@asynccontextmanager
async def noop_lock(*args): yield


class WriteDB:
    def __init__(self):self.calls=[]
    async def fetchval(self,sql,*a):self.calls.append((sql,a));return 1
    async def execute(self,sql,*a):self.calls.append((sql,a))


def test_market_write_is_whole_ruble_confirmed_once_even_after_http500():
    db=WriteDB()
    response={'items':[{'itemID':1,'manualPromotion':{'bidPenny':400}}]}
    av=SimpleNamespace(_get_token=AsyncMock(return_value='test-token'),
        _http=SimpleNamespace(request=AsyncMock(return_value=SimpleNamespace(status_code=500))),
        _req=AsyncMock(return_value=response))
    with patch.object(bidder,'bids',SimpleNamespace(lock=noop_lock),create=True):
        ok=asyncio.run(bidder.set_bid(db,av,'shop',1,3.,4.,'test',rule='market_raise'))
    assert ok and av._http.request.await_count==1
    assert av._http.request.await_args.kwargs['json']['bidPenny']==400
    assert any('UPDATE panel.avito_bids' in q and a==(1,400) for q,a in db.calls)


def test_unconfirmed_write_never_updates_cached_bid_or_repeats_write():
    db=WriteDB()
    av=SimpleNamespace(_get_token=AsyncMock(return_value='test-token'),
        _http=SimpleNamespace(request=AsyncMock(side_effect=TimeoutError())),
        _req=AsyncMock(return_value={'items':[{'itemID':1,'manualPromotion':{'bidPenny':300}}]}))
    with patch.object(bidder,'bids',SimpleNamespace(lock=noop_lock),create=True),patch.object(bidder.asyncio,'sleep',new=AsyncMock()):
        ok=asyncio.run(bidder.set_bid(db,av,'shop',1,3.,4.,'test',rule='market_raise'))
    assert not ok and av._http.request.await_count==1
    assert not any('UPDATE panel.avito_bids' in q for q,a in db.calls)


class RoundDB:
    def __init__(self):self.claimed=False;self.calls=[];self.locked=True
    async def fetchrow(self,sql,*a):return {'round_at':NOW,'finished_at':NOW}
    async def fetchval(self,sql,*a):
        if 'pg_try_advisory_lock' in sql:return self.locked
        if 'INSERT INTO panel.bidder_market_rounds' in sql:
            if self.claimed:return None
            self.claimed=True;return 'round-1'
        if 'SELECT EXISTS' in sql:return False
        raise AssertionError(sql)
    async def execute(self,sql,*a):
        self.calls.append((sql,a))
        if 'DELETE FROM panel.bidder_market_rounds' in sql:self.claimed=False
    async def executemany(self,sql,rows):self.calls.append((sql,list(rows)))
    def transaction(self):return noop_lock()


class FixedDatetime(datetime):
    @classmethod
    def now(cls,tz=None):return NOW+timedelta(minutes=2)


def run_round(db,plan_error=False):
    f=signal();r=direct(item(market=f))
    x={'item_id':1,'action':r['action'],'extra':r['extra']}
    av=SimpleNamespace(close=AsyncMock())
    apply=AsyncMock(return_value={'sent':1,'failed':0,'skipped':0,'note':None,'sent_ids':[1]})
    with patch.object(bidder,'datetime',FixedDatetime),patch.object(bidder,'load_config',new=AsyncMock(return_value=config()),create=True), \
         patch.object(bidder,'live',return_value=True),patch.object(bidder,'_client',return_value=av,create=True), \
         patch.object(bidder,'bids',SimpleNamespace(refresh_bids=AsyncMock()),create=True), \
         patch.object(bidder,'plan',new=AsyncMock(side_effect=ValueError('before write')) if plan_error else AsyncMock(return_value={'cfg':config(),'items':[x]}),create=True), \
         patch.object(bidder,'_store_round_plan',new=AsyncMock(return_value=100)),patch.object(bidder,'apply',new=apply):
        first=asyncio.run(bidder._process_market_shop(db,'shop','prefix','round-1',NOW))
        second=asyncio.run(bidder._process_market_shop(db,'shop','prefix','round-1',NOW)) if not plan_error else None
    return first,second,apply


def test_same_completion_is_claimed_before_apply_and_cannot_repeat():
    db=RoundDB();first,second,apply=run_round(db)
    assert first['status']=='done' and second['status']=='duplicate'
    assert apply.await_count==1
    stored=next(rows for sql,rows in db.calls if sql.startswith('INSERT INTO panel.bidder_market_progress'))
    assert stored[0][3]==NOW  # progress belongs to the event, never an old diagnostic snapshot


def test_prewrite_failure_releases_claim_for_retry():
    db=RoundDB();first,_,apply=run_round(db,plan_error=True)
    assert first['retry'] and first['status']=='retry_prewrite' and not db.claimed
    apply.assert_not_awaited()


def test_busy_round_is_retryable_and_not_claimed():
    db=RoundDB();db.locked=False
    first,_,apply=run_round(db)
    assert first['retry'] and first['status']=='busy' and not db.claimed
    apply.assert_not_awaited()


def test_preclaim_read_failure_is_retryable():
    db=RoundDB()
    with patch.object(bidder,'load_config',new=AsyncMock(side_effect=TimeoutError()),create=True):
        result=asyncio.run(bidder._process_market_shop(db,'shop','prefix','round-1',NOW))
    assert result['retry'] and not db.claimed
