"""入场案例专用召回。只比较当前阶段已知的事实，不改变交易卡发放。"""
from __future__ import annotations

import math
import re

from . import config as C
from .card_features import similarity


# 白名单而非「USDT 后缀=币」：合约还可能是股票、金属等。未识别只准原品种。
_CRYPTO = set('BTC ETH BNB SOL XRP DOGE ADA TRX AVAX LINK SUI LTC BCH DOT TON '
              'NEAR UNI AAVE ETC POL ARB OP ATOM FIL PEPE SHIB WIF 1000PEPE '
              '1000SHIB HYPE XLM ZEC DASH INJ APT EOS ICP SEI FET WLD TAO'.split())
_METALS = {'XAU', 'XAUT', 'PAXG', 'XAG', 'XPT', 'XPD'}
_STOCKS = set('AAPL MSFT NVDA TSLA AMZN GOOGL META NFLX AMD INTC COIN MSTR'.split())
_FX = set('EUR USD GBP CAD JPY CHF AUD NZD'.split())
_STRATEGIES = {'closer02': '靠近0.2ATR', 'closer04': '靠近0.4ATR',
               'dynamic': '等待后重新定价', 'extend': '延长等待', 'skip': '放弃交易'}


def market_class(source, symbol):
    """分类只用于补充，现货/合约、数据源和交易所都不混用。"""
    symbol = symbol.upper()
    if source == 'tradingview':
        exchange, _, ticker = symbol.partition(':')
        if exchange in ('NASDAQ', 'NYSE') and ticker in _STOCKS:
            return exchange + ':stock'
        if exchange == 'OANDA' and ticker.endswith('.P'):
            return ''
        if exchange in ('BINANCE', 'OANDA'):
            feed = 'mt5' if exchange == 'OANDA' else (
                'binance' if ticker.endswith('.P') else 'binance_spot')
            family = market_class(feed, ticker.removesuffix('.P'))
            return f'{exchange}:{family}' if family else ''
    if source in ('binance_spot', 'binance'):
        m = re.fullmatch(r'([A-Z0-9]+)(USDT|USDC|FDUSD)', symbol)
        if m:
            base = m[1]
            for group, names in [('crypto', _CRYPTO), ('metal', _METALS), ('stock', _STOCKS)]:
                if base in names:
                    return source + ':' + group
    if source == 'mt5':
        # 经纪商自定义后缀的合约属性不明确，宁可不补。
        if len(symbol) == 6 and symbol[:3] in _FX and symbol[3:] in _FX:
            return 'mt5:fx'
        if symbol.endswith('USD') and symbol[:-3] in _METALS:
            return 'mt5:metal'
    return ''


def _similarity(query, card):
    # 市场指纹和挂单位置分开计算，不能用未来的等待时长或平仓结果排序。
    q, c = query.get('features') or {}, card.get('features') or {}
    facts = {k: v for k, v in q.items() if '.' in k}
    if not facts or len(facts.keys() & c.keys()) < max(2, len(facts) * .5):
        return 0.
    score = similarity(facts, c)
    if query.get('stage') == 'waiting':
        distances = []
        for key, scale in [('distance_atr', 1.), ('risk_atr', 2.), ('cost_r', .25)]:
            if isinstance(q.get(key), (int, float)) and isinstance(c.get(key), (int, float)):
                distances.append(min(1., abs(q[key] - c[key]) / scale))
        waited = query.get('waited', 0)
        path = card.get('waiting_atr') or []
        current = q.get('current_distance_atr')
        if isinstance(current, (int, float)) and 0 < waited <= len(path):
            distances.append(min(1., abs(current - path[waited-1])))
        if distances:
            score = .7 * score + .3 * (1 - sum(distances) / len(distances))
    return score


def comparable(rec, card):
    """后续证据比召回更严格：不跨品种验证，不重复统计相互重叠的行情。"""
    keys = ('source', 'symbol', 'interval', 'cycle', 'kind', 'side')
    return (all(rec.get(k) == card[k] for k in keys)
            and rec['t'] >= max(card['end'], card.get('last_verified', 0))
            and _similarity(dict(rec, stage='waiting'), card) >= .75)


def pick(root, query):
    from .entry_cards import cards_for
    src, sym, tf, cycle = (query.get(k) for k in ('source', 'symbol', 'interval', 'cycle'))
    cutoff = query.get('t') or 0
    if not (src and sym and tf in C.TF_SECONDS and cycle in C.CYCLES and cutoff > 0):
        return []
    waiting = query.get('stage') == 'waiting'
    if waiting and (query.get('side') not in ('buy', 'sell') or query.get('kind') not in ('limit', 'stop')):
        return []
    family = market_class(src, sym)
    best = {}
    for card in cards_for(root, cycle):
        if (card['interval'] != tf or card['source'] != src
                or max(card['end'], card.get('last_verified', 0)) >= min(cutoff, C.TRAIN_END)
                or card['status'] in ('已暂停', '已归档', '有争议')):
            continue
        same = sym == card['symbol']
        if not same and (not family or market_class(src, card['symbol']) != family):
            continue
        if waiting:
            if card['side'] != query['side'] or card['kind'] != query['kind']:
                continue
            if card['strategy'] == 'dynamic' and query.get('waited', 0) < 2:
                continue
        elif card['strategy'] in ('dynamic', 'extend'):
            continue
        sim = _similarity(query, card)
        if sim < (.55 if same else .75):
            continue
        confidence = (1 + card['supports']) / (2 + card['supports'] + card['opposes'])
        fresh = 2 ** (-(cutoff - card['end']) / (86400 * 30))
        score = .55 * sim + .15 * card['quality'] + .20 * confidence + .10 * fresh
        rank = (same, score, not card['seed'], card['end'], card['id'])
        stance = card['stance']
        if stance not in best or rank > best[stance][0]:
            best[stance] = rank, dict(card, cross_symbol=not same)
    if len(best) == 1:
        # 单边新案例容易强化追价/畏缩，必须有独立行情支持才准单独发。
        rank, one = next(iter(best.values()))
        if one['status'] not in ('已支持', '高可信') or rank[1] < .75:
            return []
    return [item[1] for item in sorted(best.values(), key=lambda item: item[0], reverse=True)]


def render(cards):
    """只拼白名单字段，不把原始文字、历史绝对价格、品种标识送入模型。"""
    if not cards:
        return ''
    lines = ['入场反事实案例，仅供条件匹配时参考，不是交易指令或普遍规律，不得绕过风控。']
    for c in cards[:2]:
        kind = ('做多' if c['side'] == 'buy' else '做空') + ('限价' if c['kind'] == 'limit' else '突破')
        tag = '同类市场跨品种' if c.get('cross_symbol') else '同品种'
        alt = _STRATEGIES[c['strategy']]
        context = []
        for key, label, unit in [('distance_atr', '原距', 'ATR'), ('pa.htf_slope_atr', '大周期EMA斜率', 'ATR'),
                                 ('pa.overlap_5', '近5棒重叠', ''), ('flow.imbalance', '买卖失衡', ''),
                                 ('cost_r', '成本', 'R')]:
            value = c['features'].get(key)
            if isinstance(value, (int, float)) and math.isfinite(value):
                context.append(f'{label}{value:.2f}{unit}')
        extra = '，' + '，'.join(context) if context else ''
        lines.append(f"{tag}·{c['cycle']}·{kind}{extra}：{c['label']}，{alt}相对原单"
                     f"净差{c['delta_R']:+.2f}R；后续支持{c['supports']}次，反驳{c['opposes']}次。")
    return '\n'.join(lines)
