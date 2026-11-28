import archive from "./replay-receipts.json";
import { displayNumber, facts, type Fact, type ScenarioId } from "./data";

export type StudyId = "nike" | "scope";
export type Pattern = "single" | "star" | "routed";
export type Tools = "plain" | "scope" | "calculator";
export type EvidenceMode = "provided" | "prior_filing";
export type Arm = "single_cot" | "fixed_star" | "routed" | "routed_validated" | "routed_calculator";
export type Year = "2023" | "2024";

export interface ReplayConfig { pattern: Pattern; tools: Tools; evidence: EvidenceMode }
interface Criterion {
  expected: string | null;
  observed: { turns: number | null; refs: string[] } | null;
  required_sources: string[];
  score: boolean;
}
interface Receipt {
  id: string; arm: Arm; calls: number; replayable: boolean; strict: boolean; mode: EvidenceMode;
  criteria: Record<Year, Criterion>; scope_rejected: string[];
}
export const years: Year[] = ["2023", "2024"];
const receipts: Record<string, Receipt> = archive.cases as Record<string, Receipt>;

export const studyCases = {
  nike: { id: "33dfb7a3", income: "5658", inventory: "5666", start: "nikeOpening", overlap: "nikeClosing23",
    expectedFacts: { "2023": "nikeTurns23", "2024": "nikeTurns24" } },
  scope: { id: "d9c259ef", income: "4060", inventory: "4068", start: "opening", overlap: "oldBalance",
    expectedFacts: { "2023": null, "2024": "result24" } },
} as const;

export function isStudy(scenario: ScenarioId): scenario is StudyId {
  return scenario === "nike" || scenario === "scope";
}

export function initialReplay(scenario: ScenarioId): ReplayConfig {
  return { pattern: "routed", evidence: "prior_filing", tools: scenario === "nike" ? "calculator" : "plain" };
}

export const patternNames: Record<Pattern, string> = { single: "단일 CoT", star: "고정 스타", routed: "Relate 작업 라우팅" };
export const toolNames: Record<Tools, string> = { plain: "기본", scope: "범위 검증", calculator: "범위 검증 + Decimal" };
export const patternRationale: Record<Pattern, string> = {
  single: "근거가 적을 때의 기준선입니다. 한 에이전트가 공시 카드 전체를 읽고 두 해를 계산합니다. 역할 간 전달이 없습니다.",
  star: "매출원가와 재고를 두 역할에 맡깁니다. 두 역할 모두 같은 카드 묶음을 받고, 검토 메모는 병합기에 모입니다.",
  routed: "회전율은 손익계산서의 매출원가와 재무상태표의 평균 재고를 결합해야 합니다. 담당별로 필요한 카드를 보내고, 병합기가 사용 가능한 카드와 두 역할의 메모를 받습니다.",
};
export const toolRationale: Record<Tools, string> = {
  plain: "모델이 평균 재고와 회전율을 계산합니다.",
  scope: "Relate가 질문과 발행사·보고 범위가 맞는 카드만 남깁니다. 산술은 모델이 수행합니다.",
  calculator: "Relate로 범위를 확인한 뒤 Decimal 도구가 회전율과 피연산자 ID를 계산합니다. 입력이 부족하면 해당 연도는 보류합니다.",
};

export function selectedArm(config: ReplayConfig): Arm {
  if (config.pattern === "single") return "single_cot";
  if (config.pattern === "star") return "fixed_star";
  return {plain: "routed", scope: "routed_validated", calculator: "routed_calculator"}[config.tools] as Arm;
}

export function lookupReceipt(scenario: StudyId, config: ReplayConfig) {
  return receipts[`${studyCases[scenario].id}--${config.evidence}--${selectedArm(config)}`];
}

export function requestedCards(scenario: StudyId, config: ReplayConfig) {
  const {income, inventory} = studyCases[scenario];
  const hasPrior = config.evidence === "prior_filing";
  const filtered = hasPrior && scenario === "scope" && config.pattern === "routed" && config.tools !== "plain";
  return {
    all: hasPrior ? [income, inventory, "original-fy2022"] : [income, inventory],
    visible: hasPrior && !filtered ? [income, inventory, "original-fy2022"] : [income, inventory],
    costs: [income], inventories: hasPrior && !filtered ? [inventory, "original-fy2022"] : [inventory],
    filtered,
  };
}

export function observedLabel(result: Criterion) {
  if (!result.observed) return "응답 없음";
  return result.observed.turns === null ? "보류" : `${displayNumber(result.observed.turns)}회`;
}

export function outputIssue(result: Criterion) {
  if (result.score) return result.expected === null ? "올바른 보류" : "수치·인용 일치";
  if (!result.observed) return "응답 없음";
  if (result.expected === null) return "같은 범위의 기초 재고 부족";
  if (result.observed.turns === null) return "계산 가능한 연도를 보류";
  const correctNumber = Math.abs(Number(result.expected) - result.observed.turns) <= 0.005;
  return correctNumber ? "필수 인용 누락 또는 불일치" : "원문 재계산 값과 다름";
}

export function observedFactId(receipt: Receipt, year: Year) {
  return `replay-${receipt.id}-${receipt.mode}-${receipt.arm}-${year}`;
}

const replayFacts = new Map<string, Fact>();
for (const receipt of Object.values(receipts)) {
  const scenario = receipt.id === studyCases.nike.id ? "nike" : "scope";
  const spec = studyCases[scenario];
  for (const year of years) {
    const criterion = receipt.criteria[year];
    const amount = criterion.observed?.turns;
    if (amount == null) continue;
    const id = observedFactId(receipt, year);
    const expectedKey = spec.expectedFacts[year];
    const base = expectedKey ? facts[expectedKey] : null;
    const cited = criterion.observed?.refs ?? [];
    const scopeConflict = scenario === "scope" && year === "2023" && cited.includes("original-fy2022");
    replayFacts.set(id, {
      id, label: `기록된 FY${year} 재고회전율`, value: amount, unit: "회", concept: "재고회전율",
      status: criterion.score ? "verified" : scopeConflict ? "violation" : "unverified",
      sources: criterion.score ? base?.sources ?? [] : [],
      calculation: criterion.score ? base?.calculation : undefined,
      reason: outputIssue(criterion), violationIds: scopeConflict ? ["scope"] : [],
      agentPath: [], replay: {year, score: criterion.score, expected: criterion.expected === null ? null : Number(criterion.expected),
        cited, required: criterion.required_sources},
    });
  }
}

export function getFact(id: string): Fact {
  return replayFacts.get(id) ?? facts[id];
}

export function replayFileSource(scenario: StudyId, id: string) {
  const info = studyCases[scenario];
  const basis = facts[info.overlap];
  if (id === "original-fy2022") return facts[info.start].proof;
  if (id === info.inventory) return basis.sources.find(row => row.filing === "FY2024 10-K");
  if (id === info.income) return facts[info.expectedFacts["2024"]].sources[0];
  return undefined;
}
