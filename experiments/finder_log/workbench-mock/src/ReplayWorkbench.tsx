import {
  createContext, useContext, useEffect, useRef, useState, type CSSProperties, type FormEvent, type ReactNode,
} from "react";
import {
  ArrowRight, ArrowUp, Check, ChevronRight, CircleHelp, Clock3, FileText, GitFork, Info,
  LockKeyhole, MessageSquare, PanelLeftClose, PanelLeftOpen, PanelRightOpen,
  RotateCcw, ShieldCheck, TriangleAlert, UserRound,
} from "lucide-react";
import { defaultSections, Inspector, type OpenSections, type SectionName } from "./Inspector";
import { displayNumber, scenarios, type DecisionId, type FactStatus, type ScenarioId } from "./data";
import { getFact, initialReplay, isStudy, lookupReceipt, type ReplayConfig } from "./replay";
import { ReplayControls, ReplayOutcome } from "./ReplayPanel";

const statusInfo = {
  verified: { title: "검증됨", Icon: Check },
  unverified: { title: "미검증", Icon: Clock3 },
  violation: { title: "범위 위반", Icon: TriangleAlert },
} satisfies Record<FactStatus, { title: string; Icon: typeof Check }>;

const Selection = createContext<{
  selectedFactId: string | null; select: (id: string) => void; jumpId: string | null;
}>({ selectedFactId: null, select: () => {}, jumpId: null });

function FactChip({ id }: {id: string}) {
  const {selectedFactId, select, jumpId} = useContext(Selection);
  const fact = getFact(id);
  const {title, Icon} = statusInfo[fact.status];
  return <button type="button" data-fact-id={id} aria-pressed={selectedFactId === id}
    aria-label={`${fact.label} ${displayNumber(fact.value)} ${fact.unit} · ${title}`}
    title={`${fact.label} · ${title}`}
    className={`fact-chip ${fact.status} ${jumpId === id ? "fact-flash" : ""}`}
    onClick={() => select(id)}><Icon size={12} aria-hidden="true" /><b>{displayNumber(fact.value)}</b></button>;
}

function Message({ kind, title, children }: {
  kind: "user" | "draft" | "violation" | "policy" | "final" | "explanation" | "record";
  title: string; children: ReactNode;
}) {
  const icons = { user: UserRound, draft: MessageSquare, violation: TriangleAlert,
    policy: LockKeyhole, final: ShieldCheck, explanation: Info, record: Check };
  const Icon = icons[kind];
  return <article className={`message message-${kind}`} data-message={kind}>
    <div className="message-icon" aria-hidden="true"><Icon size={17} /></div>
    <div className="message-body">
      <div className="message-label">{title}{kind === "draft" && <span className="tag">미검증</span>}</div>
      {children}
    </div>
  </article>;
}

function DecisionCard({ scenario, decide, explain }: {
  scenario: ScenarioId; decide: (action: DecisionId) => void; explain: () => void;
}) {
  return <div className="decision-card" aria-label="사용자 결정">
    <div className="decision-heading"><strong>어떤 기준으로 진행할까요?</strong>
      <button type="button" className="text-button" onClick={explain}><CircleHelp size={14} />왜 어긋났나요?</button></div>
    <div className="decision-actions">
      {scenarios[scenario].options.map((option, index) =>
        <button key={option.id} type="button" className={`action ${index === 0 ? "primary" : "secondary"}`}
          onClick={() => decide(option.id)}>{option.label}{index === 0 && <ArrowRight size={14} />}</button>)}
    </div>
  </div>;
}

function FinalAnswer({ decision }: {decision: DecisionId}) {
  if (decision === "hold") return <Message kind="record" title="답변 보류">
    <p>검토 내용을 남겼습니다. 이 답변에는 숫자를 채택하지 않았습니다.</p>
  </Message>;
  return <Message kind="final" title="검증된 답변">
    {decision === "recalculate" && <>
      <p>FY2024 재고회전율은 <FactChip id="result24" />회입니다. FY2023은 같은 범위의 기초 재고가 없어 보류했습니다.</p>
      <p className="operand-list">매출원가 <FactChip id="cost24" /> · 기초 재고 <FactChip id="newBalance" />
        {" · "}기말 재고 <FactChip id="close24" /><span className="unit">USD million</span></p>
    </>}
    {decision === "keep" && <>
      <p>FY2023 공시 기준 재고회전율은 <FactChip id="result23" />회입니다. 같은 기준으로 계산할 수 있는 FY2024 비교는 보류했습니다.</p>
      <p className="operand-list">매출원가 <FactChip id="cost23" /> · 기초 재고 <FactChip id="keptOpening" />
        {" · "}기말 재고 <FactChip id="oldBalance" /><span className="unit">USD million</span></p>
    </>}
    {decision === "reroute" && <p>승인된 경로에서 동일 사건의 근거를 확인했습니다. 예시 공시의 충당금은 <FactChip id="charge" />백만 달러입니다.</p>}
  </Message>;
}

type Conversation = { scenario: ScenarioId; question: string; decision: DecisionId | null; explained: boolean };
function fresh(scenario: ScenarioId, question: string = scenarios[scenario].question): Conversation {
  return {scenario, question, decision: null, explained: false};
}

function readConversation(): Conversation {
  try {
    const stored = sessionStorage.getItem("filing-review-mock-v2");
    if (!stored) return fresh("nike");
    const data = JSON.parse(stored);
    if ((data.scenario === "nike" || data.scenario === "scope" || data.scenario === "policy") && typeof data.question === "string"
      && typeof data.explained === "boolean") {
      const id = data.scenario as ScenarioId;
      const decision = scenarios[id].options.find(option => option.id === data.decision)?.id ?? null;
      return {scenario: id, question: data.question, decision, explained: data.explained};
    }
  } catch {
    // The workbench also works when browser storage is disabled.
  }
  return fresh("nike");
}

const stageNames = ["작업 분기", "초안 검증", "사용자 검토", "근거 재조회", "답변"];

function Stepper({decision}: {decision: DecisionId | null}) {
  const current = decision ? 4 : 2;
  return <ol className="steps" aria-label="실행 진행 상태">
    {stageNames.map((name, index) => {
      const skipped = index === 3 && decision === "hold";
      return <li key={name} aria-current={index === current ? "step" : undefined}
        className={index === current ? "current" : index < current && !skipped ? "done" : skipped ? "skipped" : ""}>
        <span className="step-dot">{index < current && !skipped && <Check size={9} />}</span>
        {index === 4 && decision === "hold" ? "보류" : skipped ? "재조회 생략" : name}
      </li>;
    })}
  </ol>;
}

export default function ReplayWorkbench() {
  const [log, setLog] = useState(readConversation);
  const {scenario, question, decision, explained} = log;
  const sample = scenarios[scenario];
  const [replay, setReplay] = useState(() => initialReplay(scenario));
  const receipt = isStudy(scenario) ? lookupReceipt(scenario, replay) : null;
  const [selectedFactId, setSelectedFactId] = useState<string | null>(null);
  const [jumpId, setJumpId] = useState<string | null>(null);
  const [openSections, setOpenSections] = useState<OpenSections>(defaultSections);
  const [wide, setWide] = useState(() => matchMedia("(min-width: 1200px)").matches);
  const [collapsed, setCollapsed] = useState(() => matchMedia("(max-width: 850px)").matches);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [chatShare, setChatShare] = useState(58);
  const [message, setMessage] = useState("");
  const [inputNote, setInputNote] = useState("");
  const transcript = useRef<HTMLDivElement>(null);
  const drawer = useRef<HTMLDialogElement>(null);
  const drawerButton = useRef<HTMLButtonElement>(null);
  const split = useRef<HTMLDivElement>(null);
  const jumpTarget = useRef<string | null>(null);

  function clearSelection() {
    setSelectedFactId(null);
    setJumpId(null);
    setOpenSections(defaultSections);
  }

  useEffect(() => {
    const layout = matchMedia("(min-width: 1200px)");
    const onResize = () => {
      setWide(layout.matches);
      if (layout.matches) setDrawerOpen(false);
    };
    layout.addEventListener("change", onResize);
    return () => layout.removeEventListener("change", onResize);
  }, []);

  useEffect(() => {
    try { sessionStorage.setItem("filing-review-mock-v2", JSON.stringify(log)); }
    catch { /* Storage is optional in private browsing. */ }
  }, [log]);

  useEffect(() => {
    const dialog = drawer.current;
    if (dialog && drawerOpen && !dialog.open) dialog.showModal();
    if (dialog && !drawerOpen && dialog.open) dialog.close();
    const id = jumpTarget.current;
    if (!id || (!wide && drawerOpen)) return;
    jumpTarget.current = null;
    const chip = transcript.current?.querySelector<HTMLButtonElement>(`[data-fact-id="${id}"]`);
    chip?.focus({preventScroll: true});
    chip?.scrollIntoView({block: "nearest", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth"});
  }, [drawerOpen, wide, selectedFactId, jumpId]);

  useEffect(() => {
    function shortcut(event: KeyboardEvent) {
      if (event.key === "Escape" && !drawer.current?.open) clearSelection();
    }
    window.addEventListener("keydown", shortcut);
    return () => window.removeEventListener("keydown", shortcut);
  }, []);

  useEffect(() => {
    if (!jumpId) return;
    const timeout = setTimeout(() => setJumpId(null), 1200);
    return () => clearTimeout(timeout);
  }, [jumpId]);

  useEffect(() => {
    if (explained || decision) {
      const scroller = transcript.current;
      if (scroller) scroller.scrollTop = scroller.scrollHeight;
    }
  }, [explained, decision]);

  function select(id: string) {
    setSelectedFactId(id);
    setJumpId(null);
    setOpenSections(sections => ({...sections, validation: true, evidence: true, behavior: true}));
    if (!wide) setDrawerOpen(true);
  }

  function reveal(id: string) {
    jumpTarget.current = id;
    setSelectedFactId(id);
    setJumpId(id);
    setOpenSections(sections => ({...sections, validation: true, evidence: true, behavior: true}));
    if (!wide) setDrawerOpen(false);
    else if (selectedFactId === id && jumpId === id) {
      transcript.current?.querySelector<HTMLButtonElement>(`[data-fact-id="${id}"]`)?.focus();
      jumpTarget.current = null;
    }
  }

  function closeDrawer() {
    setDrawerOpen(false);
    requestAnimationFrame(() => drawerButton.current?.focus());
  }

  function chooseScenario(id: ScenarioId, prompt?: string) {
    setLog(fresh(id, prompt));
    setReplay(initialReplay(id));
    setMessage("");
    setInputNote("");
    clearSelection();
    if (transcript.current) transcript.current.scrollTop = 0;
    if (innerWidth < 640) setCollapsed(true);
  }

  function decide(id: DecisionId) {
    setLog(current => current.decision ? current : {...current, decision: id});
    setInputNote("");
  }

  function askWhy() {
    setLog(current => ({...current, explained: true}));
    setInputNote("");
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    const text = message.trim();
    if (!text) return;
    if (!decision && scenario !== "nike" && /^(왜|설명|근거 설명)/.test(text)) askWhy();
    else if (!decision && scenario !== "nike" && /^(보류|중단)/.test(text)) decide("hold");
    else if (!decision && scenario === "scope" && /기준 유지/.test(text)) decide("keep");
    else if (!decision && scenario !== "nike" && /재계산|재검증|재조회/.test(text)) decide(scenario === "scope" ? "recalculate" : "reroute");
    else if (/재고\s*회전율|inventory turnover/i.test(text)
      && [...text.matchAll(/\bFY(20\d{2})/gi)].every(match => ["2023", "2024"].includes(match[1]))) {
      const next = /nike|나이키/i.test(text) ? "nike" : /johnson controls|\bjci\b|존슨/i.test(text) || scenario === "scope" ? "scope" : "nike";
      chooseScenario(next, text);
    }
    else if (/환경\s*복구|충당금|remediation/i.test(text)) chooseScenario("policy", text);
    else {
      setInputNote("NIKE·Johnson Controls의 FY2023·FY2024 재고회전율과 환경 복구 소송 예시를 지원합니다.");
      return;
    }
    setMessage("");
  }

  function toggle(name: SectionName) {
    setOpenSections(sections => ({...sections, [name]: !sections[name]}));
  }

  function changeReplay(config: ReplayConfig) {
    setReplay(config);
    setSelectedFactId(null);
    setJumpId(null);
  }

  function openPath() {
    setOpenSections(sections => ({...sections, behavior: true}));
    if (!wide) setDrawerOpen(true);
    requestAnimationFrame(() => requestAnimationFrame(() => {
      document.querySelector("[data-section=behavior] .section-toggle")?.scrollIntoView({block: "start"});
    }));
  }

  function resize(share: number) {
    setChatShare(Math.min(68, Math.max(55, share)));
  }

  const inspector = {
    scenario, decision, selectedFactId, openSections, replay,
    toggle, reveal, clear: clearSelection,
  };
  const decisionLabel = sample.options.find(option => option.id === decision)?.label;
  return <Selection.Provider value={{selectedFactId, select, jumpId}}>
    <div className={`app-shell ${collapsed ? "nav-collapsed" : ""}`}
      onClick={event => {
        if (event.target instanceof HTMLElement && event.target.hasAttribute("data-clear-background")) clearSelection();
      }}>
      <aside className="sidebar" aria-label="시나리오 목록">
        <div className="brand-row">
          <span className="brand-mark" aria-hidden="true"><GitFork size={22} /></span>
          <div className="brand-text"><b>Filing Relay</b><span>검증 워크벤치</span></div>
          <button className="nav-toggle" type="button" aria-label={collapsed ? "사이드바 펼치기" : "사이드바 접기"} onClick={() => setCollapsed(!collapsed)}>
            {collapsed ? <PanelLeftOpen size={18} /> : <PanelLeftClose size={18} />}
          </button>
        </div>
        <div className="scenario-list">
          <h2>시나리오</h2>
          {(["nike", "scope", "policy"] as const).map(id => {
            const Icon = id === "policy" ? LockKeyhole : FileText;
            return <button key={id} type="button" className="scenario" aria-label={scenarios[id].title} title={scenarios[id].title}
              aria-pressed={scenario === id} onClick={() => chooseScenario(id)}>
              <Icon size={17} /><span><strong>{scenarios[id].title}</strong><small>{scenarios[id].subtitle}</small></span><ChevronRight size={14} />
            </button>;
          })}
        </div>
        <button type="button" className="restart" title="시나리오 다시 시작" aria-label="시나리오 다시 시작" onClick={() => chooseScenario(scenario)}>
          <RotateCcw size={15} /><span>다시 시작</span>
        </button>
        <a className="restart replay-link" href="./" title="답변 검토 워크벤치" aria-label="답변 검토 워크벤치"><ShieldCheck size={15} /><span>답변 검토</span></a>
        <a className="restart replay-link" href="?view=patterns" title="전체 17개 패턴 비교" aria-label="전체 17개 패턴 비교"><GitFork size={15} /><span>전체 패턴 비교</span></a>
        <div className="sidebar-footer"><span className="mock-dot" /> <span>목업 · 예시 데이터</span></div>
      </aside>

      <div className="work-area" ref={split} data-clear-background style={{"--chat-share": `${chatShare}%`} as CSSProperties}>
        <main className="chat" aria-label="질문과 검토 채팅">
          <header className="chat-header">
            <div className="chat-title">
              <h1>{sample.title}</h1>
              {!wide && <button ref={drawerButton} type="button" className="open-inspector" onClick={() => setDrawerOpen(true)}>
                <PanelRightOpen size={17} /><span>검증 보기</span>
              </button>}
            </div>
            <Stepper decision={scenario === "nike" ? "recalculate" : decision} />
          </header>
          <div className="transcript" ref={transcript} data-clear-background>
            <div className="thread" data-clear-background>
              <Message kind="user" title="사용자"><p>{question}</p></Message>
              {isStudy(scenario) && receipt && <>
                <ReplayControls config={replay} change={changeReplay} openPath={openPath} />
                <Message kind={receipt.strict ? "final" : "draft"} title="기록된 모델 응답">
                  <ReplayOutcome scenario={scenario} config={replay} chip={id => <FactChip id={id} />} />
                </Message>
              </>}
              {scenario === "nike" && <Message kind="explanation" title={replay.evidence === "prior_filing" ? "두 공시를 연결한 근거" : "빠진 기초 재고"}>
                {replay.evidence === "prior_filing" && <p>두 공시의 FY2023 기말 재고 <FactChip id="nikeClosing23" />는 같습니다. 이전 10-K에서 기초 재고 <FactChip id="nikeOpening" />를 가져와 두 해를 계산할 수 있습니다.</p>}
                {replay.evidence === "prior_filing" && receipt?.strict && <p className="message-note">같은 연결 범위에서 회전율이 올라, FY2024에 재고가 더 빠르게 회전했습니다.</p>}
                {replay.evidence === "provided" && <p>제공 지문에는 FY2023 기말 재고 <FactChip id="nikeClosing23" />만 있습니다. 위에서 이전 10-K를 포함하면 FY2022 기초 재고를 확인할 수 있습니다.</p>}
              </Message>}
              {scenario === "scope" && <Message kind="violation" title={replay.evidence === "prior_filing" ? "보고 범위 불일치" : "기초 재고 부족"}>
                {replay.evidence === "prior_filing" ? <>
                  <p>FY2023 공시의 기초 재고 <FactChip id="opening" />는 FY2024 비교 범위에서 확인되지 않습니다.</p>
                  <p className="message-note">FY2023 기말 재고도 공시 기준에 따라 <FactChip id="oldBalance" />에서 <FactChip id="newBalance" />로 달라집니다.</p>
                </> : <p>제공 지문에 FY2022 기초 재고가 없습니다. 비교표의 FY2023 기말 재고는 <FactChip id="newBalance" />입니다.</p>}
                {!decision && <DecisionCard scenario={scenario} decide={decide} explain={askWhy} />}
              </Message>}
              {scenario === "policy" && <>
                <Message kind="draft" title="모델 초안"><p>복구 소송의 충당금 후보는 <FactChip id="pendingCharge" />백만 달러입니다.</p></Message>
                <Message kind="policy" title="온톨로지 정책 차단">
                  <p>승인되지 않은 <strong>Risk → Financials</strong> 경로에서 충당금 사실의 전달을 차단했습니다.</p>
                  {!decision && <DecisionCard scenario={scenario} decide={decide} explain={askWhy} />}
                </Message>
              </>}
              {explained && <>
                <Message kind="user" title="사용자"><p>왜 어긋났나요?</p></Message>
                <Message kind="explanation" title="검증 근거"><p>{sample.explanation}</p></Message>
              </>}
              {decision && <>
                <Message kind="record" title="사용자 결정"><p>{decisionLabel}</p></Message>
                <FinalAnswer decision={decision} />
              </>}
            </div>
          </div>
          <footer className="composer-area">
            <form className="composer" onSubmit={submit}>
              <label className="sr-only" htmlFor="chat-input">메시지 입력</label>
              <textarea id="chat-input" rows={1} maxLength={400} value={message}
                placeholder={!decision ? "질문하거나 검토 메시지를 입력하세요…" : "다른 예시 질문을 입력하세요…"}
                onChange={event => {setMessage(event.target.value); setInputNote("");}}
                onKeyDown={event => {
                  if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
                    event.preventDefault();
                    event.currentTarget.form?.requestSubmit();
                  }
                }} />
              <button type="submit" className="send" aria-label="메시지 전송" title="메시지 전송" disabled={!message.trim()}><ArrowUp size={19} /></button>
            </form>
            {inputNote && <p role="status" className="input-note">{inputNote}</p>}
          </footer>
        </main>
        {wide && <>
          <div className="splitter" role="separator" aria-orientation="vertical" aria-label="채팅과 인스펙터 너비 조절"
            aria-valuemin={55} aria-valuemax={68} aria-valuenow={Math.round(chatShare)} tabIndex={0}
            onPointerDown={event => event.currentTarget.setPointerCapture(event.pointerId)}
            onPointerMove={event => {
              if (!event.currentTarget.hasPointerCapture(event.pointerId) || !split.current) return;
              const rect = split.current.getBoundingClientRect();
              resize((event.clientX - rect.left) / rect.width * 100);
            }}
            onKeyDown={event => {
              const value = {ArrowLeft: chatShare - 2, ArrowRight: chatShare + 2, Home: 55, End: 68}[event.key];
              if (value !== undefined) { event.preventDefault(); resize(value); }
            }} />
          <aside className="inspector" aria-labelledby="inspector-title"><Inspector {...inspector} /></aside>
        </>}
      </div>
      {!wide && <dialog ref={drawer} className="inspector inspector-drawer" aria-labelledby="inspector-title"
        onCancel={event => { event.preventDefault(); clearSelection(); closeDrawer(); }}
        onClick={event => {if (event.target === event.currentTarget) closeDrawer();}}>
        <Inspector {...inspector} close={closeDrawer} />
      </dialog>}
    </div>
  </Selection.Provider>;
}
