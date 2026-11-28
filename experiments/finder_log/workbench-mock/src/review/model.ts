import { facts, sourceLinks, type Fact, type SourceRow } from "../data";
import shapeFixtureData from "./shape-fixtures.json";

export type Rating = "up" | "down" | null;
export type FixLayer = "answer" | "data" | "rule";
export type CaseId = "jci" | "nike" | "nike-feedback" | "jci-feedback";
export type StatusKey = "pass" | "warn" | "gap" | "fail";
export type FixBasis = "current" | "reported" | "hold";
export type Concept = "InventoryTurnover" | "GrossMargin";
export type RuleCheck = "citations" | "units" | "period";
export type Target = "all" | Concept;

export const baseRule = "비교 재무값의 입력은 모두 질문과 같은 보고 범위를 공유해야 합니다.";
export const shapeVersion = "scope/1.0";
export const scopeNames: Record<string, string> = {
  "jci-reported": "FY2023 공시 당시 범위",
  "jci-comparative": "FY2024 공시 비교 범위",
  "nike-consolidated": "NIKE 연결 범위",
};
export const concepts = {
  "비교 재무값": {definition: "둘 이상의 공시 수치를 산술식으로 연결해 비교에 쓰는 값입니다.",
    example: "매출원가를 기초·기말 평균 재고로 나눈 재고회전율"},
  "보고 범위": {definition: "집계에 포함하는 기업·사업·부문의 경계입니다. 공시가 달라도 동일한 범위일 수 있습니다.",
    example: "계속사업을 대상으로 한 FY2024 비교 범위"},
};

type ShapeInput = { fact: string; scope: string; filing: string; unit: string; period: string };
type ShapeFixture = {
  id: string; company: string; concept: Concept; label: string; requested: string;
  inputs: ShapeInput[]; citations: string[]; conforms: boolean;
};
export const shapeFixtures = shapeFixtureData as ShapeFixture[];
export const fixture = Object.fromEntries(shapeFixtures.map(item => [item.id, item])) as Record<string, ShapeFixture>;

const proofOf = (id: string) => facts[id].proof!;
function fromRow(id: string, label: string, row: SourceRow, concept = label): Fact {
  if (row.value === null) throw new Error("A source value is required");
  return {id, label, concept, value: row.value, unit: "USD million", proof: row, sources: [row],
    status: "verified", agentPath: [], violationIds: []};
}
const extraFacts = {
  jciComparativeCost23: fromRow("jciComparativeCost23", "FY2023 매출원가", facts.cost23.sources[1], "매출원가"),
  nikeCost23: fromRow("nikeCost23", "FY2023 매출원가", facts.nikeTurns23.sources[0], "매출원가"),
  nikeCost24: fromRow("nikeCost24", "FY2024 매출원가", facts.nikeTurns24.sources[0], "매출원가"),
  nikeClose24: fromRow("nikeClose24", "FY2024 기말 재고", facts.nikeTurns24.sources[2], "기말 재고"),
  nikeSales24: fromRow("nikeSales24", "FY2024 매출", {...facts.nikeTurns24.sources[0], value: 51362, row: "Revenues"}, "매출"),
  jciSales23: fromRow("jciSales23", "FY2023 당시 범위 매출", {...proofOf("cost23"), value: 26793, row: "Net sales"}, "매출"),
};
export const reviewFacts: Record<string, Fact> = {...facts, ...extraFacts};

export type Answer = {
  id: string; title: string; summary: string;
  rows: { label: string; factId?: string; note?: string }[];
  fixtures: string[]; rating: Rating; validation: "pass" | "violation";
  citations: string[]; mockFeedback?: boolean; overrideReason?: string;
};

export const statuses: Record<StatusKey, string> = {
  pass: "검증 완료", warn: "규칙 위반이 있습니다", gap: "규칙으로는 문제를 찾지 못했습니다", fail: "규칙 위반을 확인했습니다",
};

export function statusFor(answer: Answer): StatusKey {
  if (answer.validation === "pass") return answer.rating === "down" ? "gap" : "pass";
  return answer.rating === "down" ? "fail" : "warn";
}

export const demoCases: Record<CaseId, {title: string; subtitle: string; question: string; kind: "jci" | "nike"; rating: Rating}> = {
  jci: {title: "Johnson Controls", subtitle: "보고 범위 충돌", kind: "jci", rating: null,
    question: "JCI FY2023·FY2024 재고회전율을 같은 공시 범위로 비교해 주세요."},
  nike: {title: "NIKE", subtitle: "같은 범위에서 비교", kind: "nike", rating: null,
    question: "NIKE FY2023·FY2024 재고회전율과 근거 공시를 알려 주세요."},
  "jci-feedback": {title: "Johnson Controls", subtitle: "위반을 사용자도 확인", kind: "jci", rating: "down",
    question: "Johnson Controls의 두 해 재고회전율을 같은 연결 기준으로 비교해 주세요."},
  "nike-feedback": {title: "NIKE", subtitle: "숫자는 맞지만 출처 누락", kind: "nike", rating: "down",
    question: "NIKE 회전율을 비교하고, 계산에 사용한 모든 공시를 함께 인용해 주세요."},
};

function newAnswer(caseId: CaseId, title: string, summary: string, rows: Answer["rows"],
                   fixtures: string[], rating: Rating, citations: string[], suffix = "initial"): Answer {
  return {id: `${caseId}-${suffix}`, title, summary, rows, fixtures, rating, citations,
    validation: fixtures.some(id => !fixture[id].conforms) ? "violation" : "pass"};
}

export function initialAnswer(caseId: CaseId, dataFixed = false): Answer {
  const sample = demoCases[caseId];
  if (sample.kind === "jci") {
    if (dataFixed) return fixAnswer(caseId, "current", "initial");
    return newAnswer(caseId, "모델 초안 · FinDER 기록", "모델이 FY2023 재고회전율을 먼저 답했습니다.",
      [{label: "FY2023 재고회전율", factId: "draft"}], ["jci-mixed"], sample.rating, ["jci23", "jci24"]);
  }
  return {
    ...newAnswer(caseId, caseId === "nike" ? "근거를 확인한 답변" : "출처 일부를 빠뜨린 답변 · 예시",
      "같은 연결 범위에서 계산한 결과, FY2024의 재고회전율이 높아졌습니다.",
      [{label: "FY2023 재고회전율", factId: "nikeTurns23"}, {label: "FY2024 재고회전율", factId: "nikeTurns24"}],
      ["nike-linked", "nike-current"], sample.rating, caseId === "nike" ? ["nike23", "nike24"] : ["nike24"]),
    mockFeedback: caseId === "nike-feedback",
  };
}

export function fixAnswer(caseId: CaseId, basis: FixBasis, suffix: string): Answer {
  if (basis === "reported") return newAnswer(caseId, "정정된 답변", "FY2023 당시 공시 기준으로 계산했습니다. 같은 범위의 FY2024 비교는 보류했습니다.",
    [{label: "FY2023 당시 공시 기준", factId: "result23"}, {label: "FY2024", note: "비교 보류"}],
    ["jci-as-reported"], null, ["jci23"], suffix);
  if (basis === "hold") return newAnswer(caseId, "보류 기록", "이 답변에서 두 해의 비교를 보류했습니다.",
    [], [], null, [], suffix);
  return newAnswer(caseId, "정정된 답변", "FY2024 비교 범위로 다시 계산했습니다.",
    [{label: "FY2023", note: "같은 범위의 기초 재고 없음 · 보류"}, {label: "FY2024 재고회전율", factId: "result24"}],
    ["jci-current"], null, ["jci24"], suffix);
}

export function answerFixture(answer: Answer, factId: string | null) {
  const ids = answer.fixtures;
  if (factId === "nikeTurns24") return fixture["nike-current"];
  if (factId === "nikeTurns23") return fixture["nike-linked"];
  return ids.map(id => fixture[id]).find(item => item.inputs.some(input => input.fact === factId)) ??
    (ids.length ? fixture[ids[0]] : null);
}

export const filingDirectory = {
  jci23: {label: "FY2023 10-K", url: sourceLinks.sec23},
  jci24: {label: "FY2024 10-K", url: sourceLinks.sec24},
  nike23: {label: "FY2023 10-K", url: facts.nikeOpening.proof!.url},
  nike24: {label: "FY2024 10-K", url: facts.nikeClosing23.proof!.url},
};

export const impactLabels: Record<FixLayer, string> = {answer: "이 대화만", data: "이후 모든 답변", rule: "조직 전체"};
export const layerNames: Record<FixLayer, string> = {answer: "답변", data: "데이터", rule: "규칙"};
export const checks: Record<RuleCheck, {label: string; sentence: string; path: string}> = {
  citations: {label: "사용한 공시와 인용 목록 일치", sentence: "답변의 인용 목록은 계산에 사용한 모든 공시의 목록과 일치해야 합니다.",
    path: "입력의 공시 → 답변의 인용 목록과 일치"},
  units: {label: "모든 입력의 단위와 스케일 일치", sentence: "계산 재무값에 사용하는 입력은 같은 단위와 스케일이어야 합니다.",
    path: "입력의 단위·스케일 → 한 종류"},
  period: {label: "모든 입력의 보고 기준일 표시", sentence: "계산에 사용하는 모든 입력의 보고 기준일이 있어야 합니다.",
    path: "입력의 보고 기준일 → 값 있음"},
};

export const targetLabels: Record<Target, string> = {all: "계산된 재무값", InventoryTurnover: "재고회전율", GrossMargin: "매출총이익률"};
export type RuleDraft = {check: RuleCheck; target: Target; sentence: string; reason: string};
export function draftFromFeedback(reason: string): RuleDraft {
  const check = /단위|스케일|통화/.test(reason) ? "units" : /기준일|기간|결산일/.test(reason) ? "period" : "citations";
  return {check, target: "all", sentence: checks[check].sentence, reason};
}

function violates(item: ShapeFixture, check: RuleCheck) {
  if (check === "citations") {
    const used = new Set(item.inputs.map(input => input.filing));
    return used.size !== new Set(item.citations).size || item.citations.some(filing => !used.has(filing));
  }
  if (check === "units") return new Set(item.inputs.map(input => input.unit)).size !== 1;
  return item.inputs.some(input => !input.period);
}

export function ruleImpact(draft: RuleDraft) {
  const population = shapeFixtures.filter(item => draft.target === "all" || item.concept === draft.target);
  const examples = population.filter(item => item.conforms && violates(item, draft.check));
  return {count: examples.length, examples: examples.slice(0, 3), total: population.length,
    concepts: [...new Set(population.map(item => item.concept))]};
}

export type Entry = {kind: "answer"; answer: Answer} | {kind: "note"; id: string; text: string};
export type Event = {id: string; caseId: CaseId; label: string; type: "rating" | "answer" | "data" | "proposal" | "override"; reason?: string};
export type Proposal = {id: string; answerId: string; draft: RuleDraft; impact: ReturnType<typeof ruleImpact>};
export type Session = {threads: Partial<Record<CaseId, Entry[]>>; dataFixed: boolean; events: Event[]; proposals: Proposal[]};

export function loadSession(): Session {
  try {
    const saved = sessionStorage.getItem("filing-relay-review-v1");
    if (saved) return JSON.parse(saved) as Session;
  } catch {
    // Keep the review usable when storage is unavailable.
  }
  return {threads: {}, dataFixed: false, events: [], proposals: []};
}
