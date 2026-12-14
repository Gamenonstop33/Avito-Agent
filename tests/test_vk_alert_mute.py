"""Operational VK paths stay silent without disabling data or bid tracking."""
import ast
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock


def load_functions(file, names):
    source = Path(__file__).resolve().parents[1] / 'services' / 'panel' / file
    tree = ast.parse(source.read_text(encoding='utf-8-sig'))
    nodes = [node for node in tree.body
             if isinstance(node, ast.AsyncFunctionDef) and node.name in names
             or isinstance(node, ast.Assign) and any(
                 isinstance(target, ast.Name) and target.id == 'VK_ALERTS_ENABLED'
                 for target in node.targets)]
    sent = SimpleNamespace(notify_admins=AsyncMock(), send_alert=AsyncMock(), TAG_INFO='info')
    ns = dict(asyncio=asyncio, datetime=datetime, timedelta=timedelta,
              MSK=timezone(timedelta(hours=3)), alerts=sent, log=logging.getLogger('mute-test'),
              _warned={}, _sending={}, AD_BAD={'blocked':'blocked','rejected':'rejected'},
              LOST_EVERY=timedelta(days=3), _rub=lambda value: str(value))
    exec(compile(ast.Module(body=nodes,type_ignores=[]),str(source),'exec'),ns)
    assert ns['VK_ALERTS_ENABLED'] is False
    return ns, sent


def test_bidder_warning_is_logged_without_vk(caplog):
    ns, sent = load_functions('bidder.py', {'warn'})
    with caplog.at_level(logging.WARNING):
        asyncio.run(ns['warn']('shop', 'provider failure'))
    assert 'provider failure' in caplog.text
    assert 'shop' in ns['_warned']
    sent.notify_admins.assert_not_awaited()


def test_manual_change_notification_does_not_send_or_fake_delivery():
    ns, sent = load_functions('bids.py', {'alert_changes','_alert_changes'})
    db = SimpleNamespace(fetch=AsyncMock(),execute=AsyncMock())
    asyncio.run(ns['alert_changes'](db,'shop'))
    asyncio.run(ns['_alert_changes'](db,'shop'))
    db.fetch.assert_not_awaited()
    db.execute.assert_not_awaited()
    sent.send_alert.assert_not_awaited()


def test_ad_status_and_lost_position_tracking_survives_without_vk():
    ns, sent = load_functions('bidder.py', {'watch'})
    class DB:
        def __init__(self):
            self.state={'adseed:shop':('1',datetime.now(timezone.utc))}
        async def fetch(self,sql,*args):
            if 'panel.state' in sql:
                return [dict(key=k,value=v,at=at) for k,(v,at) in self.state.items()]
            return [dict(item_id=1,title='ad',status='blocked',url=None)]
        async def execute(self,sql,key,value):
            self.state[key]=(value,datetime.now(timezone.utc))
    db=DB()
    lost=[dict(item_id=2,title='other ad',why='lost share',bid=5,bid_then=5)]
    asyncio.run(ns['watch'](db,'shop',lost))
    assert db.state['ad:1'][0]=='blocked'
    assert db.state['lost:2'][0]=='1'
    asyncio.run(ns['watch'](db,'shop',lost))
    sent.send_alert.assert_not_awaited()
