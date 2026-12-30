"""Real-time shadow learning. The worker receives only market data and order facts.

No access to the live runner, its model, its P&L or notification callbacks. One
ordered writer across markets keeps feedback and the monthly journal consistent.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import gzip
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import threading

from . import config as C, entry_cards, entry_match, entry_review, entry_shadow
from .card_features import features

LOG = logging.getLogger(__name__)
_writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix='entry-learning')
_journal_lock = threading.Lock()
_fields = ('open', 'high', 'low', 'close')


def _id(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()[:32]


def _bar(row):
    return dict(time=int(row['time']), **{k: float(row[k]) for k in _fields})


def _event_key(episode, step):
    decision = step.get('decision') or {}
    pending = step.get('pending') or {}
    return (episode, step.get('t'), decision.get('action'), pending.get('entry'),
            decision.get('entry'))


def _write_snapshot(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.gz.tmp')
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()
    with tmp.open('wb') as f:
        f.write(gzip.compress(raw, compresslevel=1))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _journal(root, rec):
    month = datetime.fromtimestamp(rec['end'], timezone.utc).strftime('%Y-%m')
    path = root / 'episodes_live' / 'entry_reviews' / (month + '.jsonl')
    path.parent.mkdir(parents=True, exist_ok=True)
    # ID first: recovery can check for a duplicate without decoding all the bars.
    prefix = ('{"id":"' + rec['id'] + '",').encode()
    line = json.dumps(dict(id=rec['id']) | rec, ensure_ascii=False, allow_nan=False,
                      separators=(',', ':')).encode() + b'\n'
    with _journal_lock, path.open('a+b') as f:
        f.seek(0)
        good = 0
        while True:
            old = f.readline()
            if not old:
                break
            if not old.endswith(b'\n'):
                f.truncate(good)
                break
            good += len(old)
            if old.startswith(prefix):
                return
        f.seek(0, os.SEEK_END)
        f.write(line)
        f.flush()
        os.fsync(f.fileno())


def _fingerprint(ctx, facts, market_context):
    result = features(market_context, facts)
    atr = float(ctx['atr'].iloc[-1])
    if not math.isfinite(atr) or atr <= 0:
        return result
    if len(ctx) >= 6 and 'ema20' in ctx:
        slope = float(ctx['ema20'].iloc[-1] - ctx['ema20'].iloc[-6]) / atr
        if math.isfinite(slope):
            result['pa.ltf_slope_atr'] = slope
    if len(ctx) > 1:
        cl = ctx['close'].tail(21)
        path = float(cl.diff().abs().sum())
        result['pa.efficiency'] = float(cl.iloc[-1] - cl.iloc[0]) / path if path else 0.
        for k in ('volume', 'tick_volume'):
            if k in ctx:
                avg = float(ctx[k].iloc[-21:-1].mean())
                vol = float(ctx[k].iloc[-1])
                if avg > 0 and math.isfinite(vol):
                    result['pa.volume_ratio'] = vol / avg
                    break
    return result


def _start(market, episode, step, ctx, forming, costs, ids, manual_window=None):
    source, symbol, interval = market
    dt = C.TF_SECONDS[interval]
    t = int(step['t'])
    order = {k: step['pending'][k] for k in ('kind', 'side', 'entry', 'sl', 'tp1', 'tp2')}
    dec, ex = step['decision'], step['extra']
    atr, close = float(ctx['atr'].iloc[-1]), float(ctx['close'].iloc[-1])
    if not (math.isfinite(atr) and atr > 0 and math.isfinite(close)):
        return None
    facts = (ex.get('trace') or {}).get('market_facts') or {}
    fp = _fingerprint(ctx, facts, dec.get('market_context'))
    px = order['entry']
    risk = abs(order['sl'] - px)
    fee = costs['spread'] + 2 * (costs['slippage'] + costs['commission'])
    fp.update(distance_atr=abs(px - close) / atr, risk_atr=risk / atr,
              cost_r=fee * px / (10000 * risk), tp1_atr=abs(order['tp1'] - px) / atr,
              tp2_atr=abs(order['tp2'] - px) / atr)
    for key in ('upper', 'lower'):
        level = (ex.get('zone') or {}).get(key)
        if level and math.isfinite(level):
            fp[key + '_atr'] = (level - close) / atr
    active_at = t + dt
    manual = bool(ex.get('manual'))
    source_window = (manual_window if manual and manual_window
                     and int(manual_window.get('time', -1)) == t + dt else None)
    baseline = None
    if source_window and source_window.get('baseline'):
        baseline = _bar(source_window['baseline'])
    elif manual and forming and int(forming['time']) == t + dt:
        baseline = _bar(forming)
    # Match extract_cards_from_episode even if the shadow outlives the original episode.
    index = step.get('bar_index')
    link = f'{episode}_b{index}' if episode and index is not None else None
    return dict(id=_id(market, episode, t, order), source=source, symbol=symbol, interval=interval,
                traditional_card_id=link,
                episode=episode, cycle=dec.get('cycle'), side=order['side'], kind=order['kind'],
                t=t, active_at=active_at, dt=dt, order=order, atr=atr, close=close, features=fp,
                market_facts={k: float(facts[k]) for k in ('low_20', 'high_20') if facts.get(k) is not None},
                wait=C.max_pending_bars_for(interval) or C.MAX_BARS, hold=C.MAX_HOLD_BARS,
                min_sl_atr=C.min_sl_atr_for(interval) if C.SL_ATR_ENFORCE else 0., costs=costs,
                ratio=C.TP1_CLOSE_RATIO, breakeven=C.TP1_BREAKEVEN, used_ids=list(ids),
                baseline=baseline, bars=[], context_bars=[_bar(r) for r in ctx.tail(15).to_dict('records')])


def _first_bar(op, bar, window):
    # Do not count a wick observed before the model finished. On restart only
    # new extremes beyond the saved baseline and the final close are certain.
    base = op.get('baseline')
    if base is None and op['active_at'] <= bar['time']:
        return bar
    if not base or base['time'] != bar['time'] or op['active_at'] >= bar['time'] + op['dt']:
        return None
    px = bar['close']
    seen = window if window and window['time'] == bar['time'] else None
    return dict(time=bar['time'], open=seen['open'] if seen else px, close=px, _partial=True,
                high=max(px, seen['high'] if seen else px, bar['high'] if bar['high'] > base['high'] else px),
                low=min(px, seen['low'] if seen else px, bar['low'] if bar['low'] < base['low'] else px))


class EntryLearning:
    def __init__(self, root, instance):
        self.root = Path(root)
        self.path = self.root / 'episodes_live' / f'.entry_pending_{instance}.json.gz'
        self.pending = None
        self.future = None
        self.memo = None
        self.seen = set()

    def initialize(self, episode, steps):
        """恢复既有模拟局时，不把升级前的旧决策重新当作新挂单。"""
        for step in steps or ():
            self.seen.add(_event_key(episode, step))

    def submit(self, *args, **kwargs):
        if C.ENTRY_LEARNING:
            self.future = _writer.submit(self._safe_process, *args, **kwargs)

    def _safe_process(self, *args, **kwargs):
        saved_seen = set(self.seen)
        try:
            self.process(*args, **kwargs)
        except Exception as exc:
            self.pending = None  # retry from last atomic snapshot, never advance twice
            self.seen = saved_seen
            LOG.warning('入场学习未完成，不影响模拟交易：%s', type(exc).__name__)

    def reference(self, market, *, ctx, state, cycle, facts, market_context):
        if not C.ENTRY_LEARNING or not C.ENTRY_REFERENCE or state.position is not None:
            return '', []
        source, symbol, interval = market
        t = int(ctx['time'].iloc[-1])
        fp = _fingerprint(ctx, facts, market_context)
        query = dict(source=source, symbol=symbol, interval=interval, cycle=cycle,
                     t=t + C.TF_SECONDS[interval], features=fp, stage='before')
        o = state.pending
        if o:
            memo = self.memo
            if not memo or memo['market'] != market or memo['entry'] != o.entry:
                return '', []
            fp.update(memo['features'])
            fp['current_distance_atr'] = abs(float(ctx['close'].iloc[-1]) - o.entry) / memo['atr']
            query.update(stage='waiting', kind=o.kind, side=o.side,
                         waited=max(0, (t - memo['t']) // C.TF_SECONDS[interval]))
        cards = entry_match.pick(self.root, query)
        return entry_match.render(cards), [c['id'] for c in cards]

    def _finish(self, op, end, results=None):
        rec = {k: v for k, v in op.items()
               if k not in ('shadow', 'baseline', 'market_facts', 'used_ids', 'episode')}
        if results and bool(op.get('filled_at')) == results['original']['filled']:
            rec.update(entry_review.review(rec, results))
        else:
            rec.update(incomplete=True, label='数据不足', eligible=False, quality=0.,
                       stance='neutral', strategy='original', delta_R=0.,
                       summary='行情中断、订单生效时间或成交记录无法核实，不作为参考。')
        rec.update(results=results or {}, end=end)
        _journal(self.root, rec)
        if not rec.get('incomplete') and end < C.TRAIN_END:
            entry_cards.record(self.root, rec)

    def process(self, market, episode, frame, steps, forming, costs, ids=(), manual_window=None):
        if self.pending is None:
            self.pending = []
            if self.path.exists():
                with gzip.open(self.path, 'rt', encoding='utf8') as f:
                    self.pending = json.load(f)['pending']
        latest = int(frame['time'].iloc[-1])
        if ids:
            entry_cards.note_used(self.root, ids, _id(market, episode, latest))
        changes = []
        for s in steps:
            ex = s.get('extra') or {}
            a = (s.get('decision') or {}).get('action')
            key = _event_key(episode, s)
            if key in self.seen:
                continue
            if a == 'filled':
                changes.append(('filled', s, key))
            elif ex.get('applied') and not ex.get('reverse_exit'):
                if a == 'cancel':
                    changes.append(('cancel', s, key))
                elif a in ('place_limit', 'place_stop') and s.get('pending') and not s.get('position'):
                    changes.append(('replace', s, key))
        if not self.pending and not changes:
            return
        keep = []
        for op in self.pending:
            dt = op['dt']
            if tuple(op[k] for k in ('source', 'symbol', 'interval')) != market:
                self._finish(op, latest + C.TF_SECONDS[market[2]])
                continue
            if (op['episode'] != episode and not op.get('filled_at')
                    and 'cancel_after' not in op):
                # 异常切换/丢弃存档时可能错过原始撤单步骤，不能把跨局继续等待当作原单仍有效。
                self._finish(op, latest + C.TF_SECONDS[market[2]])
                continue
            last = op['bars'][-1]['time'] if op['bars'] else op['t']
            if not op.get('filled_at') and 'cancel_after' not in op:
                for event, step, _ in changes:
                    if step['t'] <= op['t']:
                        continue
                    if event == 'filled':
                        if op['episode'] == episode:
                            op['filled_at'] = step['t']
                    else:
                        op.update(cancel_after=max(1, (step['t'] - op['t']) // dt),
                                  cancel_reason='expire' if step['extra'].get('auto_expire') else event)
                    break
            for row in frame[frame.time > last].to_dict('records'):
                bar = _bar(row)
                if bar['time'] != last + dt:
                    self._finish(op, bar['time'])
                    break
                if not op['bars']:
                    window = (manual_window.get('bar') if manual_window
                              and int(manual_window.get('time', -1)) == bar['time'] else None)
                    original_time = bar['time']
                    bar = _first_bar(op, bar, window)
                    if bar is None:
                        self._finish(op, original_time + dt)
                        break
                last = bar['time']
                results = entry_shadow.advance(op, bar)
                if results is not None:
                    self._finish(op, last + dt, results)
                    break
            else:
                keep.append(op)
        for event, step, _ in changes:
            if event != 'replace':
                continue
            op = _start(market, episode, step, frame, forming, costs, ids, manual_window)
            if op and not any(x['id'] == op['id'] for x in keep):
                keep.append(op)
        self.seen.update(key for _, _, key in changes)
        if keep or self.pending:
            _write_snapshot(self.path, {'version': 1, 'pending': keep})
        self.pending = keep
        current = next((x for x in reversed(keep) if x['episode'] == episode
                        and 'cancel_after' not in x and not x.get('filled_at')), None)
        self.memo = None if not current else dict(market=market, entry=current['order']['entry'],
            t=current['t'], atr=current['atr'], features={k: current['features'][k]
            for k in ('distance_atr', 'risk_atr', 'cost_r')})
