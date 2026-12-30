"""只读浏览入场案例、影子复盘和正在跟踪的订单。不暴露请求原文或用户身份。"""
from __future__ import annotations

from collections import Counter
import gzip
import json
from pathlib import Path
import re

from sim import entry_cards

ROOT = Path(__file__).resolve().parents[1]
VIEWS = {'cards', 'reviews', 'pending'}
_ID = re.compile(r'^[A-Za-z0-9_-]{1,80}$')
_PRIVATE = {'bars', 'context_bars', 'shadow', 'baseline', 'market_facts', 'episode',
            'used_ids', 'incomplete'}


def _public(row, *, detail=False):
    if not isinstance(row, dict):
        return None
    result = {k: v for k, v in row.items()
              if not k.startswith('_') and k not in _PRIVATE}
    if detail:
        result['bars'] = row.get('bars') if isinstance(row.get('bars'), list) else []
        result['context_bars'] = (row.get('context_bars')
                                  if isinstance(row.get('context_bars'), list) else [])
    return result


def _reviews(root):
    found = {}
    for path in sorted((root / 'episodes_live' / 'entry_reviews').glob('*.jsonl')):
        try:
            with path.open(encoding='utf-8-sig') as f:
                for line in f:
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                    except (ValueError, TypeError):
                        continue
                    if (isinstance(row, dict) and isinstance(row.get('id'), str)
                            and _ID.fullmatch(row['id'])):
                        found[row['id']] = row
        except OSError:
            continue
    return sorted(found.values(), key=lambda r: r.get('end', 0), reverse=True)


def _pending(root):
    rows = []
    for path in sorted((root / 'episodes_live').glob('.entry_pending_*.json.gz')):
        try:
            with gzip.open(path, 'rt', encoding='utf-8') as f:
                packet = json.load(f)
            for row in packet.get('pending', []):
                if (isinstance(row, dict) and isinstance(row.get('id'), str)
                        and _ID.fullmatch(row['id'])):
                    rows.append(_public(row, detail=True))
        except (OSError, EOFError, ValueError, TypeError, KeyError):
            continue
    return sorted([r for r in rows if r], key=lambda r: r.get('t', 0), reverse=True)


def _brief(row):
    row = _public(row)
    return row


def browse(label='', symbol='', offset=0, limit=30, view='cards', root=None):
    root = Path(root) if root is not None else ROOT
    if view not in VIEWS:
        raise ValueError('无效的查看类型')
    offset, limit = max(0, int(offset)), min(100, max(1, int(limit)))
    symbol = (symbol or '').strip().upper()
    label = (label or '').strip()
    cards = [_brief(c) for c in entry_cards.all_cards(root)]
    reviews = [_brief(r) for r in _reviews(root)]
    pending = [_brief(r) for r in _pending(root)]
    stats = {
        'cards': len(cards), 'pending': len(pending), 'reviews': len(reviews),
        'high': sum(r.get('status') == '高可信' for r in cards),
        'paused': sum(r.get('status') == '已暂停' for r in cards),
        'labels': dict(Counter(str(r.get('label') or '数据不足') for r in reviews)),
    }
    if symbol:
        cards = [r for r in cards if symbol in str(r.get('symbol', '')).upper()]
        reviews = [r for r in reviews if symbol in str(r.get('symbol', '')).upper()]
        pending = [r for r in pending if symbol in str(r.get('symbol', '')).upper()]
    if label:
        cards = [r for r in cards if r.get('label') == label]
        reviews = [r for r in reviews if r.get('label') == label]
    source = {'cards': cards, 'reviews': reviews, 'pending': pending}[view]
    return {'total': len(source), 'items': source[offset:offset + limit], 'stats': stats}


def detail(card_id, root=None):
    root = Path(root) if root is not None else ROOT
    if not isinstance(card_id, str) or not _ID.fullmatch(card_id):
        return None
    row = next((c for c in entry_cards.all_cards(root) if c.get('id') == card_id), None)
    full = next((r for r in _reviews(root) if r.get('id') == card_id), None)
    if row is None and full is None:
        full = next((r for r in _pending(root) if r.get('id') == card_id), None)
    if row is None and full is None:
        return None
    result = dict(row or {})
    if full:
        result.update(full)
    return _public(result, detail=True)
