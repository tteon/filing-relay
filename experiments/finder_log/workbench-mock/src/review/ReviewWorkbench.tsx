import { useEffect, useRef, useState, type CSSProperties, type FormEvent } from "react";
import {
  ArrowRight, ArrowUp, Check, ChevronRight, FileText, GitFork, PanelLeftClose, PanelLeftOpen,
  PanelRightOpen, RotateCcw, ThumbsDown, ThumbsUp, X,
} from "lucide-react";
import { FixActions } from "./FixActions";
import { AnswerStatus, ReviewPanel } from "./ReviewPanel";
import { FactChip } from "./ShapeEvidence";
import {
  answerFixture, demoCases, fixAnswer, initialAnswer, loadSession, ruleImpact, statusFor, targetLabels,
  type Answer, type CaseId, type Entry, type Event, type FixBasis, type FixLayer, type Rating, type RuleDraft, type Session,
} from "./model";
import "./review.css";

type View = "review" | "audit" | "rules";
type Undo = { previous: Session; caseId: CaseId; message: string | null; label: string };
const tabs: {id: View; label: string}[] = [{id: "review", label: "검토"}, {id: "audit", label: "감사 리포트"}, {id: "rules", label: "규칙 변경"}];

function AnswerCard({ answer, selected, factId, select, inspect, rate }: {
  answer: Answer; selected: boolean; factId: string | null; select: () => void;
  inspect: (id: string) => void; rate: (rating: Rating) => void;
}) {
  const inputSet = new Map<string, boolean>();
  answer.fixtures.forEach((_, index) => {
    const factId = answer.rows.filter(row => row.factId)[index]?.factId ?? null;
    const value = answerFixture(answer, factId);
    value?.inputs.forEach(input => inputSet.set(input.fact, input.scope !== value.requested));
  });
  return <article className={`review-answer ${selected ? "chosen" : ""}`} data-answer-id={answer.id}>
    <header><strong>{answer.title}</strong><AnswerStatus status={statusFor(answer)} compact /></header>
    <p>{answer.summary}</p>
    <ul className="answer-figures">
      {answer.rows.map(row => <li key={row.label}><span>{row.label}</span>{row.factId
        ? <FactChip id={row.factId} selected={selected && factId === row.factId} inChat onClick={() => inspect(row.factId!)}
          warn={row.factId === "draft"} /> : <strong>{row.note}</strong>}</li>)}
    </ul>
    {inputSet.size > 0 && <details className="chat-inputs">
      <summary>{answer.validation === "violation" ? "검토한 입력값" : "계산에 사용한 입력값"}</summary>
      <div>{[...inputSet].map(([id, wrong]) =>
        <FactChip key={id} id={id} warn={wrong} selected={selected && factId === id} inChat onClick={() => inspect(id)} />)}</div>
    </details>}
    <footer>
      <button type="button" className="text-button" onClick={select}>이 답변 검토 <ArrowRight size={14} /></button>
      <div className="rating-buttons" aria-label="답변 평가">
        <button type="button" className="icon-button" aria-label="답변에 좋아요" title="답변에 좋아요" aria-pressed={answer.rating === "up"}
          onClick={() => rate(answer.rating === "up" ? null : "up")}><ThumbsUp size={15} /></button>
        <button type="button" className="icon-button" aria-label="답변에 문제 있음" title="답변에 문제 있음" aria-pressed={answer.rating === "down"}
          onClick={() => rate(answer.rating === "down" ? null : "down")}><ThumbsDown size={15} /></button>
      </div>
    </footer>
  </article>;
}

function HistoryView({ view, session, onOpen }: {view: "audit" | "rules"; session: Session; onOpen: (id: CaseId) => void}) {
  const saved = Object.values(session.threads).flatMap(entries => entries ?? []);
  const answers = saved.filter((entry): entry is Extract<Entry, {kind: "answer"}> => entry.kind === "answer");
  const byStatus = answers.map(entry => statusFor(entry.answer));
  if (view === "rules") return <section className="history-content">
    <h2>규칙 제안</h2><p>워크벤치에서 제출한 초안과 예시 데이터에 대한 영향입니다.</p>
    {session.proposals.length ? session.proposals.map(proposal => <article className="history-card" key={proposal.id}>
      <strong>{proposal.draft.sentence}</strong>
      <p>{targetLabels[proposal.draft.target]} · 예시 {proposal.impact.total}개 중 새 위반 {proposal.impact.count}개</p>
      <p>제안 근거 · {proposal.draft.reason}</p>
      <span className="impact-label layer-rule">조직 전체 · 검토 대기</span>
    </article>) : <p className="history-empty">제안한 규칙이 여기에 표시됩니다.</p>}
  </section>;
  return <section className="history-content">
    <h2>이 브라우저의 검토 기록</h2><p>답변별 결과와 사용자 결정이 함께 남습니다.</p>
    <div className="audit-counts">
      <div><strong>{byStatus.filter(value => value === "pass").length}</strong>검증 완료</div>
      <div><strong>{byStatus.filter(value => value === "warn" || value === "fail").length}</strong>규칙에서 발견</div>
      <div><strong>{byStatus.filter(value => value === "gap").length}</strong>사용자가 발견</div>
    </div>
    {session.events.length ? <ol className="history-events">{[...session.events].reverse().map(event => <li key={event.id}>
      <button type="button" className="text-button" onClick={() => onOpen(event.caseId)}>{demoCases[event.caseId].title} <ChevronRight size={14} /></button>
      <strong>{event.label}</strong>{event.reason && <p>{event.reason}</p>}
    </li>)}</ol> : <p className="history-empty">평가, 수정, 승인 또는 규칙 제안을 하면 기록이 쌓입니다.</p>}
  </section>;
}

export function ReviewWorkbench() {
  const [session, setSession] = useState(loadSession);
  const [caseId, setCaseId] = useState<CaseId>("jci");
  const [selectedMessageId, setSelectedMessageId] = useState<string | null>(() => {
    const first = (loadSession().threads.jci ?? []).find((entry): entry is Extract<Entry, {kind: "answer"}> => entry.kind === "answer");
    return first?.answer.id ?? "jci-initial";
  });
  const [selectedFactId, setSelectedFactId] = useState<string | null>(null);
  const [activeFixLayer, setActiveFixLayer] = useState<FixLayer>("answer");
  const [view, setView] = useState<View>("review");
  const [typed, setTyped] = useState("");
  const [customQuestion, setCustomQuestion] = useState("");
  const [inputNote, setInputNote] = useState("");
  const [undo, setUndo] = useState<Undo | null>(null);
  const [wide, setWide] = useState(() => matchMedia("(min-width: 1200px)").matches);
  const [collapsed, setCollapsed] = useState(() => matchMedia("(max-width: 850px)").matches);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [chatShare, setChatShare] = useState(58);
  const split = useRef<HTMLDivElement>(null);
  const drawer = useRef<HTMLDialogElement>(null);
  const showPanelButton = useRef<HTMLButtonElement>(null);
  const thread = useRef<HTMLDivElement>(null);
  const jump = useRef<{message: string; fact: string} | null>(null);

  const sample = demoCases[caseId];
  const entries: Entry[] = session.threads[caseId] ?? [{kind: "answer", answer: initialAnswer(caseId, session.dataFixed)}];
  const selected = entries.find((entry): entry is Extract<Entry, {kind: "answer"}> =>
    entry.kind === "answer" && entry.answer.id === selectedMessageId)?.answer;

  function clear() {
    setSelectedMessageId(null);
    setSelectedFactId(null);
  }

  useEffect(() => {
    const media = matchMedia("(min-width: 1200px)");
    const changed = () => { setWide(media.matches); if (media.matches) setDrawerOpen(false); };
    media.addEventListener("change", changed);
    const escape = (event: KeyboardEvent) => { if (event.key === "Escape" && !drawer.current?.open) clear(); };
    window.addEventListener("keydown", escape);
    return () => {
      media.removeEventListener("change", changed);
      window.removeEventListener("keydown", escape);
    };
  }, []);

  useEffect(() => {
    try { sessionStorage.setItem("filing-relay-review-v1", JSON.stringify(session)); }
    catch { /* The current review continues without browser storage. */ }
  }, [session]);

  useEffect(() => {
    if (!undo) return;
    const timer = window.setTimeout(() => setUndo(null), 5000);
    return () => window.clearTimeout(timer);
  }, [undo]);

  useEffect(() => {
    if (drawer.current && drawerOpen && !drawer.current.open) drawer.current.showModal();
    if (drawer.current && !drawerOpen && drawer.current.open) drawer.current.close();
    const target = jump.current;
    if (!target || (!wide && drawerOpen)) return;
    jump.current = null;
    const chip = thread.current?.querySelector<HTMLButtonElement>(`[data-answer-id="${target.message}"] [data-fact-id="${target.fact}"]`);
    if (!chip) return;
    const hidden = chip.closest("details");
    if (hidden) hidden.open = true;
    chip.focus({preventScroll: true});
    chip.scrollIntoView({block: "nearest", behavior: "smooth"});
  }, [drawerOpen, selectedFactId, wide]);

  function goToBlock(id: string) {
    requestAnimationFrame(() => requestAnimationFrame(() =>
      document.getElementById(id)?.scrollIntoView({block: "start", behavior: "smooth"})));
  }

  function openAnswer(answer: Answer, fact: string | null = null, jumpToRepair = false) {
    setSelectedMessageId(answer.id);
    setSelectedFactId(fact);
    if (selectedMessageId !== answer.id) setActiveFixLayer(statusFor(answer) === "gap" ? "rule" : "answer");
    if (!wide) setDrawerOpen(true);
    if (fact) goToBlock("review-evidence");
    else if (jumpToRepair && statusFor(answer) === "gap") goToBlock("review-fix");
    else goToBlock("review-answer-state");
  }

  function reveal(id: string) {
    if (!selected) return;
    jump.current = {message: selected.id, fact: id};
    setSelectedFactId(id);
    if (!wide) setDrawerOpen(false);
    if (wide && selectedFactId === id) {
      const chip = thread.current?.querySelector<HTMLButtonElement>(`[data-answer-id="${selected.id}"] [data-fact-id="${id}"]`);
      const hidden = chip?.closest("details");
      if (hidden) hidden.open = true;
      chip?.focus();
      jump.current = null;
    }
  }

  function closeDrawer() {
    setDrawerOpen(false);
    requestAnimationFrame(() => showPanelButton.current?.focus());
  }

  function goToCase(next: CaseId) {
    const from = session.threads[next]?.filter((entry): entry is Extract<Entry, {kind: "answer"}> => entry.kind === "answer").at(-1)?.answer;
    const answer = from ?? initialAnswer(next, session.dataFixed);
    setCaseId(next);
    setView("review");
    setCustomQuestion("");
    setInputNote("");
    setSelectedMessageId(answer.validation === "violation" || answer.rating === "down" ? answer.id : null);
    setSelectedFactId(null);
    setActiveFixLayer(statusFor(answer) === "gap" ? "rule" : "answer");
    setDrawerOpen(false);
    if (innerWidth < 640) setCollapsed(true);
    requestAnimationFrame(() => { if (thread.current) thread.current.scrollTop = 0; });
  }

  function commit(nextEntries: Entry[], type: Event["type"], label: string, {
    reason, dataFixed = session.dataFixed, proposals = session.proposals,
  }: {reason?: string; dataFixed?: boolean; proposals?: Session["proposals"]} = {}) {
    const id = crypto.randomUUID();
    setUndo({previous: session, caseId, message: selectedMessageId, label: type === "proposal" ? "제안 취소" : "되돌리기"});
    setSession({...session, threads: {...session.threads, [caseId]: nextEntries}, dataFixed, proposals,
      events: [...session.events, {id, caseId, label, type, reason}]});
  }

  function rate(answer: Answer, rating: Rating) {
    const revised = {...answer, rating};
    commit(entries.map(entry => entry.kind === "answer" && entry.answer.id === answer.id ? {kind: "answer", answer: revised} : entry),
      "rating", rating === null ? "답변 평가 해제" : rating === "up" ? "답변이 유용함" : "답변에 문제가 있음");
    setActiveFixLayer(statusFor(revised) === "gap" ? "rule" : "answer");
    openAnswer(revised, null, true);
  }

  function addRepair(basis: FixBasis, data = false) {
    const label = data ? "원문 기준으로 재고의 사용 범위를 정정했습니다."
      : basis === "current" ? "FY2024 공시 기준으로 재계산했습니다."
      : basis === "reported" ? "FY2023 공시 당시 범위를 유지했습니다." : "비교를 보류했습니다.";
    const id = crypto.randomUUID();
    const next: Entry[] = [...entries, {kind: "note", id, text: label}];
    if (basis !== "hold") {
      const answer = fixAnswer(caseId, basis, id);
      next.push({kind: "answer", answer});
      openAnswer(answer);
    }
    commit(next, data ? "data" : "answer", label, {dataFixed: data || session.dataFixed});
    requestAnimationFrame(() => { if (thread.current) thread.current.scrollTop = thread.current.scrollHeight; });
  }

  function override(reason: string) {
    if (!selected) return;
    const revised = entries.map(entry => entry.kind === "answer" && entry.answer.id === selected.id
      ? {...entry, answer: {...entry.answer, overrideReason: reason}} : entry);
    commit([...revised, {kind: "note", id: crypto.randomUUID(), text: `위반을 알고 승인했습니다. 사유 · ${reason}`}],
      "override", "사유를 기록한 위반 승인", {reason});
  }

  function propose(draft: RuleDraft, impact: ReturnType<typeof ruleImpact>) {
    if (!selected) return;
    const proposal = {id: crypto.randomUUID(), answerId: selected.id, draft, impact};
    commit([...entries, {kind: "note", id: proposal.id, text: "담당자 검토용 규칙 제안을 남겼습니다."}],
      "proposal", draft.sentence, {reason: draft.reason, proposals: [...session.proposals, proposal]});
  }

  function undoLatest() {
    if (!undo) return;
    setSession(undo.previous);
    setCaseId(undo.caseId);
    setSelectedMessageId(undo.message);
    setSelectedFactId(null);
    setUndo(null);
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    const text = typed.trim();
    if (!text) return;
    if (!/재고\s*회전율|inventory turnover/i.test(text) ||
      [...text.matchAll(/\bFY(20\d{2})/gi)].some(match => !["2023", "2024"].includes(match[1]))) {
      setInputNote("목업은 NIKE와 Johnson Controls의 FY2023·FY2024 재고회전율 질문을 지원합니다.");
      return;
    }
    const next = /(nike|나이키)/i.test(text) ? "nike" : /(johnson|\bjci\b|존슨)/i.test(text) ? "jci" : sample.kind;
    goToCase(next);
    const answer = initialAnswer(next, session.dataFixed);
    setSession({...session, threads: {...session.threads, [next]: [{kind: "answer", answer}]}});
    setSelectedMessageId(answer.validation === "violation" ? answer.id : null);
    setCustomQuestion(text);
    setTyped("");
    setUndo(null);
  }

  const panel = {
    answer: selected, factId: selectedFactId, reveal, clear,
    repair: selected && <FixActions key={selected.id} answer={selected} layer={activeFixLayer} setLayer={setActiveFixLayer}
      dataFixed={session.dataFixed} proposed={session.proposals.some(proposal => proposal.answerId === selected.id)}
      onAnswer={basis => addRepair(basis)} onData={() => addRepair("current", true)} onOverride={override} onProposal={propose} />,
  };
  const toast = undo && <div className="review-toast" role="status"><Check size={16} /><span>검토 기록을 저장했습니다.</span>
    <button type="button" onClick={undoLatest}>{undo.label}</button>
    <button type="button" aria-label="알림 닫기" onClick={() => setUndo(null)}><X size={15} /></button>
  </div>;

  return <div className={`app-shell ontology-workbench ${collapsed ? "nav-collapsed" : ""}`}>
    <aside className="sidebar" aria-label="검토 사례">
      <div className="brand-row"><span className="brand-mark" aria-hidden="true"><GitFork size={22} /></span>
        <div className="brand-text"><b>Filing Relay</b><span>검증 워크벤치</span></div>
        <button className="nav-toggle" type="button" aria-label={collapsed ? "사이드바 펼치기" : "사이드바 접기"} onClick={() => setCollapsed(!collapsed)}>
          {collapsed ? <PanelLeftOpen size={18} /> : <PanelLeftClose size={18} />}</button>
      </div>
      <div className="scenario-list"><h2>검토 사례</h2>
        {(Object.keys(demoCases) as CaseId[]).map(id => <button key={id} type="button" className="scenario"
          aria-label={`${demoCases[id].title} · ${demoCases[id].subtitle}`} title={demoCases[id].subtitle}
          aria-pressed={caseId === id && view === "review"} onClick={() => goToCase(id)}>
          <FileText size={16} /><span><strong>{demoCases[id].title}</strong><small>{demoCases[id].subtitle}</small></span><ChevronRight size={14} />
        </button>)}
      </div>
      <a className="restart replay-link" href="?view=patterns" title="FinDER 패턴 비교" aria-label="FinDER 패턴 비교">
        <GitFork size={15} /><span>FinDER 패턴 비교</span></a>
      <a className="restart replay-link" href="?view=replay" title="공시 결합 재생" aria-label="공시 결합 재생">
        <FileText size={15} /><span>공시 결합 재생</span></a>
      <button type="button" className="restart review-reset" title="예시 답변 다시 보기" aria-label="예시 답변 다시 보기" onClick={() => {
        const answer = initialAnswer(caseId, session.dataFixed);
        setSession({...session, threads: {...session.threads, [caseId]: [{kind: "answer", answer}]}});
        setSelectedMessageId(answer.id);
        setSelectedFactId(null);
        setActiveFixLayer(statusFor(answer) === "gap" ? "rule" : "answer");
        setView("review");
        setUndo(null);
      }}><RotateCcw size={15} /><span>예시 답변 다시 보기</span></button>
      <div className="sidebar-footer"><span className="mock-dot" /><span>목업 · 로컬 검토</span></div>
    </aside>

    <div className={`work-area ${view !== "review" ? "view-wide" : ""}`} ref={split} style={{"--chat-share": `${chatShare}%`} as CSSProperties}>
      <main className="chat" aria-label="재무 답변과 검토 채팅">
        <header className="chat-header review-chat-header">
          <nav aria-label="워크벤치 보기" className="review-nav">{tabs.map(tab => <button key={tab.id} type="button"
            aria-current={view === tab.id ? "page" : undefined} onClick={() => { setView(tab.id); setDrawerOpen(false); }}>{tab.label}</button>)}</nav>
          <div className="chat-title"><h1>{view === "review" ? `${sample.title} 재고회전율` : tabs.find(tab => tab.id === view)?.label}</h1>
            {view === "review" && !wide && <button ref={showPanelButton} type="button" className="open-inspector"
              onClick={() => setDrawerOpen(true)}><PanelRightOpen size={16} /> 검토 보기</button>}
          </div>
        </header>
        {view === "review" ? <>
          <div className="transcript" ref={thread}>
            <div className="thread review-thread">
              <div className="review-question"><strong>사용자</strong><p>{customQuestion || sample.question}</p></div>
              {entries.map(entry => entry.kind === "note" ? <div className="review-system" key={entry.id}><Check size={16} />{entry.text}</div>
                : <AnswerCard key={entry.answer.id} answer={entry.answer} selected={selectedMessageId === entry.answer.id} factId={selectedFactId}
                  select={() => openAnswer(entry.answer)} inspect={id => openAnswer(entry.answer, id)} rate={value => rate(entry.answer, value)} />)}
            </div>
          </div>
          <footer className="composer-area review-compose">
            <form className="composer" onSubmit={submit}>
              <label className="sr-only" htmlFor="review-input">재무 질문 입력</label>
              <textarea id="review-input" rows={1} maxLength={400} value={typed} placeholder="NIKE 또는 Johnson Controls의 재고회전율을 물어보세요…"
                onChange={event => {setTyped(event.target.value); setInputNote("");}}
                onKeyDown={event => { if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
                  event.preventDefault(); event.currentTarget.form?.requestSubmit();
                }}} />
              <button type="submit" className="send" aria-label="질문 보내기" disabled={!typed.trim()}><ArrowUp size={17} /></button>
            </form>
            {inputNote && <p className="input-note" role="status">{inputNote}</p>}
          </footer>
        </> : <HistoryView view={view} session={session} onOpen={goToCase} />}
      </main>

      {view === "review" && wide && <>
        <div className="splitter" role="separator" aria-orientation="vertical" aria-label="채팅과 검토 패널 너비 조절"
          aria-valuemin={55} aria-valuemax={68} aria-valuenow={Math.round(chatShare)} tabIndex={0}
          onPointerDown={event => event.currentTarget.setPointerCapture(event.pointerId)}
          onPointerMove={event => {
            if (!event.currentTarget.hasPointerCapture(event.pointerId) || !split.current) return;
            const rect = split.current.getBoundingClientRect();
            setChatShare(Math.min(68, Math.max(55, (event.clientX - rect.left) / rect.width * 100)));
          }}
          onKeyDown={event => {
            const width = {ArrowLeft: chatShare - 2, ArrowRight: chatShare + 2, Home: 55, End: 68}[event.key];
            if (width !== undefined) {event.preventDefault(); setChatShare(Math.min(68, Math.max(55, width)));}
          }} />
        <aside className="inspector" aria-labelledby="review-panel-title"><ReviewPanel {...panel} /></aside>
      </>}
    </div>
    {!wide && view === "review" && <dialog ref={drawer} className="inspector inspector-drawer" aria-labelledby="review-panel-title"
      onCancel={event => {event.preventDefault(); clear(); closeDrawer();}}
      onClick={event => {if (event.target === event.currentTarget) closeDrawer();}}>
      <ReviewPanel {...panel} close={closeDrawer} />
      {drawerOpen && toast}
    </dialog>}
    {(wide || !drawerOpen || view !== "review") && toast}
  </div>;
}
