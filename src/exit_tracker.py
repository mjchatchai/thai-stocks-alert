"""
Exit Tracker for Thai SET 6-Button Strategy (Bot 2):
1. Close-Based Stop Loss + Catastrophic Intraday Guard (-1.5R / Gap-Down Open) -> Full Exit
2. Pre-TP1 Breakeven Ratchet (+1.0R) -> Moves SL to Breakeven
3. Target TP1 (+1.5R) Hit -> Partial Exit (50% or 100% for 1 Board Lot) + Move SL to Breakeven
4. Target TP2 (+3.0R) Hit -> Partial Exit 50% of remaining runner
5. Trailing EMA 21 Stop / 6 Red Buttons -> Exit remaining runner
"""
from typing import Dict, List, Tuple
import pandas as pd
from .indicators import round_to_set_tick


class Thai6ButtonExitTracker:
    def __init__(self, config: Dict):
        self.config = config
        self.tp1_ratio = float(config.get("tp1_sell_ratio", 0.5))
        self.tp1_r = float(config.get("tp1_r_multiple", 1.5))
        self.tp2_r = float(config.get("tp2_r_multiple", 3.0))
        self.be_ratchet_r = float(config.get("be_ratchet_r_multiple", 1.0))
        self.board_lot = int(config.get("board_lot_size", 100))
        self.trailing_ema = int(config.get("trailing_ema", 21))

    def evaluate_position(self, position: Dict, df: pd.DataFrame, action_today: str = "") -> Tuple[Dict, List[Dict]]:
        actions = []
        pos = dict(position)
        tk = pos.get("ticker", "")

        df_clean = df.dropna(subset=["Close", "High", "Low"])
        if df_clean.empty:
            return pos, actions

        close = df_clean["Close"]
        high = df_clean["High"]
        low = df_clean["Low"]

        curr_close = float(close.iloc[-1])
        curr_high = float(high.iloc[-1])
        curr_low = float(low.iloc[-1])
        curr_open = float(df_clean["Open"].iloc[-1]) if "Open" in df_clean.columns and pd.notna(df_clean["Open"].iloc[-1]) else curr_close
        date_str = str(df_clean.index[-1])[:10]

        ema21 = float(close.ewm(span=self.trailing_ema, adjust=False).mean().iloc[-1])

        entry = float(pos.get("entry_price") or pos.get("buy_price") or curr_close)
        if entry <= 0:
            entry = curr_close
        sl = float(pos.get("current_sl") or pos.get("stop_loss") or round(entry * 0.95, 2))
        risk_per_share = float(pos.get("risk_per_share") or max(0.01, round(entry - sl, 2)))
        curr_shares = int(pos.get("current_shares", pos.get("shares", self.board_lot)))
        initial_shares = int(pos.get("initial_shares", pos.get("shares", curr_shares)))
        target_tp1 = float(pos.get("target_3r") or round_to_set_tick(entry + self.tp1_r * risk_per_share, round_mode="up"))
        target_tp2 = float(pos.get("target_5r") or round_to_set_tick(entry + self.tp2_r * risk_per_share, round_mode="up"))
        tp1_hit = bool(pos.get("tp1_hit", False))
        tp2_hit = bool(pos.get("tp2_hit", False))
        be_ratchet_hit = bool(pos.get("be_ratchet_hit", False))

        pos["entry_price"] = round(entry, 2)
        pos["current_sl"] = round(sl, 2)
        pos["risk_per_share"] = round(risk_per_share, 2)
        pos["current_shares"] = curr_shares
        pos["initial_shares"] = initial_shares
        pos["target_3r"] = round(target_tp1, 2)
        pos["target_5r"] = round(target_tp2, 2)
        pos["current_price"] = round(curr_close, 2)
        pos["unrealized_pnl"] = round((curr_close - entry) * curr_shares, 2)

        # Skip exit evaluation on the same bar as entry (days_held == 0)
        entry_date_str = str(pos.get("entry_date") or pos.get("buy_date") or "")[:10]
        if entry_date_str and date_str <= entry_date_str:
            self._update_metrics(pos, entry, risk_per_share, initial_shares, curr_close)
            return pos, actions

        # 1. Close-Based Stop Loss + Catastrophic Intraday Disaster Guard
        disaster_sl = round_to_set_tick(max(0.01, sl - 0.5 * risk_per_share), round_mode="down")
        if curr_open <= sl or curr_close <= sl or curr_low <= disaster_sl:
            if curr_open <= sl:
                exit_price = round(curr_open, 2)
            elif curr_low <= disaster_sl:
                exit_price = round(min(curr_close, disaster_sl), 2)
            else:
                exit_price = round(curr_close, 2)

            pnl = round((exit_price - entry) * curr_shares, 2)
            pos["status"] = "CLOSED_SL"
            pos["exit_price"] = exit_price
            pos["exit_date"] = date_str
            pos["exit_reason"] = (
                "Breakeven Stop Loss Hit"
                if (tp1_hit or be_ratchet_hit or sl >= entry)
                else "Stop Loss Hit (Close-Confirmed)"
            )
            pos["total_realized_pnl"] = round(pos.get("total_realized_pnl", 0.0) + pnl, 2)
            pos["current_shares"] = 0

            actions.append({
                "type": "STOP_LOSS",
                "ticker": tk,
                "shares_sold": curr_shares,
                "price": exit_price,
                "pnl": pnl,
                "message": f"🛑 {tk} ปิดหลุดจุด Stop Loss ที่ {exit_price:.2f} ฿ (ปิดสถานะ {curr_shares:,} หุ้น | PnL: {pnl:+,.0f} ฿)"
            })
            self._update_metrics(pos, entry, risk_per_share, initial_shares, exit_price)
            return pos, actions

        # 1.5 Pre-TP1 Breakeven Ratchet (+1.0R)
        ratchet_price = round_to_set_tick(entry + (self.be_ratchet_r * risk_per_share), round_mode="up")
        if not tp1_hit and not be_ratchet_hit and curr_high >= ratchet_price and curr_high < target_tp1 and curr_shares > 0:
            pos["be_ratchet_hit"] = True
            pos["current_sl"] = round_to_set_tick(max(float(pos.get("current_sl", sl)), entry), round_mode="down")
            sl = pos["current_sl"]
            actions.append({
                "type": "BREAKEVEN_RATCHET",
                "ticker": tk,
                "new_sl": sl,
                "message": f"🛡 {tk} บวกแตะ +{self.be_ratchet_r:.1f}R (@ {ratchet_price:.2f} ฿) -> ยก Stop Loss มาบังทุนที่ {sl:.2f} ฿"
            })

        # 2. Target TP1 (+1.5R) Hit
        if not tp1_hit and curr_high >= target_tp1 and curr_shares > 0:
            pos["tp1_hit"] = True
            pos["be_ratchet_hit"] = True
            pos["current_sl"] = round_to_set_tick(max(float(pos.get("current_sl", entry)), entry), round_mode="down")

            if curr_shares <= self.board_lot:
                sell_qty = curr_shares
                pnl = round((target_tp1 - entry) * sell_qty, 2)
                pos["status"] = "CLOSED_TP1"
                pos["exit_price"] = target_tp1
                pos["exit_date"] = date_str
                pos["exit_reason"] = f"Target TP1 (+{self.tp1_r:.1f}R) Hit (100% Exit for 1 Board Lot)"
                pos["total_realized_pnl"] = round(pos.get("total_realized_pnl", 0.0) + pnl, 2)
                pos["current_shares"] = 0
                curr_shares = 0

                actions.append({
                    "type": "TP1_FULL",
                    "ticker": tk,
                    "shares_sold": sell_qty,
                    "price": target_tp1,
                    "pnl": pnl,
                    "message": (
                        f"🎯 {tk} ถึงเป้าหมาย TP1 (+{self.tp1_r:.1f}R) ที่ {target_tp1:.2f} ฿!\n"
                        f"• ปิดทำกำไร 100% ({sell_qty:,} หุ้น) ล็อคกำไร +{pnl:,.0f} ฿ (+{self.tp1_r:.1f}R)"
                    )
                })
                self._update_metrics(pos, entry, risk_per_share, initial_shares, target_tp1)
                return pos, actions
            else:
                raw_sell = int(curr_shares * self.tp1_ratio)
                sell_qty = (raw_sell // self.board_lot) * self.board_lot
                if sell_qty == 0:
                    sell_qty = self.board_lot
                if sell_qty >= curr_shares:
                    sell_qty = curr_shares - self.board_lot

                pnl = round((target_tp1 - entry) * sell_qty, 2)
                pos["current_shares"] = curr_shares - sell_qty
                pos["total_realized_pnl"] = round(pos.get("total_realized_pnl", 0.0) + pnl, 2)
                curr_shares = pos["current_shares"]

                actions.append({
                    "type": "TP1_PARTIAL",
                    "ticker": tk,
                    "shares_sold": sell_qty,
                    "price": target_tp1,
                    "pnl": pnl,
                    "message": (
                        f"🎯 {tk} ถึงเป้าหมาย TP1 (+{self.tp1_r:.1f}R) ที่ {target_tp1:.2f} ฿!\n"
                        f"• ขายทำกำไร 50% ({sell_qty:,} หุ้น) ล็อคกำไร +{pnl:,.0f} ฿\n"
                        f"• ยก Stop Loss บังทุนมาที่ {pos['current_sl']:.2f} ฿ (ไม้นี้ไร้ความเสี่ยงแล้ว 100%!)"
                    )
                })

        # 3. Target TP2 (+3.0R) Hit
        if pos.get("tp1_hit", False) and not tp2_hit and curr_high >= target_tp2 and curr_shares > 0:
            pos["tp2_hit"] = True
            if curr_shares <= self.board_lot:
                sell_qty = curr_shares
                pnl = round((target_tp2 - entry) * sell_qty, 2)
                pos["status"] = "CLOSED_TP2"
                pos["exit_price"] = target_tp2
                pos["exit_date"] = date_str
                pos["exit_reason"] = f"Target TP2 (+{self.tp2_r:.1f}R) Hit (Final Exit)"
                pos["total_realized_pnl"] = round(pos.get("total_realized_pnl", 0.0) + pnl, 2)
                pos["current_shares"] = 0
                curr_shares = 0

                actions.append({
                    "type": "TP2_FULL",
                    "ticker": tk,
                    "shares_sold": sell_qty,
                    "price": target_tp2,
                    "pnl": pnl,
                    "message": (
                        f"🎯🎯 {tk} ถึงเป้าหมายใหญ่ TP2 (+{self.tp2_r:.1f}R) ที่ {target_tp2:.2f} ฿!\n"
                        f"• ปิดทำกำไรไม้สุดท้าย ({sell_qty:,} หุ้น) กำไร +{pnl:,.0f} ฿"
                    )
                })
                self._update_metrics(pos, entry, risk_per_share, initial_shares, target_tp2)
                return pos, actions
            else:
                raw_sell = (curr_shares // 2 // self.board_lot) * self.board_lot
                sell_qty = max(self.board_lot, raw_sell)
                if sell_qty >= curr_shares:
                    sell_qty = curr_shares - self.board_lot

                pnl = round((target_tp2 - entry) * sell_qty, 2)
                pos["current_shares"] = curr_shares - sell_qty
                pos["total_realized_pnl"] = round(pos.get("total_realized_pnl", 0.0) + pnl, 2)
                curr_shares = pos["current_shares"]

                actions.append({
                    "type": "TP2_PARTIAL",
                    "ticker": tk,
                    "shares_sold": sell_qty,
                    "price": target_tp2,
                    "pnl": pnl,
                    "message": (
                        f"🎯🎯 {tk} ถึงเป้าหมายใหญ่ TP2 (+{self.tp2_r:.1f}R) ที่ {target_tp2:.2f} ฿!\n"
                        f"• ขายทำกำไรก้อนสอง ({sell_qty:,} หุ้น) กำไร +{pnl:,.0f} ฿\n"
                        f"• หุ้นที่เหลือ {curr_shares:,} หุ้น ปล่อยรันต่อด้วย Daily EMA {self.trailing_ema}"
                    )
                })

        # 4. Trailing EMA 21 Stop / SELL_NOW for Runner
        if curr_shares > 0 and (action_today == "SELL_NOW" or (pos.get("tp1_hit", False) and curr_close < ema21)):
            exit_reason = "6 Red Buttons SELL_NOW Exit" if action_today == "SELL_NOW" else f"Trailing Stop Exit (Closed below EMA {self.trailing_ema})"
            pnl = round((curr_close - entry) * curr_shares, 2)
            pos["status"] = "CLOSED_TRAILING" if pos.get("tp1_hit", False) else "CLOSED_SELL_NOW"
            pos["exit_price"] = round(curr_close, 2)
            pos["exit_date"] = date_str
            pos["exit_reason"] = exit_reason
            pos["total_realized_pnl"] = round(pos.get("total_realized_pnl", 0.0) + pnl, 2)
            pos["current_shares"] = 0

            actions.append({
                "type": "TRAILING_EXIT",
                "ticker": tk,
                "shares_sold": curr_shares,
                "price": round(curr_close, 2),
                "pnl": pnl,
                "message": (
                    f"📉 {tk} {exit_reason} ที่ {curr_close:.2f} ฿\n"
                    f"• ปิดทำกำไรหุ้นส่วนรันเทรนด์ {curr_shares:,} หุ้น ({pnl:+,.0f} ฿)"
                )
            })

        self._update_metrics(pos, entry, risk_per_share, initial_shares, curr_close)
        return pos, actions

    def _update_metrics(self, pos: Dict, entry: float, risk_per_share: float, initial_shares: int, curr_close: float):
        initial_dollar_risk = initial_shares * risk_per_share
        tot_realized = float(pos.get("total_realized_pnl", 0.0))
        rem_shares = int(pos.get("current_shares", 0))

        if rem_shares > 0:
            unrealized = round((curr_close - entry) * rem_shares, 2)
            pos["unrealized_pnl"] = unrealized
            blended_pnl = tot_realized + unrealized
        else:
            pos["unrealized_pnl"] = 0.0
            blended_pnl = tot_realized

        pos["current_r"] = round(blended_pnl / initial_dollar_risk, 2) if initial_dollar_risk > 0 else 0.0
        pos["total_pnl"] = round(blended_pnl, 2)
        pos["current_price"] = round(curr_close, 2)
