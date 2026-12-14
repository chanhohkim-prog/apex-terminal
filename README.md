# 🚀 Project Apex Terminal (Next-Gen AI Bloomberg)

> **"Wall Street Analyst in a Box"** — LLM API 키 없이도 즉시 동작하는 실시간 미국 주식 멀티 에이전트 투자 분석 터미널

링크드인과 X(트위터)에서 가장 핫한 **AI Financial Analyst / AI Hedge Fund** 아키텍처를 블룸버그 터미널 감성(Black & Amber)의 웹 대시보드로 완벽 구현한 시스템입니다.

---

## 🏛️ 시스템 아키텍처 & 멀티 에이전트 위원회

```
                                [ Ticker Input (e.g. NVDA, AAPL) ]
                                                │
                                                ▼
                        ┌────────────────────────────────────────────────┐
                        │        Data Layer (Nasdaq, Yahoo Finance & SEC)       │
                        │    - Real-time Price & OHLCV History           │
                        │    - SEC 10-K, 20-F, 40-F and N-PORT filings│
                        │    - Live News Headlines & Market Indices      │
                        └───────────────────────┬────────────────────────┘
                                                │
                                                ▼
                        ┌────────────────────────────────────────────────┐
                        │      Quantitative Math & Indicator Engine      │
                        │    - Technical: RSI(14), MACD, SMA, Bollinger  │
                        │    - Fundamental: DCF Intrinsic Value, Margin  │
                        │    - Risk: Period Max Drawdown and Volatility │
                        └───────────────────────┬────────────────────────┘
                                                │
                 ┌──────────────┬───────────────┴───────────────┬──────────────┐
                 ▼              ▼                               ▼              ▼
        ┌────────────────┐ ┌────────────────┐         ┌────────────────┐ ┌────────────────┐
        │  📊 FUNDAMENTAL │ │  📈 TECHNICAL   │         │  📰 SENTIMENT  │ │   🛡️ RISK MGR   │
        │     ANALYST    │ │     ANALYST    │         │  & NEWS AGENT  │ │     AGENT      │
        │ (DCF/PER/Growth│ │(Momentum/Trend/│         │ (NLP Sentiment/│ │(MDD/Volatility/│
        │  Score 0-100)  │ │  Score 0-100)  │         │  Score 0-100)  │ │  Alloc & Stop) │
        └────────┬───────┘ └────────┬───────┘         └────────┬───────┘ └────────┬───────┘
                 │                  │                          │                  │
                 └──────────────────┼──────────────────────────┴──────────────────┘
                                    │
                                    ▼
                    ┌────────────────────────────────────────────────┐
                    │      👑 Chief Investment Officer (CIO) Agent   │
                    │   - Weighted Composite Score (0~100)           │
                    │   - Final Verdict: STRONG BUY / BUY / HOLD...  │
                    │   - DCF Scenario Value and Implied Upside (%)     │
                    │   - Executive Board Investment Memo            │
                    └───────────────────────┬────────────────────────┘
                                            │
                                            ▼
                    ┌────────────────────────────────────────────────┐
                    │     🖥️ Bloomberg Style Web Terminal UI        │
                    │   - Real-time Global Ticker Tape Scroller      │
                    │   - Interactive Candlestick / Area Chart       │
                    │   - Command Bar: NVDA <GO>, TSLA <GO>          │
                    │   - Multi-Agent Tabs & Live News Feed          │
                    └────────────────────────────────────────────────┘
```

---

## 💡 차별화 포인트

1. **Zero-Key Zero-Cost (API 키 불필요)**:
   - Nasdaq Trader 종목 목록, Yahoo Finance 시세·뉴스, SEC EDGAR Company Facts를 사용합니다. 데이터 제공처의 가용성 및 호출 제한이 적용됩니다.
2. **5인 멀티 에이전트 합의 알고리즘**:
   - 펀더멘털(35%), 테크니컬(25%), 센티먼트(20%), 리스크(20%)의 가중 평균으로 객관적이고 균형 잡힌 최종 투자 의결문(CIO Decision) 도출.
3. **블룸버그 특유의 시각적 카타르시스**:
   - Pitch Black 배경 + 시그니처 호박색(Amber `#FF9900`) + 네온 그린 포인트
   - 상단 실시간 글로벌 벤치마크 마켓 테이프(S&P500, 나스닥, 다우, VIX, 미10년물 국채, 비트코인)
   - 크로스헤어 십자선 & 거래량 볼륨 오버레이 인터랙티브 차트

---

## 데이터 검증 및 기록

미국 상장 종목을 Nasdaq Trader 목록에서 확인한 뒤 시세를 조회합니다. 목록에서 찾을 수 없으면 `404 symbol_not_found`를 반환합니다. 종목 목록 또는 시세 제공처 오류는 `503 provider_unavailable`로 구분합니다. 시세 캐시는 티커·기간·봉 간격별로 5분간 유효합니다. 갱신 실패 시 만료된 캐시는 `stale_cache`, 제공처가 돌려준 시세 자체가 5일을 넘으면 `stale_quote`입니다. 응답에 원본 출처와 기준 시각을 함께 제공합니다.

Yahoo Finance 호출 제한·장애 또는 최신 일봉 누락 시 무료 Market History 미국 주식 일봉을 사용합니다. 대체 가격은 제공처가 관측한 일봉 종가이며 해당 거래일을 표시합니다. 무료 전체 기간 조회는 최근 2년까지이며, 기간 조회 한도에 도달하면 실제 확보한 최근 최대 100개 봉의 시작일과 종료일을 표시합니다. 주식분할 이력을 확인할 수 없으면 시세·차트와 확인된 거래량·공시 자료를 표시하고 가격 성과 및 종합 의견은 보류합니다.

Yahoo의 마지막 일봉에서 종가만 누락된 경우, 같은 응답의 정규장 마감 체결가가 해당 일봉의 거래일·고저 범위·거래소 마감 시각과 일치하는지 확인합니다. 확인이 어려우면 다른 출처의 완전한 일봉을 조회합니다. 제공처 모두 최신 봉을 제공하지 못해도 검증된 Yahoo 시세와 이전 일봉은 각각의 기준일과 함께 표시합니다.

[증권 유형별 분석 범위와 실제 검증 결과](docs/us-coverage.md)에서 대표 종목, 공시 선택 기준, 보류 사유와 재현 방법을 확인할 수 있습니다.

- `GET /api/market/listing/{symbol}`은 시세 제공처의 상태와 별개로 상장 여부와 종목 유형을 확인합니다.
- `GET /api/analysis/deep-dive/{symbol}`의 `coverage.mode`는 시세(`quote`), 시장 지표(`market`), 발행사 재무(`issuer`), 펀드 공시(`fund`), 종합 분석(`full`) 중 제공한 분석 범위를 나타냅니다. `analysisStatus`는 종합 투자 의견의 생성 여부를 나타냅니다. `withheld`일 때도 `marketMetrics`, `issuerMetrics`, `fundMetrics`, `sources`와 `issues`에서 확인된 자료와 보류 사유를 볼 수 있습니다.
- 발행사 실적은 같은 SEC 10-K·20-F·40-F의 US GAAP 또는 IFRS 원통화 기준으로 제공합니다. 펀드에는 N-PORT 순자산과 해당 클래스 또는 신탁의 공시 수익률을 사용합니다. 주당 가치평가는 결산일부터 분할 이력이 확인되는 단일 티커 USD 보통주와 미국 회계기준 10-K에 한정합니다. 종합 의견에는 완전한 일봉 201개 이상과 최근 14일 내 종목별 뉴스도 필요합니다.

기존 SQLite 테이블과 원본 보고서는 보존됩니다. 기존 분석은 이력에서 `legacy_unverified`로 표시되고, 새 시세만 별도 테이블에 보관됩니다. 새 투자 의견과 출처 기록은 같은 트랜잭션으로 저장됩니다. `APEX_DB_PATH`로 테스트용 DB를 지정할 수 있으며 `APEX_USER_AGENT`로 SEC 요청에 사용할 운영자 연락처를 설정할 수 있습니다.

오프라인 회귀 테스트는 백엔드 의존성 설치 후 다음과 같이 실행합니다.

```bash
cd backend
python -m pip install 'httpx==0.28.1'
python -m unittest discover -s tests -v
```

## ⚡ 빠른 실행 방법 (One-Click)

### 방법 1: 원클릭 실행 (가장 추천)
프로젝트 루트의 **`start.bat`** 파일을 더블클릭하면 백엔드, 프론트엔드, 브라우저가 자동으로 켜집니다!

### 방법 2: 수동 실행
**1. 백엔드 (FastAPI)**
```bash
cd backend
.\venv\Scripts\python run.py
# Server runs on: http://127.0.0.1:8000
# API Docs: http://127.0.0.1:8000/docs
```

**2. 프론트엔드 (Next.js)**
```bash
cd frontend
npm run dev
# Dashboard runs on: http://localhost:3000
```

---

## ⌨️ 사용 예시
- 커맨드 바에 `NVDA` 입력 후 `<GO>` 클릭 (또는 상단 단축 버튼 클릭)
- 시세 기준 시각과 SEC 회계연도를 확인한 뒤, 종합 의견 또는 보류 사유를 확인합니다.
