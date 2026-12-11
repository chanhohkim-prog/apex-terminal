import sqlite3
import time
from fastapi import APIRouter, HTTPException
from app.sources import DataError, iso
from app.financials import get_financials
from app.data_fetcher import NEWS, fetch_ticker_bundle, get_ticker_news, market_date
from app.quant_engine import compute_technical_indicators_from_bars, compute_fundamental_metrics_from_overview
from app.agents.fundamental import run_fundamental_agent
from app.agents.technical import run_technical_agent
from app.agents.sentiment import run_sentiment_agent
from app.agents.risk import run_risk_agent
from app.agents.cio import run_cio_agent
from app.database import save_analysis_to_db, get_recent_analysis_history

router = APIRouter(prefix="/api/analysis", tags=["AI Analysis"])

@router.get("/deep-dive/{symbol}")
def run_deep_dive_analysis(
    symbol: str,
    period: str = "1y",
    force_refresh: bool = False
):
    bundle = fetch_ticker_bundle(symbol, range_period=period, force_refresh=force_refresh)
    overview, bars = bundle["overview"], bundle["chartBars"]
    symbol = overview["symbol"]
    sources = {"listing": bundle["listing"], "prices": bundle["priceSource"]}
    issues = []
    tech = compute_technical_indicators_from_bars(bars)
    history_message = None
    if len(bars) < 201:
        history_message = f"확인된 일봉 {len(bars)}개를 표시합니다. 종합 의견에는 201개 이상이 필요합니다."
    elif bundle["incompleteBars"] or bars[-1]["time"] != market_date(bundle["quoteTime"]):
        history_message = "일부 거래일의 OHLCV가 누락되어 완전한 일봉만 표시하고 종합 의견은 보류합니다."
    if history_message:
        issues.append({"code": "insufficient_history", "source": sources["prices"]["source"],
                       "message": history_message})

    fund = None
    statement = None
    try:
        statement, sources["financials"] = get_financials(symbol, bundle["listing"], force_refresh)
        fiscal_end = sources["financials"]["asOf"]
        if bundle["splitDates"] is None:
            raise DataError("unverified_share_basis", "대체 시세에는 주식분할 이력이 없어 주당 가치평가를 보류합니다.",
                            sources["prices"]["source"], 422)
        if any(day > fiscal_end for day in bundle["splitDates"]):
            raise DataError("unverified_share_basis", "공시 이후 주식분할로 주당 수치의 환산이 필요합니다.",
                            sources["financials"]["source"], 422)
        if not bars or bars[0]["time"] > fiscal_end:
            raise DataError("unverified_share_basis", "공시 이후 주식분할 이력을 확인할 수 있도록 조회 기간을 늘려 주세요.",
                            sources["prices"]["source"], 422)
        fund = compute_fundamental_metrics_from_overview(overview, statement)
    except DataError as exc:
        issues.append({**exc.detail, "component": "financials"})

    news = []
    try:
        news = get_ticker_news(symbol)
        sources["news"] = {"source": NEWS, "fetchedAt": iso(time.time()), "symbol": symbol}
        if not news:
            issues.append({"code": "insufficient_news", "source": NEWS,
                           "message": "최근 14일간 종목 연결과 출처가 확인된 기사가 없습니다."})
    except DataError as exc:
        issues.append({**exc.detail, "component": "news"})

    payload = {
        "symbol": symbol, "overview": overview, "chartData": bars, "news": news,
        "technicalIndicators": tech, "fundamentalMetrics": fund, "financialInputs": statement,
        "sources": sources, "issues": issues, "committee": None,
        "analysisStatus": "withheld" if issues else "complete",
    }
    if issues:
        return payload
    fundamental = run_fundamental_agent(overview, fund)
    technical = run_technical_agent(overview, tech)
    sentiment = run_sentiment_agent(overview, news)
    risk = run_risk_agent(overview, tech)
    payload["committee"] = {
        "cio": run_cio_agent(overview, fundamental, technical, sentiment, risk),
        "fundamental": fundamental, "technical": technical, "sentiment": sentiment, "risk": risk,
    }
    try:
        save_analysis_to_db(symbol, payload)
    except sqlite3.Error as exc:
        raise HTTPException(503, detail={"code": "history_unavailable", "message": "분석 기록 저장에 실패했습니다."}) from exc
    return payload


@router.get("/history/{symbol}")
def get_symbol_analysis_history(symbol: str, limit: int = 10):
    """Retrieve historical AI verdicts and scores for a specific ticker from SQLite."""
    try:
        return get_recent_analysis_history(symbol=symbol, limit=limit)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch history: {str(e)}")

@router.get("/history")
def get_global_analysis_history(limit: int = 20):
    """Retrieve most recent AI analysis runs across all tickers."""
    try:
        return get_recent_analysis_history(symbol=None, limit=limit)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch global history: {str(e)}")
