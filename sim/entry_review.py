"""One opportunity yields at most one counterfactual case, never a general rule."""
from __future__ import annotations

import math


_ACTIONS = {'closer02': '靠近0.2 ATR', 'closer04': '靠近0.4 ATR', 'dynamic': '动态改价',
            'extend': '继续等待', 'skip': '放弃交易', 'original': '原方案'}
_THRESHOLD = .5


def review(op: dict, results: dict) -> dict:
    base = results['original']
    original = base['net_R']

    def observe(why):
        return dict(label='观察', stance='neutral', strategy='original', delta_R=0.,
                    eligible=False, quality=0., summary=why)

    def case(label, stance, key):
        alt = results[key]['net_R']
        delta = alt - original
        return dict(label=label, stance=stance, strategy=key, delta_R=delta, eligible=True,
                    quality=round(min(1., .35 + .35 * abs(delta)), 4),
                    summary=f'单次模拟：原方案{original:+.2f}R，{_ACTIONS[key]}{alt:+.2f}R，净差{delta:+.2f}R。')

    if op.get('incomplete') or any(not math.isfinite(results[k]['net_R']) for k in _ACTIONS):
        return observe('行情或成交记录不完整，不作为参考。')
    if any(r.get('ambiguous') and not r.get('rejected') for r in results.values()):
        return observe('同根触价先后不确定，仅保留复盘。')
    ext = results['extend']
    if not base['filled'] and ext['filled'] and abs(ext['net_R']) >= _THRESHOLD:
        # Only expiry changes here: independent of price adjustment variants.
        if ext['net_R'] > 0:
            return case('撤单过早', 'active', 'extend')
        return case('正确撤单', 'patient', 'extend')

    # A clipped duplicate price, unchanged dynamic or rejected amendment must
    # never count as a second confirmation of a lucky parameter.
    distinct = set()
    choices = []
    # If the same executable price also worked after the waiting condition,
    # record the conditional (less aggressive) variant, not two votes.
    for key in ('dynamic', 'closer02', 'closer04'):
        alt = results[key]
        price = alt['entry']
        if alt.get('rejected') or price == base['entry'] or price in distinct:
            continue
        if key == 'dynamic' and not alt['filled']:
            continue
        distinct.add(price)
        choices.append((key, alt['net_R'] - original))
    if len(choices) < 2:
        return observe('缺少独立且合规的改价对照，仅保留复盘。')
    if base['filled'] and original <= -_THRESHOLD and all(
            results[key]['filled'] and results[key]['net_R'] <= -_THRESHOLD for key, _ in choices):
        return case('不应参与', 'patient', 'skip')
    better = [k for k, d in choices if d >= _THRESHOLD]
    worse = [k for k, d in choices if d <= -_THRESHOLD]
    # Prefer the least invasive qualifying change, not the ex post best P&L.
    if len(better) >= 2 and not worse and not base['filled']:
        return case('错过盈利', 'active', better[0])
    if len(worse) >= 2 and not better:
        if not base['filled']:
            return case('避开亏损', 'patient', worse[0])
        if original > 0:
            return case('入场价格优秀', 'patient', worse[0])
    return observe('各方案差异不足或结果不一致，仅保留复盘。')
