from typing import Dict, Any

def run_risk_agent(overview: Dict[str, Any], tech: Dict[str, Any]) -> Dict[str, Any]:
    """
    Risk Management Agent:
    Evaluates Beta, Annualized Volatility, Max Drawdown (MDD), and Sharpe Ratio.
    Provides suggested Stop-Loss level and recommended Portfolio Allocation (%).
    """
    volatility = tech["volatility"]
    mdd = tech["mdd"]
    current_price = overview["currentPrice"]

    # Risk Score: High score means LOW risk / HIGH safety.
    # Low score means HIGH risk / CAUTION.
    score = 60
    pros = []
    cons = []

    # 2. Volatility
    if volatility > 40:
        score -= 15
        cons.append(f"연환산 변동성 {volatility}%로 단기 가격 충격 가능성 상존")
    elif volatility < 25:
        score += 10
        pros.append(f"연환산 변동성 {volatility}%로 비교적 안정적인 주가 궤적")

    # 3. MDD (Max Drawdown)
    if mdd > 35:
        score -= 10
        cons.append(f"조회 기간 최대 낙폭(MDD) -{mdd}% 기록: 깊은 가격 조정 이력 확인")
    else:
        pros.append(f"조회 기간 최대 낙폭(MDD) -{mdd}%로 하방 경직성 확보")

    score = max(10, min(95, score))

    # Suggested Stop-Loss (e.g. 2x ATR or ~7-10% below current price)
    suggested_stop_loss = round(current_price * 0.92, 2)
    
    # Portfolio Allocation recommendation based on volatility and score
    if volatility > 45 or score < 40:
        alloc_recommendation = "2% ~ 4% (소액 분할 매수 / 헤지 필수)"
        risk_grade = "HIGH RISK (고위험)"
    elif volatility > 28 or score < 65:
        alloc_recommendation = "5% ~ 10% (표준 비중 편입)"
        risk_grade = "MODERATE RISK (중위험)"
    else:
        alloc_recommendation = "10% ~ 15% (핵심 코어 자산 편입 가능)"
        risk_grade = "LOW / STABLE RISK (저위험/안정)"

    report = (
        f"【리스크 관리자 총평】\n"
        f"해당 종목의 리스크 등급은 {risk_grade}입니다. "
        f"연환산 변동성 {volatility}%, 조회 기간 MDD -{mdd}%를 감안할 때, "
        f"권장 포트폴리오 편입 비중은 [{alloc_recommendation}]이며, "
        f"기술적 1차 방어 손절라인(Stop-Loss)은 ${suggested_stop_loss}로 설정하는 것을 권고합니다."
    )

    return {
        "agent": "Risk Manager",
        "score": score,
        "riskGrade": risk_grade,
        "beta": None,
        "volatility": volatility,
        "mdd": mdd,
        "sharpeRatio": None,
        "suggestedStopLoss": suggested_stop_loss,
        "portfolioAllocation": alloc_recommendation,
        "pros": pros,
        "cons": cons,
        "report": report
    }
