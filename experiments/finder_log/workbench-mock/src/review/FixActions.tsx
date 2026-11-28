import { useEffect, useRef, useState, type FormEvent } from "react";
import { ArrowRight, Check, FilePenLine, GitCompareArrows, GitFork, LoaderCircle } from "lucide-react";
import {
  checks, draftFromFeedback, impactLabels, layerNames, ruleImpact, statusFor, targetLabels,
  type Answer, type FixBasis, type FixLayer, type RuleCheck, type RuleDraft, type Target,
} from "./model";

export function ImpactLabel({ layer }: {layer: FixLayer}) {
  return <span className={`impact-label layer-${layer}`}>{impactLabels[layer]}</span>;
}

type Impact = ReturnType<typeof ruleImpact>;

function proposalShape(draft: RuleDraft) {
  const target = draft.target === "all" ? "DerivedFinancialFact" : draft.target;
  const logic: Record<RuleCheck, string> = {
    citations: "sh:property [ sh:path ( fr:hasInput fr:reportedIn ) ; sh:equals fr:citesFiling ]",
    units: "sh:property [ sh:path ( fr:hasInput fr:unitAndScale ) ; sh:minCount 1 ; sh:maxCount 1 ] ;\n  sh:property [ sh:path fr:hasInput ; sh:node [ sh:property [ sh:path fr:unitAndScale ; sh:minCount 1 ; sh:maxCount 1 ] ] ]",
    period: "sh:property [ sh:path fr:hasInput ; sh:node [ sh:property [ sh:path fr:reportingDate ; sh:minCount 1 ] ] ]",
  };
  return `@prefix fr: <urn:filing-relay:review:> .
@prefix sh: <http://www.w3.org/ns/shacl#> .

fr:ProposedFinancialShape a sh:NodeShape ;
  sh:targetClass fr:${target} ;
  ${logic[draft.check]} .`;
}

const layers: FixLayer[] = ["answer", "data", "rule"];

export function FixActions({ answer, layer, setLayer, dataFixed, proposed, onAnswer, onData, onOverride, onProposal }: {
  answer: Answer; layer: FixLayer; setLayer: (layer: FixLayer) => void; dataFixed: boolean; proposed: boolean;
  onAnswer: (basis: FixBasis) => void; onData: () => void; onOverride: (reason: string) => void;
  onProposal: (draft: RuleDraft, impact: Impact) => void;
}) {
  const gap = statusFor(answer) === "gap";
  const [basis, setBasis] = useState<FixBasis>("current");
  const [dataPreview, setDataPreview] = useState(false);
  const [reason, setReason] = useState("");
  const [overriding, setOverriding] = useState(false);
  const [approvalReason, setApprovalReason] = useState("");
  const [draft, setDraft] = useState<RuleDraft>(() => draftFromFeedback("범위 검토 후 제안"));
  const [feedbackReady, setFeedbackReady] = useState(false);
  const [impact, setImpact] = useState<Impact | null>(null);
  const [checking, setChecking] = useState(false);
  const timeout = useRef<number | null>(null);
  const icons = {answer: FilePenLine, data: GitCompareArrows, rule: GitFork};

  useEffect(() => () => { if (timeout.current !== null) window.clearTimeout(timeout.current); }, []);

  function editProposal(next: RuleDraft) {
    if (timeout.current !== null) window.clearTimeout(timeout.current);
    timeout.current = null;
    setDraft(next);
    setImpact(null);
    setChecking(false);
  }

  function previewImpact() {
    setChecking(true);
    setImpact(null);
    timeout.current = window.setTimeout(() => {
      setImpact(ruleImpact(draft));
      setChecking(false);
      timeout.current = null;
    }, 650);
  }

  function submitFeedback(event: FormEvent) {
    event.preventDefault();
    if (!reason.trim()) return;
    editProposal(draftFromFeedback(reason.trim()));
    setFeedbackReady(true);
    setLayer("rule");
  }

  function submitOverride(event: FormEvent) {
    event.preventDefault();
    if (!approvalReason.trim()) return;
    onOverride(approvalReason.trim());
    setOverriding(false);
  }

  if (overriding) return <form className="fix-card" onSubmit={submitOverride}>
    <label className="form-field">위반을 알고도 승인하는 사유<textarea required maxLength={500} value={approvalReason}
      onChange={event => setApprovalReason(event.target.value)} rows={3} /></label>
    <div className="fix-footer"><ImpactLabel layer="answer" />
      <button type="button" className="action secondary" onClick={() => setOverriding(false)}>취소</button>
      <button type="submit" className="action repair-primary" disabled={!approvalReason.trim()}>사유를 남기고 승인</button>
    </div>
  </form>;

  if (gap && !feedbackReady) return <form className="fix-card gap-form" onSubmit={submitFeedback}>
    <label className="form-field">어떤 점이 틀렸나요?
      <textarea required rows={3} maxLength={500} value={reason} onChange={event => setReason(event.target.value)}
        placeholder="예: 계산에 사용한 이전 공시의 출처가 답변에 빠졌어요." />
    </label>
    <div className="fix-footer"><ImpactLabel layer="rule" />
      <button type="submit" className="action repair-primary" disabled={!reason.trim()}>규칙 초안 만들기 <ArrowRight size={14} /></button>
    </div>
  </form>;

  return <>
    <div className="fix-tabs" role="group" aria-label="수정 층위">
      {layers.map(id => {
        const Icon = icons[id];
        return <button type="button" key={id} aria-pressed={layer === id} onClick={() => setLayer(id)}>
          <strong><Icon size={14} />{layerNames[id]}</strong><ImpactLabel layer={id} />
        </button>;
      })}
    </div>
    {layer === "answer" && <div className="fix-card">
      {gap ? <p>출처에 관한 의견은 규칙 초안에서 편집할 수 있습니다.</p> : <>
        <fieldset className="basis-options">
          <legend>어떤 기준으로 답변을 정리할까요?</legend>
          {([["current", "FY2024 공시 기준으로 재계산"], ["reported", "FY2023 공시 기준 유지"], ["hold", "비교 보류"]] as const).map(([id, label]) =>
            <label key={id}><input type="radio" name="basis" value={id} checked={basis === id} onChange={() => setBasis(id)} />{label}</label>)}
        </fieldset>
        <div className="fix-footer"><ImpactLabel layer="answer" />
          <button type="button" className="action repair-primary" onClick={() => onAnswer(basis)}>
            {basis === "hold" ? "답변 보류" : "답변 고치기"} <ArrowRight size={14} /></button>
        </div>
        {answer.overrideReason ? <p className="override-reason"><Check size={14} />위반을 알고 승인 · {answer.overrideReason}</p>
          : <button type="button" className="text-button" onClick={() => setOverriding(true)}>위반을 알고도 승인 <ImpactLabel layer="answer" /></button>}
      </>}
    </div>}
    {layer === "data" && <div className="fix-card">
      {gap ? <p>지적된 정보는 답변의 인용 목록에 있습니다. 원문과 연결된 재고 데이터는 그대로 사용합니다.</p> :
        dataFixed ? <p><Check size={14} /> 기초 재고 연결에 원문 범위를 적용했습니다.</p> : <>
          <strong>FY2022 기초 재고의 보고 범위 명시</strong>
          <p>공시 숫자는 보존하고, 이후 답변에서 이 숫자를 사용할 수 있는 범위를 바로잡습니다.</p>
          {dataPreview && <div className="fix-diff" aria-label="변경 전후 비교">
            <p>유지되는 사실 · FY2022 기말 재고 2,665 USD million</p>
            <div><small>변경 전</small><span>FY2022 재고 → FY2024 비교 범위에서 사용 가능</span></div>
            <div><small>변경 후</small><span>FY2022 재고 → FY2023 공시 당시 범위에서 사용 가능</span></div>
            <p>근거 · FY2023 10-K의 재고 행</p>
          </div>}
          <div className="fix-footer"><ImpactLabel layer="data" />
            {dataPreview && <button type="button" className="action secondary" onClick={() => setDataPreview(false)}>미리보기 닫기</button>}
            <button type="button" className="action repair-primary" onClick={() => dataPreview ? onData() : setDataPreview(true)}>
              {dataPreview ? "변경 적용" : "변경 미리보기"} <ArrowRight size={14} /></button>
          </div>
        </>}
    </div>}
    {layer === "rule" && <div className="fix-card rule-form">
      <label className="form-field">업무 문장<textarea rows={3} maxLength={400} value={draft.sentence}
        onChange={event => editProposal({...draft, sentence: event.target.value})} /></label>
      <div className="draft-shape" aria-label="규칙 초안의 모양">
        <label className="form-field">적용할 개념<select aria-label="적용할 개념" value={draft.target}
          onChange={event => editProposal({...draft, target: event.target.value as Target})}>
          {(Object.keys(targetLabels) as Target[]).map(id => <option key={id} value={id}>{targetLabels[id]}</option>)}
        </select></label>
        <ArrowRight size={15} aria-hidden="true" />
        <label className="form-field">검사할 연결<select aria-label="검사할 연결" value={draft.check}
          onChange={event => {
            const check = event.target.value as RuleCheck;
            editProposal({...draft, check, sentence: checks[check].sentence});
          }}>
          {(Object.keys(checks) as RuleCheck[]).map(id => <option key={id} value={id}>{checks[id].label}</option>)}
        </select></label>
      </div>
      <p>{checks[draft.check].path}</p>
      <details className="tech"><summary>기술 상세</summary><pre>{proposalShape(draft)}</pre></details>
      {checking && <div className="impact-progress" role="status"><LoaderCircle size={16} /> 기존 데이터에 적용해 보는 중…</div>}
      {impact && <div className="impact-result" role="status">
        <strong>예시 {impact.total}개 중 새 위반 {impact.count}개</strong>
        <p>검사 대상 · {impact.concepts.map(id => targetLabels[id]).join(" · ") || "해당 없음"}</p>
        {impact.examples.length > 0 && <ul>{impact.examples.map(item => <li key={item.id}>{item.company} · {item.label}</li>)}</ul>}
      </div>}
      <div className="fix-footer"><ImpactLabel layer="rule" />
        {proposed ? <span className="proposal-saved"><Check size={14} />제안 기록됨</span> : impact
          ? <button type="button" className="action repair-primary" onClick={() => onProposal(draft, impact)}>온톨로지 담당자에게 제안</button>
          : <button type="button" className="action repair-primary" onClick={previewImpact} disabled={checking || !draft.sentence.trim()}>영향 미리보기</button>}
      </div>
    </div>}
  </>;
}
