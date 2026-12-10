from typing import Dict, Any

def run_fundamental_agent(overview: Dict[str, Any], metrics: Dict[str, Any]) -> Dict[str, Any]:
    """
    Fundamental Analyst Agent:
    Evaluates valuation, earnings quality, balance sheet health, and DCF intrinsic value.
    Returns: Score (0-100), Verdict, Key Bullets, and Detailed Analysis Report.
    """
    score = 50
    pros = []
    cons = []

    pe = metrics["fiscalYearPE"]
    upside, roe = metrics["upsidePotential"], metrics["roe"]
    profit_margin, rev_growth = metrics["profitMargins"], metrics["revenueGrowth"]
    intrinsic_val, current_price = metrics["intrinsicValueDCF"], overview["currentPrice"]
    if pe is None:
        score -= 15
        cons.append("최근 연간 희석 EPS가 0 이하입니다.")
    elif pe < 22:
        score += 15
        pros.append(f"최근 회계연도 희석 EPS 기준 PER {pe}배")
    elif pe >= 45:
        score -= 10
        cons.append(f"최근 회계연도 희석 EPS 기준 PER {pe}배")

    # 2. Growth & Profitability
    if rev_growth > 15:
        score += 10
        pros.append(f"매출 성장률 {rev_growth}%로 강력한 외형 확장 지속")
    elif rev_growth < 0:
        score -= 10
        cons.append(f"매출 성장률 {rev_growth}%로 역성장 신호")

    if roe > 20:
        score += 10
        pros.append(f"ROE {roe}%로 뛰어난 자기자본 이익창출력 증명")
    elif roe < 5:
        score -= 8
        cons.append(f"ROE {roe}%로 자본 효율성이 다소 부진")

    if profit_margin > 20:
        score += 8
        pros.append(f"순이익률 {profit_margin}%로 두터운 마진 해자 보유")

    # 3. DCF Fair Value Upside
    if upside > 20:
        score += 10
        pros.append(f"DCF 산출 적정가(${intrinsic_val}) 대비 현주가(${current_price}) +{upside}% 상승 여력")
    elif upside < -15:
        score -= 8
        cons.append(f"DCF 산출 적정가 대비 현주가가 {abs(upside)}% 고평가 상태")

    # Clamp score
    score = max(10, min(95, score))

    if score >= 75:
        verdict = "STRONG VALUE & GROWTH (강력 펀더멘털)"
    elif score >= 55:
        verdict = "MODERATE (안정적 펀더멘털)"
    else:
        verdict = "WEAK (펀더멘털 경고/고평가)"

    report = (
        f"【펀더멘털 분석 총평】\n"
        f"현재 주가는 ${current_price}이며, DCF 기반 내재가치는 ${intrinsic_val} (상승여력 {upside:+.1f}%)로 추정됩니다. "
        f"연간 매출 성장률 {rev_growth}%, 순이익률 {profit_margin}%, 평균 자기자본 기준 ROE {roe}%. "
        f"모형 가정은 5년간 연 성장률 5%, 할인율 8.8%, 영구 성장률 3%입니다."
    )

    return {
        "agent": "Fundamental Analyst",
        "score": score,
        "verdict": verdict,
        "intrinsicValue": intrinsic_val,
        "upside": upside,
        "pros": pros,
        "cons": cons,
        "report": report
    }
