import { useState } from "react";
import { ArrowDown, ArrowRight, ArrowUpRight, Check, ChevronDown, GitFork, TriangleAlert } from "lucide-react";
import { displayNumber } from "../data";
import { answerFixture, concepts, filingDirectory, reviewFacts, scopeNames, shapeFixtures, targetLabels, type Answer } from "./model";

type Fixture = (typeof shapeFixtures)[number];

export function FactChip({ id, selected, onClick, warn = false, inChat = false }: {
  id: string; selected?: boolean; onClick: () => void; warn?: boolean; inChat?: boolean;
}) {
  const fact = reviewFacts[id];
  const origin = fact.calculation || id === "draft" ? "계산" : fact.proof ? "원문" : "KG";
  return <button type="button" data-fact-id={inChat ? id : undefined} className={`review-fact ${warn ? "bad" : ""}`}
    aria-pressed={Boolean(selected)} title={`${fact.label} · ${fact.unit}`}
    aria-label={`${fact.label} ${displayNumber(fact.value)} ${fact.unit} · ${origin}`}
    onClick={onClick}><strong>{displayNumber(fact.value)}</strong><span>{origin}</span>{warn && <TriangleAlert size={12} />}</button>;
}

function Term({ name }: {name: keyof typeof concepts}) {
  const [open, setOpen] = useState(false);
  return <span className="review-term">
    <button type="button" aria-expanded={open} onClick={() => setOpen(!open)}>{name}</button>
    {open && <span className="term-popover" role="tooltip"><strong>{name}</strong>{concepts[name].definition}
      <small>예시 · {concepts[name].example}</small></span>}
  </span>;
}

export function ShapeCase({ value, factId, reveal, comparable = true }: {
  value: Fixture; factId: string | null; reveal?: (id: string) => void; comparable?: boolean;
}) {
  return <div className="shape-overlay">
    <div className="shape-expected"><GitFork size={15} /><strong>규칙이 요구하는 모양</strong>
      <span>계산값 <ArrowRight size={12} /> 여러 입력 <ArrowRight size={12} /> 같은 보고 범위</span></div>
    <div className="shape-head">
      <div className="shape-root"><strong>{value.label}</strong><span>계산된 재무값</span></div>
      <ArrowDown size={15} aria-hidden="true" />
      <span className="requested-scope">비교에 필요한 범위 · {scopeNames[value.requested]}</span>
    </div>
    <div className="shape-rows" aria-label="실제 입력에서 확인한 보고 범위">
      {value.inputs.map(input => {
        const wrong = input.scope !== value.requested;
        const fact = reviewFacts[input.fact];
        const document = filingDirectory[input.filing as keyof typeof filingDirectory];
        return <div key={input.fact} className={`shape-row ${wrong ? "wrong" : ""} ${input.fact === factId ? "selected" : ""}`}>
          <div><span>{fact.label}</span>{reveal
            ? <FactChip id={input.fact} warn={wrong} selected={factId === input.fact} onClick={() => reveal(input.fact)} />
            : <strong>{displayNumber(fact.value)}</strong>}</div>
          <ArrowRight size={14} className="shape-edge" aria-hidden="true" />
          <div className="shape-scope">{wrong ? <TriangleAlert size={14} /> : <Check size={14} />}
            <span>{scopeNames[input.scope]}<small>{document.label}{wrong ? " · 다른 범위" : ""}</small></span></div>
        </div>;
      })}
    </div>
    {comparable && <p className="shape-inherited"><strong>자동 적용</strong> · {targetLabels[value.concept]} → 계산된 재무값 → 같은 보고 범위</p>}
  </div>;
}

function Coverage() {
  const [example, setExample] = useState<string | null>(null);
  const cases = [
    shapeFixtures.find(item => item.id === "jci-current")!,
    shapeFixtures.find(item => item.id === "nike-margin")!,
    ...shapeFixtures.filter(item => !item.conforms),
  ];
  const chosen = cases.find(value => value.id === example);
  const companies = new Set(shapeFixtures.map(item => item.company)).size;
  const failures = shapeFixtures.filter(item => !item.conforms).length;
  return <details className="shape-coverage">
    <summary><div><strong>다른 기업·지표에서도 같은 규칙</strong><small>예시 기업 {companies}곳 · 계산값 {shapeFixtures.length}개 · 위반 {failures}개</small></div><ChevronDown size={15} /></summary>
    <div className="shape-examples">{cases.map(item =>
      <button type="button" key={item.id} aria-pressed={example === item.id} onClick={() => setExample(example === item.id ? null : item.id)}>
        <span className={item.conforms ? "good" : "bad"}>{item.conforms ? <Check size={12} /> : <TriangleAlert size={12} />}{item.conforms ? "같은 범위" : "범위 불일치"}</span>
        <strong>{item.company}</strong><small>{item.label}</small>
      </button>)}</div>
    {chosen && <ShapeCase value={chosen} factId={null} comparable />}
  </details>;
}

export function Why({ answer, factId, reveal }: {answer: Answer; factId: string | null; reveal: (id: string) => void}) {
  const value = answerFixture(answer, factId);
  const derived = answer.rows.find(row => row.factId === factId)?.factId ?? (factId ? undefined : answer.rows.find(row => row.factId)?.factId);
  const shownFact = factId && reviewFacts[factId];
  const opening = value?.inputs.find(input => input.scope !== value.requested);
  const evidence = shownFact && shownFact.proof ? shownFact : opening ? reviewFacts[opening.fact] :
    derived ? reviewFacts[derived] : value ? reviewFacts[value.inputs[0].fact] : null;
  const rows = evidence?.sources ?? [];
  const missing = rows.some(row => row.value === null);
  return <div className="review-why">
    {value && <>
      <p className="business-rule"><strong>회사 규칙</strong> <Term name="비교 재무값" />의 입력은 모두 질문과 같은 <Term name="보고 범위" />를 공유해야 합니다.</p>
      {!value.conforms
        ? <p>이 답변의 기초 재고는 FY2023 공시 당시 범위입니다. 나머지 비교 입력은 FY2024 공시 비교 범위입니다.</p>
        : <p>아래 계산에 사용하는 입력은 같은 보고 범위에 속합니다.</p>}
      <ShapeCase value={value} factId={factId} reveal={reveal} />
    </>}
    {derived && value && <div className="calculation-note">
      <strong>계산식</strong><p>매출원가 ÷ 기초·기말 평균 재고</p>
      {derived === "draft" ? <small>표시한 입력은 검토용 후보입니다. 기록된 7.78회의 계산은 재현되지 않았습니다.</small>
        : <small>{reviewFacts[derived].calculation}</small>}
    </div>}
    {rows.length > 0 && <div className="review-sources" id="review-evidence">
      <div className="evidence-title"><strong>{evidence?.label}</strong><span>{evidence?.unit === "회" ? "입력 · USD million" : evidence?.unit}</span></div>
      <div className="source-diff">
        {rows.map((row, index) => <div className={`source-row ${row === evidence?.proof ? "source-picked" : ""}`} key={`${row.url}-${row.row}-${row.date}-${index}`}>
          <span><strong>{row.filing}</strong><small>{row.date} · {row.row}</small></span>
          {row.value === null ? <span className="missing-value">비교표에 없음</span>
            : evidence?.proof === row ? <button className="text-button mono" onClick={() => reveal(evidence.id)}>{displayNumber(row.value)}</button>
            : <span className="source-value">{displayNumber(row.value)}</span>}
          <a href={row.url} target="_blank" rel="noreferrer">원문 <ArrowUpRight size={13} /></a>
        </div>)}
      </div>
      {missing && <p className="evidence-notice">FY2024 재무상태표의 비교 열은 FY2024와 FY2023입니다.</p>}
      {evidence?.proof && <small className="source-location">{evidence.proof.section}</small>}
    </div>}
    <div className="answer-citations">
      <strong>답변에 표시한 공시</strong>
      {answer.citations.length ? answer.citations.map(id => {
        const filing = filingDirectory[id as keyof typeof filingDirectory];
        return <a key={id} href={filing.url} target="_blank" rel="noreferrer">{filing.label}<ArrowUpRight size={12} /></a>;
      }) : <span>없음</span>}
    </div>
    {value && <Coverage />}
  </div>;
}
