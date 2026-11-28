import { lazy, Suspense, useState, type ReactNode } from "react";
import { CheckCircle2, CircleHelp, CircleX, PanelRightClose, TriangleAlert, X } from "lucide-react";
import { CopyValue } from "../CopyValue";
import { financialRelease, routingPolicy, runId } from "../data";
import shape from "./comparable-fact.ttl?raw";
import { answerFixture, shapeVersion, statusFor, statuses, type Answer, type StatusKey } from "./model";
import { Why } from "./ShapeEvidence";

const statusIcons = {pass: CheckCircle2, warn: TriangleAlert, gap: CircleHelp, fail: CircleX};
export function AnswerStatus({ status, compact = false }: {status: StatusKey; compact?: boolean}) {
  const Icon = statusIcons[status];
  return <span className={`answer-status status-${status} ${compact ? "compact" : ""}`}>
    <Icon size={compact ? 15 : 19} aria-hidden="true" /><strong>{statuses[status]}</strong>
  </span>;
}

function ReviewSection({ number, title, id, children }: {
  number: number; title: string; id?: string; children: ReactNode;
}) {
  return <section className="review-panel-section" id={id}>
    <h3><span>{number}</span>{title}</h3>{children}
  </section>;
}

const ReviewAgentGraph = lazy(() => import("./ReviewAgentGraph"));

function AgentPath({ answer }: {answer: Answer}) {
  const [open, setOpen] = useState(false);
  const violation = answer.validation === "violation";
  return <details className="review-supplement" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary><span><strong>에이전트 경로</strong><small>{violation
      ? "Financials → Assembler에서 서로 다른 보고 범위의 후보가 만났습니다."
      : "원문 확인 → 계산 → 답변 검증"}</small></span></summary>
    {open && <Suspense fallback={<p className="supplement-note">경로를 여는 중…</p>}>
      <ReviewAgentGraph violation={violation} />
    </Suspense>}
    <p className="supplement-note">검토 흐름을 설명하는 설계 경로</p>
  </details>;
}

function Technical({ answer, factId }: {answer: Answer; factId: string | null}) {
  const current = answerFixture(answer, factId);
  return <details className="review-supplement">
    <summary><strong>기술 상세</strong></summary>
    <div className="technical-metadata">
      <dl>
        <div><dt>Shape</dt><dd><code>fr:ComparableFactShape</code></dd></div>
        <div><dt>Constraint</dt><dd><code>sh:MaxCountConstraintComponent</code><br /><code>sh:EqualsConstraintComponent</code></dd></div>
        <div><dt>Focus node</dt><dd><code>{current ? `urn:filing-relay:review:answer/${current.id}` : "—"}</code></dd></div>
        <div><dt>Path</dt><dd><code>(fr:hasInput fr:reportingScope)</code></dd></div>
        <div><dt>검증 버전</dt><dd><code>{shapeVersion}</code></dd></div>
      </dl>
      <strong>Shape 원문 (Turtle)</strong><pre>{shape}</pre>
    </div>
  </details>;
}

export function ReviewPanel({ answer, factId, reveal, clear, close, repair }: {
  answer?: Answer; factId: string | null; reveal: (id: string) => void; clear: () => void; close?: () => void; repair?: ReactNode;
}) {
  const status = answer && statusFor(answer);
  return <>
    <header className="inspector-header review-panel-heading">
      <div><h2 id="review-panel-title">근거와 수정</h2><p>{answer?.title ?? "재무 답변 검토"}</p></div>
      {answer && <button type="button" className="icon-button" aria-label="답변 선택 해제" title="답변 선택 해제" onClick={clear}><X size={16} /></button>}
      {close && <button type="button" className="icon-button" aria-label="검토 패널 닫기" title="검토 패널 닫기" onClick={close}><PanelRightClose size={17} /></button>}
    </header>
    <div className="inspector-scroll review-panel-scroll">
      {answer && status ? <>
        <ReviewSection number={1} title="틀렸나?" id="review-answer-state">
          <AnswerStatus status={status} />
          {answer.overrideReason && <p className="approved-note">사유를 남겨 승인함 · {answer.overrideReason}</p>}
          {status === "gap" && <p className="approved-note">사용자가 지적한 내용을 새 검토 기준으로 제안할 수 있습니다.</p>}
        </ReviewSection>
        <ReviewSection number={2} title="왜?" id="review-why">
          <Why key={answer.id} answer={answer} factId={factId} reveal={reveal} />
        </ReviewSection>
        {status !== "pass" && <ReviewSection number={3} title="어디를 고칠까?" id="review-fix">{repair}</ReviewSection>}
        <AgentPath answer={answer} />
        <Technical answer={answer} factId={factId} />
        <details className="review-supplement">
          <summary><strong>실행 정보</strong></summary>
          <div className="review-run-meta">
            <CopyValue title="Run ID" value={answer.id === "jci-initial" ? runId : `mock-${answer.id}`} />
            <CopyValue title="온톨로지 버전" value={financialRelease} />
            <CopyValue title="규칙 버전" value={shapeVersion} />
            <CopyValue title="Routing policy" value={routingPolicy} />
          </div>
        </details>
      </> : <div className="review-empty">답변을 선택하면 검증 결과가 여기에 표시됩니다.</div>}
    </div>
  </>;
}
