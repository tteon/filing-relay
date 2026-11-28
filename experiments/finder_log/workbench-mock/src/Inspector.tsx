import type { ReactNode } from "react";
import {
  ArrowLeft, ArrowRight, ArrowUpRight, ChevronDown, FileSearch, GitFork, LockKeyhole,
  PanelRightClose, ShieldCheck, Terminal, TriangleAlert, X,
} from "lucide-react";
import { CopyValue } from "./CopyValue";
import { BehaviorGraph, ReplayBehavior } from "./BehaviorGraph";
import {
  displayNumber, financialRelease, routingPolicy, runId, scenarios, scopeViolation,
  type DecisionId, type Fact, type ScenarioId,
} from "./data";
import { getFact, isStudy, selectedArm, studyCases, type ReplayConfig } from "./replay";
import { ReplayFactEvidence } from "./ReplayPanel";

export type SectionName = "validation" | "evidence" | "behavior" | "execution";
export type OpenSections = Record<SectionName, boolean>;
export const defaultSections: OpenSections = { validation: true, evidence: true, behavior: false, execution: false };

function Section({ name, title, icon, hint, open, toggle, children }: {
  name: SectionName; title: string; icon: ReactNode; hint?: string; open: boolean;
  toggle: (name: SectionName) => void; children: ReactNode;
}) {
  return <section className={`inspect-section ${open ? "is-open" : ""}`} data-section={name}>
    <h3>
      <button type="button" className="section-toggle" aria-expanded={open} aria-controls={`inspect-${name}`} onClick={() => toggle(name)}>
        <span className="section-icon">{icon}</span>
        <span className="section-title">{title}{!open && hint && <small>{hint}</small>}</span>
        <ChevronDown size={16} className="section-chevron" />
      </button>
    </h3>
    <div id={`inspect-${name}`} className="section-content" hidden={!open}>
      {open && children}
    </div>
  </section>;
}

function Validation({ scenario, selected, reveal, replay }: {
  scenario: ScenarioId; selected?: Fact; reveal: (id: string) => void; replay: ReplayConfig;
}) {
  if (scenario === "policy") return <div className="empty-check">
    <ShieldCheck size={18} />
    <div><strong>사건 범위 검사 통과</strong><p>이 사실의 전달 여부는 통신 정책에서 판정합니다.</p></div>
  </div>;
  const violation = scopeViolation;
  if (selected?.replay && !selected.violationIds.length) {
    return <div className={selected.replay.score ? "empty-check" : "finding-main"}>
      {selected.replay.score && <ShieldCheck size={18} />}
      <div><strong>{selected.reason}</strong><p>SEC 재계산 값과 필수 인용으로 기록을 대조했습니다.</p></div>
    </div>;
  }
  if (scenario === "nike" || replay.evidence === "provided") {
    const comparison = replay.evidence === "prior_filing";
    return <div className="empty-check">
      <ShieldCheck size={18} />
      <div><strong>{comparison ? "두 공시의 FY2023 연결 재고가 일치합니다." : "제공 지문에 FY2022 기말 재고가 없습니다."}</strong>
        <p>{comparison ? "이전 공시의 기초 재고를 같은 연결 범위에서 사용할 수 있습니다." : "FY2023 계산에는 기초 재고 카드가 하나 더 필요합니다."}</p></div>
    </div>;
  }
  if (selected && !selected.violationIds.includes("scope")) {
    return <div className="empty-check">
      <ShieldCheck size={18} />
      <div><strong>선택한 사실과 연결된 위반이 없습니다.</strong>
        <p>{selected.label}{selected.proof ? ` · ${selected.proof.scope}` : ""}</p></div>
    </div>;
  }
  const focus = selected?.id ?? "opening";
  const receipt = {
    conforms: false, focusNode: violation.focusNode, resultPath: violation.path,
    sourceConstraintComponent: violation.component, fromScope: violation.fromScope, toScope: violation.toScope,
  };
  return <div className="finding">
    <div className="finding-main">
      <button className="finding-title" type="button" onClick={() => reveal(focus)}>
        <TriangleAlert size={16} /><span>{violation.summary}</span>
      </button>
      <p>{violation.explanation}</p>
      <div className="scope-pair"><span>{violation.fromScope}</span><ArrowRight size={13} />
        <span>{violation.toScope}</span><span className="tag danger">위반</span></div>
    </div>
    <details className="tech">
      <summary>기술 상세</summary>
      <dl className="technical-fields">
        <div><dt>제약 구성 요소</dt><dd><code>{violation.component}</code></dd></div>
        <div><dt>검증 대상</dt><dd><button className="text-button mono" onClick={() => reveal("opening")}>{violation.focusNode}</button></dd></div>
        <div><dt>경로</dt><dd><code>{violation.path}</code></dd></div>
      </dl>
      <h4>재현용 Shape (Turtle)</h4><pre>{violation.shapeTtl}</pre>
      <h4>검증 영수증 · 목업</h4><pre>{JSON.stringify(receipt, null, 2)}</pre>
    </details>
  </div>;
}

function Evidence({ fact, selected, reveal }: { fact: Fact; selected: boolean; reveal: (id: string) => void }) {
  const isDraft = fact.id === "draft";
  const synthetic = !fact.replay && fact.sources.length === 0;
  const missing = fact.sources.some(row => row.value === null);
  const context = fact.status === "violation" ? "결합 보류" : fact.status === "verified" ? "확인한 사실" : "후보 사실";
  const excerpt = fact.proof;
  return <>
    <div className="evidence-title">
      <strong>{isDraft ? "FY2022 기초 재고의 공시 비교" : fact.label}</strong>
      <span>{isDraft ? "USD million" : fact.unit}</span>
    </div>
    {fact.sources.length > 0 ? <div className="source-diff">
      {fact.sources.map((row, i) => <div key={`${row.filing}-${row.section}-${row.date}-${i}`} className={`source-row ${row === excerpt ? "source-picked" : ""}`}>
        <span><strong>{row.filing}</strong>{fact.calculation && <small>{row.date} · {row.row}</small>}</span>
        <span className={row.value === null ? "missing-value" : "source-value"}>{row.value === null ? "비교표에 없음" : displayNumber(row.value)}</span>
        <a href={row.url} target="_blank" rel="noreferrer" aria-label={`${row.filing} 원문 열기`}>원문 <ArrowUpRight size={13} /></a>
      </div>)}
    </div> : null}
    {missing && <p className="evidence-notice">FY2024 재무상태표의 비교 열은 FY2024와 FY2023입니다.</p>}
    {fact.calculation && <p className="evidence-notice">원문 수치로 계산 · <code>{fact.calculation}</code></p>}
    <div className="kg-path" aria-label="지식그래프 근거 연결">
      <span className="kg-concept">{fact.concept}</span>
      <span className="kg-edge" aria-label="INSTANCE_OF"><ArrowLeft size={11} aria-hidden="true" /><code>INSTANCE_OF</code></span>
      <button className={`kg-fact ${fact.status} ${selected ? "kg-selected" : ""}`} title={fact.reason}
        onClick={() => reveal(fact.id)}>{context}</button>
      <span className="kg-edge"><code>{fact.calculation ? "DERIVED_FROM" : isDraft || (fact.replay && !fact.replay.score) ? "REVIEWED_WITH" : "EVIDENCED_BY"}</code><ArrowRight size={11} aria-hidden="true" /></span>
      <span className="kg-source">{isDraft || (fact.replay && !fact.replay.score) ? "검토 근거" : fact.calculation ? "피연산자" : synthetic ? "합성 발췌" : "원문"}</span>
    </div>
    {excerpt && <div className="excerpt">
      <strong>{excerpt.section}</strong>
      <span>{excerpt.date} · {excerpt.row} · <b>{displayNumber(fact.value)}</b> {fact.unit}</span>
    </div>}
    {synthetic && <div className="excerpt"><strong>합성 발췌 · Note 9 Contingencies</strong>
      <span>복구 소송과 관련해 {displayNumber(fact.value)}백만 달러를 충당금으로 기록했습니다.</span></div>}
    <details className="tech">
      <summary>사실 필드와 출처 ID</summary>
      <pre>{JSON.stringify({
        kgNodeId: `urn:filing-relay:workbench:fact/${fact.id}`, label: fact.label,
        value: fact.value, unit: fact.unit, status: fact.status, violationIds: fact.violationIds,
        sources: fact.sources.map(row => ({ filing: row.filing, asOf: row.date, value: row.value, scope: row.scope, sourceId: row.url })),
      }, null, 2)}</pre>
    </details>
  </>;
}

export function Inspector({ scenario, decision, selectedFactId, openSections, toggle, reveal, clear, close, replay }: {
  scenario: ScenarioId; decision: DecisionId | null; selectedFactId: string | null; openSections: OpenSections;
  toggle: (name: SectionName) => void; reveal: (id: string) => void; clear: () => void; close?: () => void;
  replay: ReplayConfig;
}) {
  const selected = selectedFactId ? getFact(selectedFactId) : undefined;
  const defaultId = scenario === "scope" && replay.evidence === "provided" ? "newBalance" : scenarios[scenario].defaultFactId;
  const current = selected ?? getFact(defaultId);
  const issue = scenario === "scope" ? "기초 재고의 보고 범위 불일치" :
    scenario === "nike" ? "평균 재고와 매출원가를 연결하는 역할 배정" : "Risk → Financials 전달 시도 차단";
  return <>
    <header className="inspector-header">
      <div><h2 id="inspector-title">검증 인스펙터</h2>
        <p>{selected ? selected.label : "판정과 원문 근거를 함께 확인합니다."}</p>
      </div>
      {selected && <button type="button" className="icon-button clear-selection" aria-label="사실 선택 해제" onClick={clear}><X size={16} /></button>}
      {close && <button type="button" className="icon-button" aria-label="인스펙터 닫기" onClick={close}><PanelRightClose size={18} /></button>}
    </header>
    <div className="inspector-scroll" data-clear-background>
      <Section name="validation" title="검증 결과" icon={<ShieldCheck size={17} />} open={openSections.validation} toggle={toggle}>
        <Validation scenario={scenario} selected={selected} reveal={reveal} replay={replay} />
      </Section>
      <Section name="evidence" title="공시 근거" icon={<FileSearch size={17} />} open={openSections.evidence} toggle={toggle}>
        {isStudy(scenario) && current.replay && <ReplayFactEvidence scenario={scenario} fact={current} />}
        <Evidence fact={current} selected={Boolean(selected)} reveal={reveal} />
      </Section>
      <Section name="behavior" title="에이전트 행동" icon={<GitFork size={17} />} hint={issue} open={openSections.behavior} toggle={toggle}>
        {isStudy(scenario)
          ? <ReplayBehavior key={`${scenario}-${selectedArm(replay)}-${replay.evidence}-${selectedFactId}`}
            scenario={scenario} config={replay} fact={selected} reveal={reveal} />
          : <BehaviorGraph scenario={scenario} decision={decision} selected={selected} reveal={reveal} />}
      </Section>
      <Section name="execution" title="실행 정보" icon={<Terminal size={17} />} open={openSections.execution} toggle={toggle}>
        {isStudy(scenario) ? <>
          <CopyValue title="FinDER 문항 ID" value={studyCases[scenario].id} />
          <CopyValue title="평가 조건" value={`${replay.evidence} · ${selectedArm(replay)}`} />
          {scenario === "scope" && <details className="tech"><summary>연결된 검토 목업 식별자</summary>
            <CopyValue title="Run ID" value={runId} /><CopyValue title="Financial release" value={financialRelease} />
            <CopyValue title="Routing policy" value={routingPolicy} />
          </details>}
        </> : <>
          <CopyValue title="Run ID" value="mock-policy-route" />
          <CopyValue title="Routing policy" value={routingPolicy} />
          <div className="mock-note"><LockKeyhole size={13} /> 목업에 표시하는 실행 식별자</div>
        </>}
      </Section>
    </div>
  </>;
}
