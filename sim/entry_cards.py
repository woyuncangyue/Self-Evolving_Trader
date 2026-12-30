"""独立入场案例库。按品种单卡保存；种子只读，反馈本地保存。"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import threading

from . import config as C, card_files
from .entry_match import comparable, _STRATEGIES


_LOCK = threading.RLock()
_LABELS = {'错过盈利', '避开亏损', '撤单过早', '正确撤单', '入场价格优秀', '不应参与'}
_FIELDS = ('id traditional_card_id source symbol interval cycle kind side t active_at end dt features order '
           'atr close wait hold costs ratio breakeven quality strategy stance delta_R '
           'label summary results cancel_after cancel_reason filled_at waiting_atr').split()
_STATS = dict(supports=0, opposes=0, evidence_R=0., last_verified=0, uses=0)
_LIMIT = 200


def _status(c):
    yes, no = c['supports'], c['opposes']
    if no - yes >= 6:
        return '已归档'
    if no - yes >= 3:
        return '已暂停'
    if no and (no >= yes or c['evidence_R'] <= 0):
        return '有争议'
    if yes >= 5 and yes >= 3 * no and c['evidence_R'] >= 1:
        return '高可信'
    return '已支持' if yes > no else '新案例'


def _usable(result):
    value = result.get('net_R')
    return (isinstance(value, (int, float)) and math.isfinite(value)
            and (not result.get('ambiguous') or result.get('rejected')))


def _valid(c, cycle):
    return (isinstance(c, dict) and c.get('cycle') == cycle
            and all(isinstance(c.get(k), str) and c[k].strip() for k in ('source', 'symbol', 'id'))
            and re.fullmatch(r'[A-Za-z0-9_-]+', c['id'])
            and c.get('interval') in C.TF_SECONDS and c.get('kind') in ('limit', 'stop')
            and c.get('side') in ('buy', 'sell') and c.get('label') in _LABELS
            and c.get('stance') in ('active', 'patient') and c.get('strategy') in _STRATEGIES
            and isinstance(c.get('features'), dict) and isinstance(c.get('results'), dict)
            and all(isinstance(c.get(k), (int, float)) and math.isfinite(c[k])
                    for k in ('t', 'end', 'delta_R', 'quality'))
            and 0 < c['t'] < c['end'] and 0 <= c['quality'] <= 1)


def _read(path):
    try:
        with path.open(encoding='utf-8-sig') as f:
            return [json.loads(line) for line in f if line.strip()]
    except FileNotFoundError:
        return []


def _write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.jsonl.tmp')
    with tmp.open('w', encoding='utf-8', newline='\n') as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(',', ':')) + '\n')
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _load(root, cycle):
    base = Path(root) / 'knowledge'
    name = cycle + '.jsonl'
    cards = {}
    for seed, folder in ((True, 'entry_seed'), (False, 'entry_cards')):
        path = base / folder / name
        for raw in (_read(path) if seed else card_files.load(path, 'id', _valid_local)):
            if not _valid(raw, cycle):
                continue
            card = {k: raw[k] for k in _FIELDS if k in raw}
            if seed:
                card.update(_STATS, seed=True)
            else:
                # 本地只对使用过或验证过的种子保存副本。升级时采用新种子正文，保留本地统计。
                if raw.get('seed') and card['id'] in cards:
                    card = cards[card['id']]
                card.update({k: raw.get(k, default) for k, default in _STATS.items()})
                card.update(seed=bool(raw.get('seed')), _used=raw.get('_used', []), _local=True)
            card['status'] = _status(card)
            cards[card['id']] = card
    return cards


def _valid_local(row, cycle):
    return (_valid(row, cycle) and isinstance(row.get('_used', []), list)
            and all(isinstance(row.get(k, 0), (int, float)) and math.isfinite(row.get(k, 0))
                    for k in _STATS))


def _save(root, cycle, cards):
    base = Path(root) / 'knowledge'
    local = [c for c in cards.values() if c.get('_local')]
    # 镜像种子不能按卡库容量淘汰，否则重读种子会复活失效经验。
    regular = [c for c in local if not c['seed'] and c['status'] != '已归档']
    regular.sort(key=lambda c: (c['end'], c['quality']), reverse=True)
    for c in regular[_LIMIT:]:
        c['status'] = '已归档'
    archive = [c for c in local if c['status'] == '已归档']
    if archive:
        path = base / 'entry_archive' / (cycle + '.jsonl')
        old = {c['id']: c for c in _read(path)}
        old.update((c['id'], c) for c in archive)
        _write(path, old.values())
    card_files.update(base / 'entry_cards' / (cycle + '.jsonl'), 'id', _valid_local,
                      (c for c in local if c['seed'] or c['status'] != '已归档'),
                      {c['id'] for c in archive if not c['seed']})


def cards_for(root, cycle):
    if cycle not in C.CYCLES:
        return []
    with _LOCK:
        return [{k: v for k, v in c.items() if not k.startswith('_')}
                for c in _load(root, cycle).values() if c['status'] != '已归档']


def all_cards(root):
    return [c for cycle in C.CYCLES for c in cards_for(root, cycle)]


def _verify(card, rec):
    if card['status'] == '已归档' or not comparable(rec, card):
        return False
    # 验证历史卡所比较的方案，不用本局事后选出的最优分支，也不依赖 AI 是否采纳。
    results = rec.get('results') or {}
    base, alt = results.get('original'), results.get(card['strategy'])
    for r in (base, alt):
        if not r or r.get('ambiguous') or r.get('rejected') or r.get('net_R') is None:
            return False
    change = alt['net_R'] - base['net_R']
    if card['delta_R'] < 0:
        change = -change
    if not math.isfinite(change) or abs(change) < .25:
        return False
    card['supports' if change > 0 else 'opposes'] += 1
    card['evidence_R'] = round(card['evidence_R'] + change, 6)
    card.update(last_verified=rec['end'], status=_status(card), _local=True)
    return True


def _instrument(symbol):
    name = re.sub(r'[-_/]', '', symbol.upper()).removesuffix('SWAP')
    return re.sub(r'^(XAU|XAG|BTC|ETH)USD(?:M|\..+|#|C|T)?$', r'\1USD', name)


def same_entry(a, b):
    """One market move can be observed on multiple feeds, cycles and timeframes."""
    if a['id'] == b['id']:
        return True
    if a['side'] != b['side'] or _instrument(a['symbol']) != _instrument(b['symbol']):
        return False
    gap = abs(a['t'] - b['t'])
    dt = max(C.TF_SECONDS[a['interval']], C.TF_SECONDS[b['interval']])
    if gap <= dt and all(a[k] == b[k] for k in ('source', 'symbol', 'interval', 'kind')):
        return True  # Also works for read-only seeds without prices.
    if gap > max(6 * dt, 1800) and max(a['t'], b['t']) >= min(a['end'], b['end']):
        return False
    orders = a.get('order'), b.get('order')
    if not all(isinstance(order, dict) for order in orders):
        return False
    x, y = (order.get('entry') for order in orders)
    u, v = a.get('atr'), b.get('atr')
    return (all(isinstance(n, (int, float)) and math.isfinite(n) and n > 0 for n in (x, y, u, v))
            and abs(x - y) <= .8 * max(u, v))


def record(root, rec):
    cycle = rec.get('cycle')
    if (cycle not in C.CYCLES or rec.get('incomplete') or not rec.get('results')
            or not rec.get('end') or not rec.get('t') or rec['end'] <= rec['t']
            or not all(_usable(r) for r in rec['results'].values())):
        return
    with _LOCK:
        cards = _load(root, cycle)
        if rec['id'] in cards:
            return
        changed = False
        for card in cards.values():
            changed |= _verify(card, rec)
        # Suppress new cards, not feedback on previous independent cases.
        if (rec.get('eligible') and _valid(rec, cycle)
                and not any(same_entry(c, rec) for c in cards.values())
                and not any(same_entry(c, rec) for other in C.CYCLES if other != cycle
                            for c in _load(root, other).values())):
            card = {k: rec[k] for k in _FIELDS if k in rec}
            entry = (rec.get('order') or {}).get('entry')
            if entry and rec.get('atr', 0) > 0:
                waited = rec['results']['original'].get('waited', 0)
                card['waiting_atr'] = [round(abs(b['close']-entry)/rec['atr'], 4)
                                       for b in (rec.get('bars') or [])[:waited]]
            card.update(_STATS, seed=False, status='新案例', _local=True)
            cards[card['id']] = card
            changed = True
        if changed:
            _save(root, cycle, cards)


def note_used(root, ids, event_id):
    if not ids or not event_id:
        return
    event = hashlib.sha256(str(event_id).encode()).hexdigest()[:24]
    remaining = set(ids)
    with _LOCK:
        for cycle in C.CYCLES:
            cards = _load(root, cycle)
            changed = False
            for cid in remaining.intersection(cards):
                card = cards[cid]
                remaining.remove(cid)
                events = card.setdefault('_used', [])
                if event not in events and card['status'] != '已归档':
                    events.append(event)
                    del events[:-256]  # 保存最近 256 次事件用于重试去重，累计次数不截断。
                    card['uses'] += 1
                    card['_local'] = changed = True
            if changed:
                _save(root, cycle, cards)
            if not remaining:
                break
