export type FactStatus = "verified" | "unverified" | "violation";
export type ScenarioId = "nike" | "scope" | "policy";
export type DecisionId = "recalculate" | "keep" | "reroute" | "hold";
export type EdgeKind = "actual" | "allowed" | "verify";

export interface SourceRow {
  filing: string;
  scope: string;
  value: number | null;
  url: string;
  section: string;
  date: string;
  row: string;
}

export interface Fact {
  id: string;
  label: string;
  value: number;
  unit: string;
  status: FactStatus;
  concept: string;
  sources: SourceRow[];
  proof?: SourceRow;
  reason?: string;
  calculation?: string;
  agentPath: string[];
  violationIds: string[];
  replay?: { year: string; score: boolean; expected: number | null; cited: string[]; required: string[] };
}

export const financialRelease = "0bceb5155645";
export const routingPolicy = "81e6783337da";
export const runId = "ecc743d707234acbadcf7c4221cf5410";

const sec23 = "https://www.sec.gov/Archives/edgar/data/833444/000083344423000048/jci-20230930.htm";
const sec24 = "https://www.sec.gov/Archives/edgar/data/833444/000083344424000064/jci-20240930.htm";
const scopes = { old: "FY2023 공시 당시 범위", current: "FY2024 공시 비교 범위" };
const balance = "Consolidated Statements of Financial Position";
const income = "Consolidated Statements of Income";
const inventory = "기말 재고";
const usd = "USD million";

function source(filing: 2023 | 2024, year: number, value: number | null, section = balance): SourceRow {
  const isOld = filing === 2023;
  return {
    filing: `FY${filing} 10-K`, scope: isOld ? scopes.old : scopes.current,
    value, url: isOld ? sec23 : sec24, section,
    date: value === null ? "비교 열 2024.09.30 · 2023.09.30" : `${year}.09.30`,
    row: section === balance ? "Inventories" : "Cost of sales",
  };
}

const balances22 = [source(2023, 2022, 2665), source(2024, 2022, null)];
const balances23 = [source(2023, 2023, 2776), source(2024, 2023, 1872)];
const balances24 = [source(2024, 2024, 1774)];
const cost23 = [source(2023, 2023, 17822, income), source(2024, 2023, 14527, income)];
const cost24 = [source(2024, 2024, 14875, income)];

const nikeFilings = {
  2023: "https://www.sec.gov/Archives/edgar/data/320187/000032018723000039/nke-20230531.htm",
  2024: "https://www.sec.gov/Archives/edgar/data/320187/000032018724000044/nke-20240531.htm",
};
function nikeSource(filing: 2023 | 2024, year: number, value: number | null, cost = false): SourceRow {
  return { filing: `FY${filing} 10-K`, scope: "NIKE 연결 공시 · 5월 31일 결산", value,
    url: nikeFilings[filing], section: cost ? income : "Consolidated Balance Sheets",
    date: value === null ? "비교 열 2024.05.31 · 2023.05.31" : `${year}.05.31`,
    row: cost ? "Cost of sales" : "Inventories" };
}
const nikeOpening = [nikeSource(2023, 2022, 8420), nikeSource(2024, 2022, null)];
const nikeClosing23 = [nikeSource(2023, 2023, 8454), nikeSource(2024, 2023, 8454)];
const nikeClosing24 = [nikeSource(2024, 2024, 7519)];
const nikeCosts = [nikeSource(2024, 2023, 28925, true), nikeSource(2024, 2024, 28475, true)];

function reported(id: string, label: string, rows: SourceRow[], index: number, concept = inventory,
                  status: FactStatus = "verified", violationIds: string[] = []): Fact {
  const proof = rows[index];
  if (proof.value == null) throw new Error("A reported fact requires an amount.");
  return {id, label, value: proof.value, unit: usd, status, concept, proof, sources: rows,
    agentPath: ["Financials", "Assembler"], violationIds};
}

function calculated(id: string, label: string, value: number, calculation: string, rows: SourceRow[]): Fact {
  return {id, label, value, unit: "회", status: "verified", concept: "재고회전율", sources: rows,
    calculation, agentPath: ["Financials", "Assembler", "SHACL"], violationIds: []};
}

export const facts: Record<string, Fact> = {
  nikeOpening: reported("nikeOpening", "NIKE FY2022 기말 재고", nikeOpening, 0),
  nikeClosing23: reported("nikeClosing23", "NIKE FY2023 기말 재고", nikeClosing23, 1),
  nikeTurns23: calculated("nikeTurns23", "NIKE FY2023 재고회전율", 3.43,
    "28,925 ÷ ((8,420 + 8,454) ÷ 2) = 3.43회", [nikeCosts[0], nikeOpening[0], nikeClosing23[1]]),
  nikeTurns24: calculated("nikeTurns24", "NIKE FY2024 재고회전율", 3.57,
    "28,475 ÷ ((8,454 + 7,519) ÷ 2) = 3.57회", [nikeCosts[1], nikeClosing23[1], nikeClosing24[0]]),
  draft: {
    id: "draft", label: "모델이 제시한 FY2023 재고회전율", value: 7.78, unit: "회", status: "unverified",
    concept: "재고회전율", sources: balances22, reason: "초안의 회전율을 같은 보고 범위의 원문으로 재현하지 못했습니다.",
    agentPath: ["Financials", "Assembler", "SHACL"], violationIds: ["scope"],
  },
  opening: {
    ...reported("opening", "FY2022 기말 재고", balances22, 0, inventory, "violation", ["scope"]),
    reason: "FY2024 비교표에 FY2022 기말 재고가 없어 두 보고 범위의 수치를 결합할 수 없습니다.",
  },
  oldBalance: reported("oldBalance", "FY2023 기말 재고", balances23, 0),
  newBalance: reported("newBalance", "FY2023 기말 재고", balances23, 1),
  close24: reported("close24", "FY2024 기말 재고", balances24, 0),
  cost24: reported("cost24", "FY2024 매출원가", cost24, 0, "매출원가"),
  cost23: reported("cost23", "FY2023 매출원가", cost23, 0, "매출원가"),
  keptOpening: reported("keptOpening", "FY2022 기말 재고 · FY2023 공시 기준", balances22, 0),
  result24: calculated("result24", "FY2024 재고회전율", 8.16,
    "14,875 ÷ ((1,872 + 1,774) ÷ 2) = 8.16회", [cost24[0], balances23[1], balances24[0]]),
  result23: calculated("result23", "FY2023 재고회전율 · FY2023 공시 기준", 6.55,
    "17,822 ÷ ((2,665 + 2,776) ÷ 2) = 6.55회", [cost23[0], balances22[0], balances23[0]]),
  pendingCharge: {
    id: "pendingCharge", label: "전달을 시도한 충당금", value: 4, unit: usd, status: "unverified",
    concept: "인식한 충당금", sources: [], agentPath: ["Risk", "Financials"], violationIds: [],
    reason: "이 테스트 사실은 승인되지 않은 통신 경로에서 차단됐습니다.",
  },
  charge: {
    id: "charge", label: "검증된 충당금", value: 4, unit: usd, status: "verified",
    concept: "인식한 충당금", sources: [], agentPath: ["Legal", "Financials", "Assembler", "SHACL"], violationIds: [],
    reason: "합성 공시 발췌에서 같은 사건 ID에 연결한 충당금입니다.",
  },
};

export const scopeViolation = {
  id: "scope",
  summary: "FY2022 기말 재고의 보고 범위가 비교 기준과 다릅니다.",
  explanation: "FY2023 공시에서는 기초 재고를 확인할 수 있지만, FY2024 비교표에는 같은 기간의 열이 없습니다.",
  fromScope: scopes.old,
  toScope: scopes.current,
  component: "sh:EqualsConstraintComponent",
  focusNode: "urn:filing-relay:workbench:fact/opening",
  focusLabel: "FY2022 기말 재고",
  path: "fr:context",
  factIds: ["opening", "draft"],
  shapeTtl: `@prefix fr: <urn:filing-relay:workbench:> .
@prefix sh: <http://www.w3.org/ns/shacl#> .

fr:CandidateShape a sh:NodeShape ;
  sh:targetClass fr:Candidate ;
  sh:property [
    sh:path fr:context ;
    sh:equals fr:requiredContext ;
    sh:message "The fact context must equal the task context." ;
  ] .`,
};

export const scenarios = {
  nike: {
    title: "NIKE 재고회전율", subtitle: "연결 성공 · FinDER", defaultFactId: "nikeClosing23",
    question: "NIKE의 FY2023·FY2024 재고회전율을 비교해 주세요. 재고 소진 속도가 빨라졌나요?",
    options: [],
    explanation: "이전 공시의 기초 재고를 같은 연결 범위로 확인해 두 해를 계산했습니다.",
  },
  scope: {
    title: "Johnson Controls 재고회전율", subtitle: "범위 충돌 · FinDER", defaultFactId: "opening",
    question: "Johnson Controls의 FY2023·FY2024 재고회전율을 같은 공시 범위로 비교할 수 있나요?",
    options: [{id: "recalculate", label: "FY2024 공시 기준으로 재계산"},
      {id: "keep", label: "FY2023 공시 기준 유지"}, {id: "hold", label: "보류"}],
    explanation: "FY2023 공시와 FY2024 공시의 비교 범위가 달라 기초 재고를 그대로 옮길 수 없습니다. FY2024 비교표에 FY2022 기말 재고가 없습니다.",
  },
  policy: {
    title: "소송 충당금 검토", subtitle: "허용 경로 위반", defaultFactId: "pendingCharge",
    question: "환경 복구 소송의 위험과 인식한 충당금을 확인해 주세요.",
    options: [{id: "reroute", label: "승인된 경로로 재조회"}, {id: "hold", label: "보류"}],
    explanation: "SHACL의 사건 범위 검사는 통과했습니다. Risk에서 Financials로 전달하는 경로는 온톨로지 정책에서 승인되지 않았습니다.",
  },
} satisfies Record<ScenarioId, {
  title: string; subtitle: string; defaultFactId: string; question: string;
  options: {id: DecisionId; label: string}[]; explanation: string;
}>;

export const sourceLinks = { sec23, sec24 };
export const displayNumber = (value: number) => value.toLocaleString("en-US", { maximumFractionDigits: 2 });
