"""Deterministic risk rules applied after the AI proposes a trade.

The LLM never touches the ledger directly: every AI decision passes through
these rules first, and account-level drawdown / per-stock stop-loss and
take-profit can also create orders on their own.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from app.db import DEFAULT_RISK_SETTINGS

LOT = 100
EST_COMMISSION_RATE = 0.00025
EST_TRANSFER_RATE = 0.00001
MIN_COMMISSION = 5.0


@dataclass
class RiskParams:
    max_position_pct: float = 0.35
    max_trade_pct: float = 0.20
    min_cash_pct: float = 0.10
    max_drawdown_pct: float = 0.15
    stop_loss_pct: float = 0.10
    take_profit_pct: float = 0.30

    @classmethod
    def from_dict(cls, values: dict[str, Any]) -> "RiskParams":
        merged = dict(DEFAULT_RISK_SETTINGS)
        merged.update({k: float(v) for k, v in values.items() if k in DEFAULT_RISK_SETTINGS})
        return cls(**merged)

    def as_dict(self) -> dict[str, float]:
        return asdict(self)


def estimate_buy_fee(gross: float) -> float:
    if gross <= 0:
        return 0.0
    commission = max(MIN_COMMISSION, gross * EST_COMMISSION_RATE)
    return commission + gross * EST_TRANSFER_RATE


def _floor_lots(qty: float) -> int:
    return max(0, int(qty // LOT) * LOT)


def validate_decision(
    action: str,
    quantity: int,
    price: float,
    shares_held: int,
    cash: float,
    equity: float,
    risk_off: bool,
    params: RiskParams,
) -> dict[str, Any]:
    """Clamp or reject an AI trade proposal.

    Returns {"allowed": bool, "quantity": int, "note": str}. Buy quantities are
    rounded down to 100-share lots; sells above the holding are clamped to all
    shares held (odd lots may only be sold as a whole position).
    """
    action = str(action).lower().strip()
    try:
        requested = int(quantity)
    except (TypeError, ValueError):
        requested = 0

    if price <= 0 or equity <= 0:
        return {"allowed": False, "quantity": 0, "note": "价格或账户权益无效"}
    if action not in ("buy", "sell"):
        return {"allowed": False, "quantity": 0, "note": "非交易指令"}
    if requested <= 0:
        return {"allowed": False, "quantity": 0, "note": "数量必须为正整数"}

    if action == "sell":
        held = int(shares_held)
        if held <= 0:
            return {"allowed": False, "quantity": 0, "note": "当前无持仓，无法卖出"}
        if requested >= held:
            qty = held
            note = "" if requested == held else f"卖出数量超过持仓，已调整为全部 {held} 股"
        else:
            qty = _floor_lots(requested)
            if qty <= 0:
                return {"allowed": False, "quantity": 0, "note": "不足 1 手（100 股）"}
            note = "" if qty == requested else f"卖出数量按整手调整为 {qty} 股"
        if qty > held:
            qty = held
        return {"allowed": True, "quantity": qty, "note": note}

    # ---- buy -------------------------------------------------------------
    if risk_off:
        return {
            "allowed": False,
            "quantity": 0,
            "note": f"账户回撤达到上限（{params.max_drawdown_pct*100:.1f}%），风控禁止新开仓",
        }
    qty_lots = _floor_lots(requested)
    if qty_lots <= 0:
        return {"allowed": False, "quantity": 0, "note": "不足 1 手（100 股）"}

    max_trade_qty = _floor_lots((params.max_trade_pct * equity) / price)
    room_value = max(0.0, params.max_position_pct * equity - shares_held * price)
    max_position_qty = _floor_lots(room_value / price)

    budget = cash - params.min_cash_pct * equity
    if budget <= 0:
        max_cash_qty = 0
    else:
        # conservative: price already includes slippage at signal time is unknown,
        # so use the latest close as a proxy and iterate down if fees do not fit.
        max_cash_qty = _floor_lots(budget / (price * (1.0 + EST_COMMISSION_RATE + EST_TRANSFER_RATE)))
        while max_cash_qty > 0 and max_cash_qty * price + estimate_buy_fee(max_cash_qty * price) > budget:
            max_cash_qty -= LOT

    caps = {
        "单笔交易上限": max_trade_qty,
        "单票仓位上限": max_position_qty,
        "最低现金保留": max_cash_qty,
    }
    qty = min([qty_lots, *caps.values()])
    if qty <= 0:
        binding = "、".join(name for name, cap in caps.items() if cap < LOT)
        return {"allowed": False, "quantity": 0, "note": f"风控约束后不足 1 手（{binding or '可用资金不足'}）"}

    notes: list[str] = []
    if qty < qty_lots:
        binding = "、".join(name for name, cap in caps.items() if cap < qty_lots)
        notes.append(f"风控将数量从 {requested} 股调整为 {qty} 股（{binding}）")
    elif qty != requested:
        notes.append(f"买入数量按整手调整为 {qty} 股")
    return {"allowed": True, "quantity": qty, "note": "；".join(notes)}


def forced_exit_reason(avg_cost: float, price: float, shares: int, params: RiskParams) -> str | None:
    """Stop-loss / take-profit check on the latest close vs. average cost."""
    if shares <= 0 or avg_cost <= 0 or price <= 0:
        return None
    pnl = price / avg_cost - 1.0
    if params.stop_loss_pct > 0 and pnl <= -params.stop_loss_pct:
        return (
            f"风控止损：最新价较持仓成本 {pnl*100:+.2f}%，触及止损线 "
            f"-{params.stop_loss_pct*100:.1f}%，计划次日开盘清仓"
        )
    if params.take_profit_pct > 0 and pnl >= params.take_profit_pct:
        return (
            f"风控止盈：最新价较持仓成本 {pnl*100:+.2f}%，触及止盈线 "
            f"+{params.take_profit_pct*100:.1f}%，计划次日开盘清仓"
        )
    return None
