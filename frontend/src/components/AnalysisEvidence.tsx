import { ExternalLink } from "lucide-react";

export interface AnalysisEvidenceData {
  coverage: {
    securityType: string;
    securityLabel: string;
    mode: "full" | "issuer" | "fund" | "market" | "quote";
    description: string;
  };
  marketMetrics: {
    from: string;
    through: string;
    sessions: number;
    priceReturnPct?: number;
    annualizedVolatilityPct?: number;
    maxDrawdownPct?: number;
    averageDailyVolume?: number;
    note: string;
  } | null;
  issuerMetrics: {
    revenueGrowthPct?: number;
    netMarginPct?: number;
    operatingMarginPct?: number;
    roePct?: number;
    freeCashFlow?: number;
  } | null;
  fundMetrics: {
    netAssets: number;
    totalAssets: number;
    totalLiabilities: number;
    reportedPositions?: number;
    classReturn3mPct?: number;
    fundReturn3mPct?: number;
  } | null;
  financialInputs: {
    revenue?: number;
    operatingIncome?: number;
    netIncome?: number;
    equity?: number;
    cashFromOperations?: number;
    capitalExpenditures?: number;
  } | null;
  sources: {
    listing: { name: string; source: string };
    prices: {
      source: string;
      provider: string;
      asOf: string;
      quoteKind?: string;
      chartFrom?: string;
      chartThrough?: string;
      limitedHistory?: boolean;
      awaitingLatestBar?: boolean;
      lastBarCloseSource?: string;
    };
    financials?: {
      source: string;
      filingUrl: string;
      asOf: string;
      filed: string;
      form: string;
      taxonomy: string;
      currency: string;
      issuerTickerCount: number;
      capexBasis?: string;
      companyFacts?: string;
    };
    fund?: {
      asOf: string;
      filingUrl: string;
      source: string;
      currency: string;
      form: string;
      scope: "trust" | "series";
      cik: number;
      seriesName?: string | null;
      seriesId?: string | null;
      classId?: string | null;
      filed: string;
    };
  };
  issues: { code: string; message: string; component?: string; filingUrl?: string }[];
}

const modeLabels = {
  full: "종합 분석",
  issuer: "발행사 분석",
  fund: "펀드 분석",
  market: "시장 분석",
  quote: "시세 조회",
};

function Metric({ label, value, percent = false }: { label: string; value?: number; percent?: boolean }) {
  if (value == null || !Number.isFinite(value)) return null;
  return (
    <div>
      <dt className="text-gray-400">{label}</dt>
      <dd className="font-mono font-semibold text-sm text-white break-words">
        {value.toLocaleString("en-US", { maximumFractionDigits: 2 })}{percent && "%"}
      </dd>
    </div>
  );
}

export default function AnalysisEvidence({ data }: { data: AnalysisEvidenceData }) {
  const { coverage, marketMetrics: market, issuerMetrics: ratios, financialInputs: inputs, issues } = data;
  const filing = data.sources.financials;
  const fund = data.fundMetrics;
  const report = data.sources.fund;
  const reasons = issues.filter(issue => issue.message !== coverage?.description || issue.filingUrl);
  return (
    <section lang="ko" className="bg-[#0e111a] border border-[#1e2335] rounded-lg p-4 text-xs leading-relaxed space-y-4">
      {coverage && (
        <div>
          <h2 className="font-semibold text-[#ff9900] text-sm">
            {coverage.securityLabel} · {modeLabels[coverage.mode]}
          </h2>
          <p className="mt-1 text-gray-300">{coverage.description}</p>
        </div>
      )}
      {market && (
        <div className="border-t border-[#22283a] pt-3">
          <h3 className="font-bold text-white">가격과 거래량</h3>
          <p className="text-gray-400">{market.from} ~ {market.through} · 일봉 {market.sessions}개</p>
          <dl className="grid grid-cols-2 gap-3 mt-3">
            <Metric label="기간 가격 수익률" value={market.priceReturnPct} percent />
            <Metric label="연환산 변동성" value={market.annualizedVolatilityPct} percent />
            <Metric label="최대 낙폭" value={market.maxDrawdownPct} percent />
            <Metric label="일평균 거래량" value={market.averageDailyVolume} />
          </dl>
          <p className="mt-2 text-gray-400">{market.note}</p>
        </div>
      )}
      {fund && report && (
        <div className="border-t border-[#22283a] pt-3">
          <div className="flex flex-wrap justify-between gap-1">
            <h3 className="font-bold text-white">펀드 자산 현황 · {report.currency}</h3>
            <a href={report.filingUrl} target="_blank" rel="noreferrer"
               className="inline-flex items-center gap-1 text-[#ff9900] hover:underline">
              SEC {report.form} 원문 <ExternalLink className="w-3 h-3" />
            </a>
          </div>
          {report.seriesName && <p>{report.seriesName}</p>}
          <p className="text-gray-400">기준일 {report.asOf} · 공시일 {report.filed}</p>
          <a href={report.source} target="_blank" rel="noreferrer" className="text-gray-400 hover:underline">
            {report.seriesId && report.classId ? `${report.seriesId} · ${report.classId}` : `CIK ${report.cik}`} · XML
          </a>
          <dl className="grid grid-cols-1 sm:grid-cols-2 gap-3 mt-3">
            <Metric label="순자산 총액" value={fund.netAssets} />
            <Metric label="총자산" value={fund.totalAssets} />
            <Metric label="총부채" value={fund.totalLiabilities} />
            <Metric label="공시 포지션 수" value={fund.reportedPositions} />
            {report.scope === "trust" ?
              <Metric label="신탁 3개월 누적 총수익률 (공시 기준일)" value={fund.fundReturn3mPct} percent /> :
              <Metric label="해당 클래스 3개월 누적 총수익률 (공시 기준일)" value={fund.classReturn3mPct} percent />}
          </dl>
          <p className="mt-2 text-gray-400">{report.scope === "trust" ?
            "자산과 부채는 신탁 전체 기준입니다." : "자산과 부채는 모든 클래스를 합산한 펀드 전체 기준입니다."}</p>
        </div>
      )}
      {filing?.currency && inputs && (
        <div className="border-t border-[#22283a] pt-3">
          <div className="flex flex-wrap justify-between gap-1">
            <h3 className="font-bold text-white">발행사 연간 실적 · {filing.currency}</h3>
            <a href={filing.filingUrl} target="_blank" rel="noreferrer"
               className="inline-flex items-center gap-1 text-[#ff9900] hover:underline">
              SEC {filing.form} 원문 <ExternalLink className="w-3 h-3" />
            </a>
          </div>
          <p className="text-gray-400">회계연도 말 {filing.asOf} · 공시일 {filing.filed}</p>
          <a href={filing.source} target="_blank" rel="noreferrer" className="text-gray-400 hover:underline">
            {filing.companyFacts ? "SEC XBRL" : "SEC Company Facts"} · {filing.taxonomy}
          </a>
          {filing.issuerTickerCount > 1 && <p className="text-gray-300">동일 발행사에 연결된 티커 {filing.issuerTickerCount}개</p>}
          <dl className="grid grid-cols-1 sm:grid-cols-2 gap-3 mt-3">
            <Metric label="매출액" value={inputs.revenue} />
            <Metric label="매출 증가율" value={ratios?.revenueGrowthPct} percent />
            <Metric label="영업이익" value={inputs.operatingIncome} />
            <Metric label="영업이익률" value={ratios?.operatingMarginPct} percent />
            <Metric label="순이익" value={inputs.netIncome} />
            <Metric label="순이익률" value={ratios?.netMarginPct} percent />
            <Metric label="자기자본" value={inputs.equity} />
            <Metric label="자기자본이익률" value={ratios?.roePct} percent />
            <Metric label="영업현금흐름" value={inputs.cashFromOperations} />
            <Metric label={filing.capexBasis === "productive_assets" ? "생산자산 취득액 (무형자산 포함 가능)" : "유형자산 취득액"}
                    value={inputs.capitalExpenditures} />
            <Metric label="잉여현금흐름" value={ratios?.freeCashFlow} />
          </dl>
        </div>
      )}
      {reasons.length > 0 && (
        <div className="border-t border-[#22283a] pt-3">
          <h3 className="font-semibold text-amber-300">투자 의견 보류 사유</h3>
          <ul className="mt-1 space-y-1 list-disc pl-4 text-gray-300">
            {reasons.map((issue, i) => (
              <li key={i}>
                {issue.component === "news" ? "뉴스 · " : issue.component === "financials" ? "재무 · " : issue.component === "fund" ? "펀드 · " : ""}
                {issue.message}
                {issue.filingUrl && (
                  <a href={issue.filingUrl} target="_blank" rel="noreferrer" className="ml-2 underline">공시 원문</a>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}
