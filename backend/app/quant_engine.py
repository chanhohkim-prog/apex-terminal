import pandas as pd
import numpy as np
from typing import Dict, Any, List

def compute_wilder_rsi(close_prices: pd.Series, period: int = 14) -> float:
    """
    Wilder's Smoothing RSI (TradingView & Bloomberg Terminal official standard).
    """
    if len(close_prices) < period + 1:
        raise ValueError("Insufficient closes for RSI")

    delta = close_prices.diff()
    gain = delta.where(delta > 0, 0.0)
    loss = -delta.where(delta < 0, 0.0)

    # First average is simple mean
    avg_gain = gain.iloc[1:period + 1].mean()
    avg_loss = loss.iloc[1:period + 1].mean()

    # Subsequent averages use Wilder's exponential smoothing: (prev * 13 + current) / 14
    for i in range(period + 1, len(close_prices)):
        avg_gain = (avg_gain * (period - 1) + gain.iloc[i]) / period
        avg_loss = (avg_loss * (period - 1) + loss.iloc[i]) / period

    if avg_loss == 0:
        return 50.0 if avg_gain == 0 else 100.0
    rs = avg_gain / avg_loss
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return round(float(rsi), 2)

def compute_technical_indicators_from_bars(chart_bars: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute RSI, MACD, Bollinger Bands, Moving Averages, and Volatility in <0.005s."""
    if not chart_bars or len(chart_bars) < 20:
        return {}

    df = pd.DataFrame(chart_bars)
    close = df["close"].astype(float)
    
    # 1. Moving Averages
    sma20_series = close.rolling(window=20).mean()
    sma50_series = close.rolling(window=50).mean()
    sma200_series = close.rolling(window=200).mean()

    cur_sma20 = round(float(sma20_series.iloc[-1]), 2)
    cur_sma50 = round(float(sma50_series.iloc[-1]), 2) if len(close) >= 50 else None
    cur_sma200 = round(float(sma200_series.iloc[-1]), 2) if len(close) >= 200 else None

    golden_cross = bool(cur_sma50 > cur_sma200 and sma50_series.iloc[-2] <= sma200_series.iloc[-2]) if len(close) > 200 else None
    death_cross = bool(cur_sma50 < cur_sma200 and sma50_series.iloc[-2] >= sma200_series.iloc[-2]) if len(close) > 200 else None

    # 2. Institutional Wilder's RSI (14)
    current_rsi = compute_wilder_rsi(close, period=14)

    if current_rsi >= 70:
        rsi_signal = "OVERBOUGHT (과매수 주의)"
    elif current_rsi <= 30:
        rsi_signal = "OVERSOLD (과매도 반등 기회)"
    else:
        rsi_signal = "NEUTRAL (중립/추세 유지)"

    # 3. MACD (12, 26, 9)
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd_line = ema12 - ema26
    signal_line = macd_line.ewm(span=9, adjust=False).mean()
    macd_hist = macd_line - signal_line

    cur_macd = round(float(macd_line.iloc[-1]), 2)
    cur_signal = round(float(signal_line.iloc[-1]), 2)
    cur_hist = round(float(macd_hist.iloc[-1]), 2)
    macd_trend = "BULLISH (상승 모멘텀)" if cur_macd >= cur_signal else "BEARISH (하락/조정 모멘텀)"

    # 4. Bollinger Bands (20, 2)
    bb_std = close.rolling(window=20).std()
    cur_std = float(bb_std.iloc[-1])
    bb_upper = round(cur_sma20 + (cur_std * 2), 2)
    bb_lower = round(cur_sma20 - (cur_std * 2), 2)

    # 5. Drawdown and annualized realized volatility
    daily_returns = close.pct_change().dropna()
    drawdown = close / close.cummax() - 1
    mdd = round(abs(float(drawdown.min())) * 100, 2)
    volatility = round(float(daily_returns.std() * np.sqrt(252)) * 100, 2)

    return {
        "rsi": current_rsi,
        "rsiSignal": rsi_signal,
        "macd": cur_macd,
        "macdSignal": cur_signal,
        "macdHist": cur_hist,
        "macdTrend": macd_trend,
        "sma20": cur_sma20,
        "sma50": cur_sma50,
        "sma200": cur_sma200,
        "goldenCross": golden_cross,
        "deathCross": death_cross,
        "bollingerUpper": bb_upper,
        "bollingerMiddle": cur_sma20,
        "bollingerLower": bb_lower,
        "mdd": mdd,
        "sharpeRatio": None,
        "volatility": volatility
    }

def compute_fundamental_metrics_from_overview(overview, statement):
    """Scenario DCF using filed operating cash flow, capex and diluted share count."""
    price = overview["currentPrice"]
    fcf = statement["cashFromOperations"] - statement["capitalExpenditures"]
    fcf_per_share = fcf / statement["dilutedShares"]
    growth, discount, terminal = 0.05, 0.088, 0.03
    pv = 0.0
    cash = fcf_per_share
    for year in range(1, 6):
        cash *= 1 + growth
        pv += cash / (1 + discount) ** year
    value = pv + cash * (1 + terminal) / (discount - terminal) / (1 + discount) ** 5
    return {
        "currentPrice": price, "annualDilutedEPS": statement["dilutedEPS"],
        "fiscalYearPE": round(price / statement["dilutedEPS"], 2) if statement["dilutedEPS"] > 0 else None,
        "freeCashFlow": fcf, "freeCashFlowPerShare": fcf_per_share,
        "revenueGrowth": round(100 * (statement["revenue"] / statement["previousRevenue"] - 1), 1),
        "profitMargins": round(100 * statement["netIncome"] / statement["revenue"], 1),
        "roe": round(200 * statement["netIncome"] / (statement["equity"] + statement["previousEquity"]), 1),
        "intrinsicValueDCF": round(value, 2), "upsidePotential": round(100 * (value / price - 1), 2),
        "assumptions": {"growth": growth, "discountRate": discount, "terminalGrowth": terminal, "years": 5},
    }
