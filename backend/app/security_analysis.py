"""Match the metrics and the scope of the conclusion to the listed instrument."""
from app.quant_engine import compute_technical_indicators_from_bars

# The listing determines which filings can be relevant, never the other way round.
ISSUER_TYPES = {"common_stock", "adr", "other"}
FUND_TYPES = {"etf", "fund"}
PROFILES = {
    "common_stock": ("보통주", "재무비율은 발행사 전체 기준입니다. 주당 가치평가는 해당 티커와 공시의 주식 단위가 일치할 때만 제공합니다."),
    "adr": ("미국 예탁증권", "발행사 실적은 공시 통화 기준입니다. 예탁증권과 원주의 교환 비율을 가정하지 않습니다."),
    "other": ("증권 유형 미확정", "상장 명칭만으로 권리 구조를 확인하기 어렵습니다. SEC와 연결된 실적은 발행사 전체 기준입니다."),
    "etf": ("ETF·상장지수상품", "시장가격의 움직임과 펀드 공시를 구분합니다. 시장가격만으로 순자산가치 대비 괴리율을 계산할 수 없습니다."),
    "fund": ("펀드", "시장가격과 공시상 펀드 자산을 구분합니다. 주당 순자산가치가 없으면 할인율을 추정하지 않습니다."),
    "etn": ("상장지수증권", "가격 변동에는 발행사 신용위험과 지수 연동 조건이 영향을 줍니다. 기초지수 수익률을 대신하지 않습니다."),
    "preferred": ("우선주", "배당률과 상환수익률을 계산하려면 배당 조건, 기준 금액, 상환 일정을 확인해야 합니다."),
    "debt": ("채무증권", "만기수익률을 계산하려면 이자 지급 일정, 상환액과 만기 조건이 필요합니다."),
    "warrant": ("워런트", "행사가, 만기와 전환비율이 확인되지 않아 이론가와 내재가치를 계산하지 않습니다."),
    "right": ("인수권", "청약가격, 배정비율과 권리 행사기간을 확인하기 전에는 권리 가치를 산정하지 않습니다."),
    "unit": ("유닛", "구성 증권별 수량과 분리 조건이 확인되지 않아 각 증권의 가치를 합산하지 않습니다."),
}


def coverage(kind, mode):
    label, description = PROFILES[kind]
    return {"securityType": kind, "securityLabel": label, "mode": mode, "description": description}


def market_analysis(bundle):
    """Use only contiguous observations with a common share basis for price risk."""
    bars, splits = bundle["chartBars"], bundle["splitDates"]
    if not bars or bundle["incompleteBars"]:
        return {}, None
    notes = []
    if splits and max(splits) > bars[0]["time"]:
        last_split = max(splits)
        bars = [bar for bar in bars if bar["time"] >= last_split]
        notes.append("최근 분할일부터 계산했습니다.")
    if len(bars) < 2:
        return {}, None
    metrics = {
        "from": bars[0]["time"], "through": bars[-1]["time"], "sessions": len(bars),
        "averageDailyVolume": round(sum(bar["volume"] for bar in bars) / len(bars), 2),
    }
    if splits is None:
        metrics["note"] = "분할 이력이 없는 대체 시세입니다. 관측 거래량만 표시하고 가격 수익률과 위험 지표는 보류합니다."
        return {}, metrics
    tech = compute_technical_indicators_from_bars(bars)
    metrics["priceReturnPct"] = round(100 * (bars[-1]["close"] / bars[0]["close"] - 1), 2)
    notes.append("첫 일봉과 마지막 일봉의 종가 기준이며 배당·분배금은 제외합니다.")
    if tech:
        metrics.update(annualizedVolatilityPct=tech["volatility"], maxDrawdownPct=tech["mdd"])
    else:
        notes.append("변동성과 최대 낙폭은 일봉 20개부터 제공합니다.")
    metrics["note"] = " ".join(notes)
    return tech, metrics
