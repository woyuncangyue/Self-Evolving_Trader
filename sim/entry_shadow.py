"""Incremental, JSON-only shadow orders. No live state, ticks, network or model calls."""
from __future__ import annotations

import math

from . import config as C
from .engine import ExecutionCosts, Order, _fill_pending


def _init(op):
    o = op['order']
    costs = ExecutionCosts(**op.get('costs', {}))
    # Freeze risk settings once, never switch a global market/timeframe on restore.
    p = dict(sign=1 if op['side'] == 'buy' else -1, stop=op['kind'] == 'stop',
             fee=(costs.spread / 2 + costs.slippage + costs.commission) / 10000,
             min_rr=op.get('min_rr', C.TP1_RR_MIN),
             min_sl=op.get('min_sl_atr', C.min_sl_atr_for(op['interval']) if C.SL_ATR_ENFORCE else 0),
             max_sl=op.get('max_sl_atr', C.MAX_SL_ATR if C.SL_ATR_ENFORCE else 1e12),
             max_cost=op.get('max_cost_r', C.GUARD_MAX_EST_COST_R),
             max_pos=C.GUARD_MAX_POS_20BAR, guard=C.HARD_ENTRY_GUARDRAILS,
             range_stop=C.GUARD_BLOCK_RANGE_STOP)
    if op['side'] not in ('buy', 'sell') or op['kind'] not in ('limit', 'stop') or not (
            all(math.isfinite(v) for v in (o['entry'], o['sl'], o['tp1'], o['tp2'], op['atr'], op['close']))
            and op['atr'] > 0 and p['sign'] * (o['entry'] - o['sl']) > 0
            and p['sign'] * (o['tp1'] - o['entry']) > 0 and p['sign'] * (o['tp2'] - o['tp1']) >= 0
            and 0 <= op['ratio'] <= 1 and op['hold'] > 0 and op['wait'] > 0):
        raise ValueError('invalid entry shadow parameters')
    rows = {key: dict(entry=o['entry'], sl=o['sl'], tp1=o['tp1'], tp2=o['tp2'],
                      filled=False, exit=None, waited=0, net_R=0., gross_R=0., outcome='')
            for key in ('original', 'closer02', 'closer04', 'dynamic', 'extend', 'skip')}
    rows['skip'].update(outcome='放弃交易', entry=0.)
    for name, factor in (('closer02', .2), ('closer04', .4)):
        _adjust(op, p, rows[name], factor, op['close'])
    return {'rules': p, 'rows': rows}


def _adjust(op, p, r, factor, last):
    # Keep the original structural exits: reject the amendment instead of moving
    # targets/stop to make its RR look executable. No crossing into a market order.
    side = p['sign']
    toward = -side if p['stop'] else side
    base = op['order']['entry']
    gap = toward * (op['close'] - base)
    px = base + toward * min(gap * .8, factor * op['atr'])
    risk = side * (px - r['sl'])
    valid = (gap > 0 and px > 0 and toward * (last - px) > 0 and risk > 0
             and p['min_sl'] - 1e-9 <= risk / op['atr'] <= p['max_sl'] + 1e-9
             and side * (r['tp1'] - px) >= (p['min_rr'] - 1e-9) * risk)
    if p['guard']:
        valid &= 2 * p['fee'] * px <= p['max_cost'] * risk
        valid &= not (p['stop'] and p['range_stop'] and op.get('cycle') == '震荡区间')
        facts = op.get('market_facts') or op.get('facts') or {}
        lo, hi = facts.get('low_20'), facts.get('high_20')
        if lo is not None and hi is not None and hi > lo:
            pos = lambda price: ((price - lo) if side == 1 else (hi - price)) / (hi - lo)
            valid &= (max if p['stop'] else min)(pos(last), pos(px)) <= p['max_pos']
    if valid:
        r.update(entry=px, rejected=False)
    elif r['entry'] == base:
        r['rejected'] = True


def _exit(op, p, r, bar, first):
    """Mirror the no-tick engine in trade-direction coordinates, with frozen TP rules."""
    sign = p['sign']
    entry, sl, tp1, tp2 = (sign * r[k] for k in ('entry', 'sl', 'tp1', 'tp2'))
    lo, hi = sorted((sign * bar['low'], sign * bar['high']))
    cl, opened = sign * bar['close'], sign * bar['open']
    if first:
        at_open = opened >= entry if p['stop'] else opened <= entry
        if not at_open:
            # The opposite wick might predate the fill. Only the close is certain.
            if p['stop']:
                if lo <= sl and cl > sl:
                    r['ambiguous'] = True
                lo = cl
            else:
                if hi >= tp1 and cl < tp1:
                    r['ambiguous'] = True
                hi = cl
        elif opened <= sl or opened >= tp1:
            r['ambiguous'] = True  # gap through a protective/target price
    just_half = False
    if not r.get('half_closed'):
        if lo <= sl:
            if hi >= tp1:
                r['ambiguous'] = True
            return r['sl'], '止损'
        if hi >= tp1:
            r['half_closed'] = just_half = True
            r['tp1_time'] = bar['time']
            if tp1 == tp2:
                return r['tp2'], '止盈'
    if r.get('half_closed'):
        guard = entry if op['breakeven'] else sl
        hit_guard = (cl if just_half and op['breakeven'] else lo) <= guard
        if hit_guard and hi >= tp2:
            r['ambiguous'] = True
        if hit_guard:
            return sign * guard, '保本' if op['breakeven'] else '止损'
        if hi >= tp2:
            return r['tp2'], '止盈'
    if r['held'] >= op['hold']:
        return bar['close'], '超时平仓'
    return None, ''


def _step(op, p, name, r, bar, n):
    if r['outcome']:
        return
    first = not r['filled']
    if first:
        wait = op['wait']
        if op.get('cancel_after') is not None:
            wait = min(wait, op['cancel_after'])
        if name == 'extend':
            wait += 3
        if n > wait:
            r['outcome'] = '撤单'
            return
        if name == 'dynamic' and n in (3, 5):
            last = op['bars'][-2]['close']
            if p['sign'] * (last - op['close']) > 0:
                _adjust(op, p, r, r.get('adjustment', 0.) + .2, last)
                r['adjustment'] = abs(r['entry'] - op['order']['entry']) / op['atr']
        order = Order(op['kind'], op['side'], r['entry'], r['sl'], r['tp1'], r['tp2'])
        r['waited'] = n
        if not _fill_pending(order, bar):
            # Only fully unfilled bars have an unambiguous waiting range. Keep
            # this in the outcome, not the feature vector used at placement.
            nearest = max(0., bar['low'] - r['entry'], r['entry'] - bar['high']) / op['atr']
            r['nearest_atr'] = min(r.get('nearest_atr', nearest), nearest)
            moves = [p['sign'] * (bar[k] - op['close']) / op['atr'] for k in ('low', 'high')]
            r['favorable_atr'] = max(r.get('favorable_atr', 0.), *moves)
            r['adverse_atr'] = min(r.get('adverse_atr', 0.), *moves)
            if n == wait:
                r['outcome'] = '撤单' if name != 'extend' and op.get('cancel_after') == n else '超时未成交'
            return
        r.update(filled=True, fill_time=bar['time'], held=0)
    r['held'] += 1
    px, outcome = _exit(op, p, r, bar, first)
    if outcome:
        split = op['ratio'] if r.get('half_closed') else 0.
        avg_exit = split * r['tp1'] + (1 - split) * px
        risk = abs(r['entry'] - r['sl'])
        gross = p['sign'] * (avg_exit - r['entry']) / risk
        cost = (avg_exit + r['entry']) * p['fee'] / risk
        r.update(exit=px, outcome=outcome, exit_time=bar['time'],
                 gross_R=gross, cost_R=cost, net_R=gross - cost)


def advance(op: dict, bar: dict) -> dict | None:
    """Consume one closed, post-activation OHLC. Concurrent markets share no state."""
    bars = op.setdefault('bars', [])
    t = int(bar['time'])
    if t <= (bars[-1]['time'] if bars else op['t']):
        return None
    if t < op['active_at'] and not (bar.get('_partial') and t + op['dt'] > op['active_at']):
        op['incomplete'] = True
        return None
    values = {k: float(bar[k]) for k in ('open', 'high', 'low', 'close')}
    if not all(math.isfinite(x) for x in values.values()) or not all(
            values['low'] <= values[k] <= values['high'] for k in ('open', 'close')):
        raise ValueError('invalid entry shadow OHLC')
    if 'shadow' not in op:
        op['shadow'] = _init(op)
    shadow = op['shadow']
    rows = shadow['rows']
    if all(r['outcome'] for r in rows.values()):
        return rows
    bars.append(dict(time=t, **values))
    for name, r in rows.items():
        _step(op, shadow['rules'], name, r, bars[-1], len(bars))
    return rows if all(r['outcome'] for r in rows.values()) else None
