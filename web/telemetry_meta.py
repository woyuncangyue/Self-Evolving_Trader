"""Small, allow-listed metadata for opt-in telemetry. No prompts or secrets.

Entry reviews are local simulation results that can be produced after the episode
packet was built. Each new completed journal line is attached once to the next
packet. Existing history is never back-filled on first use.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import threading

from sim import config as C

CLIENT_VERSION = '2026.12.29.1'
ENGINE_VERSION = 'engine-2026.12.29.1'
ENTRY_VERSION = 'entry-2026.12.29.1'
MAX_REVIEWS = 5
_REVIEW_FIELDS = (
    'id', 'source', 'symbol', 'interval', 'cycle', 'kind', 'side', 't', 'active_at', 'dt',
    'end', 'order', 'atr', 'close', 'wait', 'hold', 'costs', 'ratio', 'breakeven', 'min_sl_atr',
    'max_sl_atr', 'min_rr', 'cancel_after', 'filled_at', 'features', 'results', 'label', 'stance',
    'strategy', 'delta_R', 'quality', 'eligible', 'incomplete', 'traditional_card_id',
)
_RESULT_FIELDS = ('entry', 'sl', 'tp1', 'tp2', 'filled', 'fill_time', 'waited', 'outcome', 'exit',
                  'exit_time', 'net_R', 'gross_R', 'cost_R', 'rejected', 'ambiguous', 'half_closed')
_RISK_KEYS = (
    'base_tf', 'high_tf', 'max_hold_bars', 'max_pending_bars', 'max_bars', 'tp1_close_ratio',
    'tp1_breakeven', 'min_sl_atr', 'max_sl_atr', 'tp1_rr_min', 'tp1_default_rr', 'tp2_default_rr',
    'tp2_range_rr', 'sl_atr_enforce', 'allow_reverse_exit', 'allow_modify', 'hard_entry_guardrails',
    'guard_max_ema_cross_20', 'guard_max_sig_bar_atr', 'guard_max_vol_expand',
    'guard_block_range_stop', 'guard_require_htf_ema', 'guard_cycle_confirm_bars',
    'position_sizing_mode', 'skip_in_position_ai', 'cards_per_side', 'card_strict_interval',
    'card_allow_sibling_cycle',
)
_COST_KEYS = ('spread', 'slippage', 'commission')
_lock = threading.Lock()
_lib_cache = {}


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                                      separators=(',', ':')).encode('utf8')).hexdigest()


def risk_digest(rules):
    subset = {k: rules[k] for k in _RISK_KEYS if k in rules and (
        _number(rules[k]) or type(rules[k]) is bool or isinstance(rules[k], str) and len(rules[k]) <= 64)}
    return 'cfg_' + _hash(subset)[:24]


def cost_config(rules=None, episode=None):
    ex = (episode or {}).get('cost_bps')
    if not isinstance(ex, dict):
        ex = (rules or {}).get('cost_bps')
    if not isinstance(ex, dict):
        ex = {k: getattr(C, k.upper() + '_BPS', 0.0) for k in _COST_KEYS}
    return ({k: float(ex[k]) for k in _COST_KEYS}
            if all(_number(ex.get(k)) and ex[k] >= 0 for k in _COST_KEYS) else {})


def execution_precision(episode):
    ex = ((episode or {}).get('meta') or {}).get('execution')
    if not isinstance(ex, dict) or not ex:
        return 'unknown'
    modes = {name for flag, name in (('tick_used', 'tick'), ('minute_used', 'minute'),
                                     ('ohlc_approx', 'ohlc')) if ex.get(flag) is True}
    if len(modes) > 1:
        return 'mixed'
    if modes:
        return next(iter(modes))
    for key in ('fill_model', 'basis', 'primary_basis'):
        v = ex.get(key)
        if v in ('tick', 'minute', 'ohlc', 'mixed', 'intrabar'):
            return v
    return 'unknown'


def _active_rows_json(path):
    try:
        row = json.loads(path.read_text('utf8'))
    except (OSError, ValueError, RecursionError):
        return ()
    if not isinstance(row, dict):
        return ()
    ident = row.get('card_id') or row.get('id')
    if not isinstance(ident, str):
        return ()
    return ((ident, row.get('cycle'), row.get('symbol'), bool(row.get('seed'))),)


def library_version(root=None):
    """Identity of visible active cards only; usage counters do not churn it."""
    root = Path(root or C.ROOT)
    key = str(root.resolve())
    # Adding/replacing a card changes its symbol directory's mtime. A read count
    # or feedback counter rewrite does not change library identity or churn it.
    sig = []
    try:
        for folder in ('cards', 'entry_cards'):
            base = root / 'knowledge' / folder
            if not base.is_dir():
                continue
            sig.append((folder, base.stat().st_mtime_ns))
            for p in base.iterdir():
                if p.is_dir():
                    sig.append((folder + '/' + p.name, p.stat().st_mtime_ns))
        for p in sorted((root / 'knowledge' / 'entry_seed').glob('*.jsonl')):
            st = p.stat()
            sig.append(('entry_seed/' + p.name, st.st_mtime_ns, st.st_size))
    except OSError:
        return 'unknown'
    cached = _lib_cache.get(key)
    if cached and cached[0] == sig:
        return cached[1]
    rows = []
    try:
        for folder in ('cards', 'entry_cards'):
            for p in sorted((root / 'knowledge' / folder).glob('*/*.json')):
                rows.extend(_active_rows_json(p))
        for p in sorted((root / 'knowledge' / 'entry_seed').glob('*.jsonl')):
            try:
                for line in p.read_text('utf8-sig').splitlines():
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    if isinstance(row, dict) and isinstance(row.get('id'), str):
                        rows.append((row['id'], row.get('cycle'), row.get('symbol'), True))
            except (OSError, ValueError, RecursionError):
                continue
        value = 'lib_' + _hash(sorted(rows, key=str))[:24]
    except OSError:
        value = 'unknown'
    _lib_cache[key] = (sig, value)
    return value


def _compact_results(results):
    output = {}
    if not isinstance(results, dict):
        return output
    for name, result in results.items():
        if name not in ('original', 'closer02', 'closer04', 'dynamic', 'extend', 'skip') or not isinstance(result, dict):
            continue
        output[name] = {k: result[k] for k in _RESULT_FIELDS if k in result and (
            _number(result[k]) or type(result[k]) is bool or isinstance(result[k], str) and len(result[k]) <= 48)}
    return output


def _compact_review(rec):
    """Explicit whitelist; no summaries, prompts, paths or statistics from local cards."""
    row = {}
    for key in _REVIEW_FIELDS:
        value = rec.get(key)
        if key == 'features':
            row[key] = {k: v for k, v in value.items() if _number(v)} if isinstance(value, dict) else {}
        elif key == 'results':
            row[key] = _compact_results(value)
        elif key == 'costs':
            row[key] = {k: float(value[k]) for k in _COST_KEYS
                        if isinstance(value, dict) and _number(value.get(k))}
        elif key == 'order':
            row[key] = {k: value[k] for k in ('kind', 'side', 'entry', 'sl', 'tp1', 'tp2')
                        if isinstance(value, dict) and k in value and (
                            _number(value[k]) or isinstance(value[k], str) and len(value[k]) <= 8)}
        elif key == 'traditional_card_id':
            value = value if isinstance(value, str) else ''
            row['card_ref'] = hashlib.sha256(value.encode('utf8')).hexdigest()[:24] if value else None
        elif key == 'cycle' and value in C.CYCLES:
            row[key] = value
        elif key == 'label' and value in {'错过盈利', '避开亏损', '撤单过早', '正确撤单', '入场价格优秀', '不应参与', '观察'}:
            row[key] = value
        elif key == 'stance' and value in ('active', 'patient', 'neutral'):
            row[key] = value
        elif key == 'strategy' and value in {'closer02', 'closer04', 'dynamic', 'extend', 'skip', 'original'}:
            row[key] = value
        elif key in ('side', 'kind', 'id', 'source', 'symbol', 'interval') and isinstance(value, str) and len(value) <= 72 and re.fullmatch(r'[A-Za-z0-9_.:+#-]+', value):
            row[key] = value
        elif isinstance(value, (int, float, bool)) or value is None:
            if value is None or _number(value) or type(value) is bool or (key in ('eligible', 'incomplete') and type(value) is bool):
                row[key] = value
        elif isinstance(value, str) and len(value) <= 72 and re.fullmatch(r'[A-Za-z0-9_.:+-]+', value):
            row[key] = value
        elif key in ('t', 'active_at', 'dt', 'end', 'fill_time', 'fill_time') and type(value) is int:
            row[key] = value
    # Times and IDs are numeric/opaque; the whitelist deliberately excludes free text.
    for key in ('t', 'active_at', 'dt', 'end', 'fill_time', 'wait', 'hold'):
        if type(rec.get(key)) is int:
            row[key] = rec[key]
    return row


def _state_path(root):
    return Path(root) / 'episodes_live' / '.telemetry_meta_state.json'


def _new_reviews(root, limit=MAX_REVIEWS):
    folder = Path(root) / 'episodes_live' / 'entry_reviews'
    state_path = _state_path(root)
    try:
        state = json.loads(state_path.read_text('utf8'))
    except (OSError, ValueError):
        state = None
    files = sorted(folder.glob('*.jsonl')) if folder.is_dir() else []
    cursors = state.get('journal_offsets', {}) if isinstance(state, dict) else None
    first_use = not isinstance(cursors, dict)
    cursors = dict(cursors) if not first_use else {}
    reviews, changed = [], first_use
    for p in files:
        name = p.name
        try:
            size = p.stat().st_size
            offset = int(cursors.get(name, 0))
            if offset < 0 or offset > size:
                offset = 0
                changed = True
            if first_use:
                # Do not disclose historical local journals on the first rollout.
                cursors[name] = size
                continue
            if offset == size or len(reviews) >= limit:
                continue
            with p.open('rb') as f:
                f.seek(offset)
                chunk = f.read(min(512 * 1024, size - offset))
            lines = chunk.splitlines(keepends=True)
            consumed = 0
            for raw in lines:
                if len(reviews) >= limit:
                    break
                if not raw.endswith(b'\n'):
                    break
                consumed += len(raw)
                try:
                    rec = json.loads(raw.decode('utf-8-sig'))
                except (ValueError, UnicodeError):
                    continue
                if not isinstance(rec, dict) or not isinstance(rec.get('id'), str):
                    continue
                reviews.append(_compact_review(rec))
            if consumed:
                cursors[name] = offset + consumed
                changed = True
        except OSError:
            continue
    if state is None:
        # Create a cursor for files that first appear in the same call.
        for p in files:
            cursors.setdefault(p.name, 0)
    if changed:
        try:
            state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = state_path.with_name(f'.telemetry_meta_state.{os.getpid()}.{threading.get_ident()}.tmp')
            tmp.write_text(json.dumps({'version': 1, 'journal_offsets': cursors}, sort_keys=True), 'utf8')
            os.replace(tmp, state_path)
        except OSError:
            pass
    return reviews


def describe(rules=None, episode=None, *, root=None, consume=True):
    rules = rules or {}
    root = root or C.ROOT
    with _lock:
        reviews = _new_reviews(root) if consume else []
        return {
            'schema_version': 1,
            'client_version': CLIENT_VERSION,
            'engine_version': ENGINE_VERSION,
            'entry_version': ENTRY_VERSION,
            'risk_digest': risk_digest(rules),
            'execution_precision': execution_precision(episode),
            'cost_bps': cost_config(rules, episode),
            'library_version': library_version(root),
            'entry_reviews': reviews,
        }
