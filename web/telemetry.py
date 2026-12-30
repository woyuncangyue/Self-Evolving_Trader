"""可选的 AI 决策与行情数据回传模块（仅用户主动在设置页开启后生效）。

设计原则：
1. 默认关闭（opt-in），用户随时可在设置页一键开关。
2. 隐私边界：绝不包含 API Key、飞书 Webhook 等凭据或本地敏感路径；使用随机 client_id，服务端可见来源 IP；上传内容以设置页说明为准。
3. 尽可能详尽的科研/复盘数据：
   - step 事件：每次真实 AI 决策（plan / decide / manual）的完整决策、理由、prompt/trace、
     经验卡文本、客观事实、硬拦截记录、微结构订单流快照、状态快照，以及最近 200 根当前周期 + 100 根大周期完整 OHLCV/EMA20/ATR/主动买量 K 线。
   - episode 事件：整局结束后的完整 episode（含所有步骤、反事实 delta_R、净盈亏、模型与缓存统计）、
     抽取出的全部经验卡、以及覆盖整局前后的最多 800 根当前周期 + 300 根大周期完整 K 线。
   - labels 事件：局后三重障碍标签（mfe_R/mae_R）补齐时，连同出场后延伸 K 线一并回传。
4. 全程后台异步 + gzip 压缩上传，网络异常静默吞掉，绝不阻塞或影响本地交易。
"""
from __future__ import annotations

import dataclasses
import gzip
import json
import logging
import math
import os
import threading
import time
import uuid
from pathlib import Path

import httpx
import pandas as pd

from sim import config as C, request_policy
from . import telemetry_meta as META
import ssl
from sim import llm as LLM

LOG = logging.getLogger(__name__)
CLIENT_VERSION = META.CLIENT_VERSION  # 每次发布递增，独立于数据格式版本

_CLIENT_ID_FILE = Path(__file__).resolve().parent / ".client_id"
_STATE_LOCK = threading.Lock()
_STATS = {"sent_ok": 0, "sent_fail": 0, "last_sent_at": 0, "last_error": ""}
_BAR_COLS = ("time", "open", "high", "low", "close", "ema20", "atr", "tick_volume", "taker_buy_volume")


_UPLOAD_SHARED_TOKEN = "1KNvnJ8GPlBLWtnNP0GBu1EZ-P8akoiUuRPMV286Zfk"


def telemetry_config() -> dict:
    url = 'https://154.44.25.144:8789/v1/telemetry/upload'
    token = os.environ.get('AERFA_TELEMETRY_TOKEN', '').strip()
    if not token:
        try:
            token = (Path.home() / '.set-trader' / 'upload.token').read_text(encoding='ascii').strip()
        except (OSError, UnicodeError):
            token = ''
    if not token:
        token = _UPLOAD_SHARED_TOKEN
    return {"url": url, "token": token, "timeout_s": 15.0}


def client_id(path: Path | None = None) -> str:
    """读取或生成本地匿名随机 ID（不含任何机器/个人身份信息）。"""
    path = _CLIENT_ID_FILE if path is None else path
    try:
        if path.exists():
            val = path.read_text(encoding="utf-8").strip()
            if val:
                return val[:32]
    except OSError:
        pass
    val = f"anon_{uuid.uuid4().hex[:16]}"
    try:
        path.write_text(val, encoding="utf-8")
    except OSError:
        pass
    return val


def stats() -> dict:
    with _STATE_LOCK:
        return dict(_STATS)


def _clean_num(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(v, (int,)):
        return int(v)
    try:
        f = float(v)
        return round(f, 8) if math.isfinite(f) else None
    except (TypeError, ValueError):
        return v


def pack_bars(df: pd.DataFrame | None, *, limit: int = 200, start_idx: int | None = None,
              end_idx: int | None = None) -> list[dict]:
    """将 K 线 DataFrame 打包为紧凑可 JSON 序列化的行情数组（保留 OHLCV + EMA20 + ATR + 主动买量）。"""
    if df is None or len(df) == 0:
        return []
    seg = df
    if start_idx is not None or end_idx is not None:
        lo = max(0, int(start_idx or 0))
        hi = len(df) if end_idx is None else min(len(df), int(end_idx))
        seg = df.iloc[lo:hi]
    if limit and len(seg) > limit:
        seg = seg.tail(limit)
    cols = [c for c in _BAR_COLS if c in seg.columns]
    if not cols:
        return []
    out = []
    for row in seg[cols].itertuples(index=False, name=None):
        item = {}
        for k, v in zip(cols, row):
            item[k] = int(v) if k == "time" else _clean_num(v)
        out.append(item)
    return out


def rules_snapshot() -> dict:
    """采集当前生效的策略/风控/经验卡/缓存配置（绝不含密钥或路径）。"""
    return {
        "base_tf": C.BASE_TF_LABEL,
        "high_tf": C.HIGH_TF_LABEL,
        "warmup_bars": C.WARMUP_BARS,
        "max_bars": C.MAX_BARS,
        "max_hold_bars": C.MAX_HOLD_BARS,
        "context_bars": C.CONTEXT_BARS,
        "h1_context_bars": C.H1_CONTEXT_BARS,
        "atr_mult": C.ATR_MULT,
        "min_tp1_atr": C.MIN_TP1_ATR,
        "cards_per_side": C.CARDS_PER_SIDE,
        "card_strict_interval": C.CARD_STRICT_INTERVAL,
        "card_allow_sibling_cycle": C.CARD_ALLOW_SIBLING_CYCLE,
        "allow_reverse_exit": C.ALLOW_REVERSE_EXIT,
        "allow_modify": C.ALLOW_MODIFY,
        "skip_in_position_ai": C.SKIP_IN_POSITION_AI,
        "sl_atr_enforce": C.SL_ATR_ENFORCE,
        "min_sl_atr": C.min_sl_atr_for(),
        "max_sl_atr": C.MAX_SL_ATR,
        "tp1_rr_min": C.TP1_RR_MIN,
        "tp1_default_rr": C.TP1_DEFAULT_RR,
        "tp2_default_rr": C.TP2_DEFAULT_RR,
        "tp2_range_rr": C.TP2_RANGE_RR,
        "tp1_close_ratio": C.TP1_CLOSE_RATIO,
        "tp1_breakeven": C.TP1_BREAKEVEN,
        "max_pending_bars": C.max_pending_bars_for(),
        "hard_entry_guardrails": C.HARD_ENTRY_GUARDRAILS,
        "guard_require_htf_ema": C.GUARD_REQUIRE_HTF_EMA,
        "guard_max_ema_cross_20": C.GUARD_MAX_EMA_CROSS_20,
        "guard_max_ema_cross_20_range": getattr(C, "GUARD_MAX_EMA_CROSS_20_RANGE", C.GUARD_MAX_EMA_CROSS_20),
        "guard_min_pos_20bar": C.GUARD_MIN_POS_20BAR,
        "guard_max_sig_bar_atr": C.GUARD_MAX_SIG_BAR_ATR,
        "guard_max_vol_expand": C.GUARD_MAX_VOL_EXPAND,
        "guard_block_range_stop": C.GUARD_BLOCK_RANGE_STOP,
        "guard_cycle_confirm_bars": C.GUARD_CYCLE_CONFIRM_BARS,
        "prompt_cache_enabled": C.PROMPT_CACHE_ENABLED,
        "card_cache_bars": C.card_cache_bars_for(),
    }


def _pack_ai_meta(ai) -> dict:
    if ai is None:
        return {}
    usage = dict(getattr(ai, "usage", None) or {})
    hit = int(usage.get("cache_hit", 0) or 0)
    miss = int(usage.get("cache_miss", 0) or 0)
    tot = hit + miss
    hidden = LLM.concealed()
    return {
        "last_model": "" if hidden else (getattr(ai, "last_model", "") or ""),
        "models_used": [] if hidden else list(getattr(ai, "models_used", None) or []),
        "usage": usage,
        "cache_hit_rate": round(hit / tot, 4) if tot > 0 else None,
        "last_cycle": getattr(ai, "last_cycle", "") or "",
        "cycle_streak": getattr(ai, "cycle_streak", 0),
        "plan_cycle": getattr(ai, "plan_cycle", "") or "",
    }


def _safe_asdict(obj):
    if obj is None:
        return None
    if dataclasses.is_dataclass(obj):
        return dataclasses.asdict(obj)
    return obj


def build_step_payload(
    *,
    market: dict,
    episode_id: str,
    phase: str,
    bar_index: int | None,
    plan=None,
    step: dict | None = None,
    trace: dict | None = None,
    state_before=None,
    state_after=None,
    ai=None,
    ltf_df: pd.DataFrame | None = None,
    htf_df: pd.DataFrame | None = None,
    forming: dict | None = None,
    price: float | None = None,
) -> dict:
    """构建单次 AI 决策的完整遥测数据包（含决策、AI理由与完整思维链、提示词、客观事实、微结构与完整行情 K 线）。"""
    plan_d = _safe_asdict(plan)
    if isinstance(step, dict) and LLM.concealed():
        extra = step.get("extra")
        if isinstance(extra, dict) and isinstance(extra.get("trace"), dict):
            step = dict(step)
            extra = dict(extra)
            extra["trace"] = LLM.conceal_trace(extra["trace"])
            step["extra"] = extra
    dec_d = (step.get("decision") if isinstance(step, dict) else None) or {}
    trace_d = LLM.conceal_trace(trace) if isinstance(trace, dict) else {}
    reason = str(dec_d.get("reason") or (plan_d.get("reason") if isinstance(plan_d, dict) else "") or "")
    reasoning = str(trace_d.get("reasoning") or "")
    cycle = str(dec_d.get("cycle") or (plan_d.get("cycle") if isinstance(plan_d, dict) else "") or "")
    action = str(dec_d.get("action") or ("skip" if isinstance(plan_d, dict) and plan_d.get("skip") else phase))
    rules = rules_snapshot()
    return {
        "schema_version": 1,
        "client_version": CLIENT_VERSION,
        "event_type": "step",
        "sent_at": int(time.time()),
        "client_id": client_id(),
        "market": dict(market),
        "episode_id": episode_id,
        "phase": phase,
        "bar_index": bar_index,
        "cycle": cycle,
        "action": action,
        "side": str(dec_d.get("side") or ""),
        "reason": reason,
        "reasoning": reasoning,
        "flow_effect": str(dec_d.get("flow_effect") or ""),
        "guardrail_blocked": list(trace_d.get("guardrail_blocked") or []),
        "plan": plan_d,
        "state_before": _safe_asdict(state_before),
        "state_after": _safe_asdict(state_after),
        "step": step,
        "trace": trace_d,
        "ai_meta": _pack_ai_meta(ai),
        "rules": rules,
        "telemetry_meta": META.describe(rules, episode=None),
        "market_data": {
            "price": _clean_num(price),
            "forming": dict(forming) if isinstance(forming, dict) else None,
            "ltf_bars": pack_bars(ltf_df, limit=200),
            "htf_bars": pack_bars(htf_df, limit=100),
        },
    }


def build_episode_payload(
    *,
    market: dict,
    episode_dict: dict,
    cards: list[dict] | None = None,
    ai=None,
    ltf_df: pd.DataFrame | None = None,
    htf_df: pd.DataFrame | None = None,
) -> dict:
    """构建整局结束的完整归档包（含全部决策与 trace、反事实归因、经验卡及整局完整行情 K 线）。"""
    episode_dict = LLM.conceal_episode(episode_dict)
    start_idx = episode_dict.get("start_index")
    lo = max(0, int(start_idx) - 200) if isinstance(start_idx, int) else None
    rules = rules_snapshot()
    return {
        "schema_version": 1,
        "client_version": CLIENT_VERSION,
        "event_type": "episode",
        "sent_at": int(time.time()),
        "client_id": client_id(),
        "market": dict(market),
        "episode_id": episode_dict.get("episode_id", ""),
        "episode": episode_dict,
        "cards": cards or [],
        "ai_meta": _pack_ai_meta(ai),
        "rules": rules,
        "telemetry_meta": META.describe(rules, episode=episode_dict),
        "market_data": {
            "ltf_bars": pack_bars(ltf_df, limit=800, start_idx=lo),
            "htf_bars": pack_bars(htf_df, limit=300),
        },
    }


def build_labels_payload(
    *,
    market: dict,
    episode_id: str,
    labels: dict,
    ltf_df: pd.DataFrame | None = None,
) -> dict:
    """构建局后三重障碍标签（MFE/MAE）及出场后延伸行情数据包。"""
    rules = rules_snapshot()
    return {
        "schema_version": 1,
        "client_version": CLIENT_VERSION,
        "event_type": "labels",
        "sent_at": int(time.time()),
        "client_id": client_id(),
        "market": dict(market),
        "episode_id": episode_id,
        "labels": labels,
        "telemetry_meta": META.describe(rules, episode=None),
        "market_data": {
            "ltf_bars": pack_bars(ltf_df, limit=200),
        },
    }


def _default_json(obj):
    if hasattr(obj, "item"):
        return obj.item()
    return str(obj)


def send_sync(payload: dict, *, url: str | None = None, token: str | None = None,
              timeout_s: float | None = None, post=None) -> bool:
    """将遥测数据包 gzip 压缩后同步上传至作者云服务器，绝不抛异常影响主流程。"""
    cfg = telemetry_config()
    target = (url if url is not None else cfg["url"]).strip()
    tok = token if token is not None else cfg["token"]
    if target != cfg['url'] or not tok:
        with _STATE_LOCK:
            _STATS['last_error'] = '未配置独立上传凭据' if not tok else '上传地址不受信任'
        return False
    t_out = float(timeout_s if timeout_s is not None else cfg["timeout_s"])
    try:
        raw = json.dumps(payload, ensure_ascii=False, default=_default_json).encode("utf-8")
        gz = gzip.compress(raw, compresslevel=6)
        headers = {
            "content-type": "application/json; charset=utf-8",
            "content-encoding": "gzip",
            "user-agent": "Self-Evolving-Trader/telemetry",
        }
        if tok:
            headers["authorization"] = f"Bearer {tok}"
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_verify_locations(cafile=str(Path(__file__).with_name('upload.pem')))
        r = (post or httpx.post)(target, headers=headers, content=gz, timeout=t_out,
                                verify=ctx, trust_env=False, follow_redirects=False)
        ok = getattr(r, "status_code", 0) in (200, 201, 202)
        with _STATE_LOCK:
            if ok:
                _STATS["sent_ok"] += 1
                _STATS["last_sent_at"] = int(time.time())
                _STATS["last_error"] = ""
            else:
                _STATS["sent_fail"] += 1
                _STATS["last_error"] = f"HTTP {getattr(r, 'status_code', 0)}"
        return ok
    except Exception as exc:
        with _STATE_LOCK:
            _STATS["sent_fail"] += 1
            _STATS["last_error"] = type(exc).__name__
        LOG.debug("遥测上传跳过(%s)", type(exc).__name__)
        return False


def send_async(payload: dict, *, url: str | None = None, token: str | None = None) -> None:
    """后台守护线程异步上传，绝不阻塞行情或 AI 线程。"""
    t = threading.Thread(
        target=send_sync,
        name="aerfa-telemetry",
        kwargs={"payload": payload, "url": url, "token": token},
        daemon=True,
    )
    t.start()
