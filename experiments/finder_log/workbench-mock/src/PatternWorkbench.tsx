import { useState } from "react";
import { Background, ConnectionMode, Controls, Handle, MarkerType, Position, ReactFlow, type Edge, type Node, type NodeProps } from "@xyflow/react";
import { ArrowRight, Check, GitFork, Minus } from "lucide-react";
import evidence from "./pattern-evidence.json";
import "./patterns.css";

type Handoff = {wave: number; source: string; target: string; ids: string[]; bytes: number};
type Route = {allowed: string[][]; events: Handoff[]; seen: string[]; hasValue: boolean; hasCitations: boolean};
type Summary = {pass: number; total: number; multiPass: number; multiTotal: number;
  sourcePass: number; sourceTotal: number; messages: number; bytes: number; scheduled: number};
type Study = {id: string; issuer: string; year: number; sourceUrl: string; expected: string;
  root: string; owners: {ref: string; role: string}[]; routes: Record<string, Route>};

const summaries: Record<string, Summary> = evidence.summaries;
const cases: Study[] = evidence.cases;
const roleNames: Record<string, string> = {
  Accounting: "회계", Footnotes: "주석", Financials: "재무", "Company overview": "기업 개요",
  Governance: "지배구조", "Shareholder return": "주주 환원", Legal: "법무", Risk: "리스크",
};
const families: Record<string, [string, string]> = {
  independent: ["독립", "역할 간 전달을 끕니다. 최종 담당자는 자신에게 배정된 근거만 볼 수 있습니다."],
  chain: ["체인", "각 역할이 다음 역할 한 곳으로 근거를 넘깁니다. 최종 담당자와 멀수록 전달 라운드가 늘어납니다."],
  ring: ["링", "역할을 순환 경로로 연결합니다. 각 역할은 다음 역할 한 곳에 전달할 수 있습니다."],
  star: ["고정 스타", "모든 전문 역할에서 최종 담당자로 직접 갈 수 있습니다. 증거 배정에 따라 실제 전송 여부가 달라집니다."],
  tree: ["트리", "하위 역할의 근거가 지정된 상위 역할을 거쳐 최종 담당자에게 올라갑니다."],
  layered: ["계층형", "하위 역할이 세 중간 역할에 근거를 넘길 수 있습니다. 최종 담당자는 중간 역할에서 받습니다."],
  complete: ["전결합", "모든 역할이 다른 모든 역할에 직접 보낼 수 있습니다. 같은 근거가 여러 경로로 전달될 수 있습니다."],
  community: ["커뮤니티", "같은 도메인 그룹 안에서 공유하고, 각 그룹의 대표가 최종 담당자에게 전달합니다."],
  role_adaptive: ["역할 적응형", "질문의 기본 협업 역할을 연결하고, 주석·손익·소송·위험 관련 단서에 따라 경로를 엽니다."],
  review_feedback: ["검토 피드백", "최종 담당자와 지정 협업 역할 사이를 양방향으로 연결해 같은 경로로 피드백할 수 있게 합니다."],
  task_fused: ["Relate 작업 라우팅", "이 질문에 필요한 근거를 가진 역할만 최종 담당자와 연결합니다."],
  random_sparse: ["무작위 희소", "시드에 따라 허용 경로 7개를 선택합니다. 근거가 최종 담당자에게 닿지 않는 경우도 비교합니다."],
  random_layer_matched: ["무작위 계층 수 대조", "계층형과 같은 수인 15개 경로를 무작위로 연결해 경로 배치의 영향을 비교합니다."],
};

function profile(pattern: string) {
  const seed = pattern.match(/_(\d+)$/)?.[1];
  const [name, reason] = families[seed ? pattern.slice(0, -seed.length - 1) : pattern];
  return {name: seed ? `${name} · ${seed}` : name, reason};
}

const number = new Intl.NumberFormat("ko-KR");
const percent = (count: number, n: number) => `${(100 * count / n).toFixed(2)}%`;

function layout(root: string, pattern: string) {
  const order = [root, ...evidence.roles.filter(role => role !== root).sort()];
  if (pattern === "chain") return order.map((_, i) => ({x: (i < 4 ? i : 7 - i) * 165, y: i < 4 ? 0 : 150}));
  if (pattern === "tree") return order.map((_, i) => {
    const level = Math.floor(Math.log2(i + 1));
    const slots = 2 ** level;
    return {x: ((i + 1 - slots + .5) / slots - .5) * (level === 3 ? 960 : 620), y: level * 75};
  });
  if (pattern === "layered") return order.map((_, i) => i === 0 ? {x: 0, y: 0} : i <= 3
    ? {x: (i - 2) * 165, y: 95} : {x: (i - 5.5) * 155, y: 190});
  const central = ["star", "task_fused", "role_adaptive", "review_feedback", "independent"].includes(pattern);
  return order.map((_, i) => {
    if (central && i === 0) return {x: 0, y: 0};
    const angle = 2 * Math.PI * (central ? (i - 1) / 7 : i / 8) - Math.PI / 2;
    return {x: Math.cos(angle) * 240, y: Math.sin(angle) * 128};
  });
}

type RoleNode = Node<{label: string; info: string; isRoot: boolean}, "routeRole">;
const ports = [Position.Top, Position.Right, Position.Bottom, Position.Left];

function Role({data}: NodeProps<RoleNode>) {
  return <div className={`pattern-node${data.isRoot ? " is-root" : ""}`}>
    {ports.map(side => <Handle key={side} id={side} type="source" position={side} isConnectable={false} />)}
    <strong>{data.label}</strong><small>{data.info}</small>
  </div>;
}

const nodeTypes = {routeRole: Role};

function CaseGraph({study, route, pattern, active, pick, usedOnly}: {
  study: Study; route: Route; pattern: string; active: string; pick: (id: string) => void; usedOnly: boolean;
}) {
  const order = [study.root, ...evidence.roles.filter(role => role !== study.root).sort()];
  const positions = layout(study.root, pattern);
  const nodes: RoleNode[] = order.map((id, index) => {
    const count = study.owners.filter(item => item.role === id).length;
    return {id, type: "routeRole", position: positions[index], selected: id === active,
      ariaLabel: `${roleNames[id]}${id === study.root ? " · 답변 담당" : ""}`,
      data: {label: roleNames[id], isRoot: id === study.root,
        info: id === study.root ? "답변 담당" : count ? `배정 근거 ${count}개` : "배정 근거 없음"}};
  });
  const edges: Edge[] = route.allowed.flatMap(([from, to]) => {
    const used = route.events.some(event => event.source === from && event.target === to);
    if (usedOnly && !used) return [];
    const source = positions[order.indexOf(from)], target = positions[order.indexOf(to)];
    const dx = target.x - source.x, dy = target.y - source.y;
    const [start, end] = Math.abs(dx) >= Math.abs(dy) * 1.3
      ? dx > 0 ? [Position.Right, Position.Left] : [Position.Left, Position.Right]
      : dy > 0 ? [Position.Bottom, Position.Top] : [Position.Top, Position.Bottom];
    const color = used ? "#225e82" : "#8193a3";
    const nearby = from === active || to === active;
    return [{id: `${from}/${to}`, source: from, target: to, sourceHandle: start, targetHandle: end,
      ariaLabel: `${roleNames[from]} → ${roleNames[to]} · ${used ? "재생에서 실제 전달" : "허용 경로"}`,
      markerEnd: {type: MarkerType.ArrowClosed, color},
      style: {stroke: color, strokeWidth: used || nearby ? 2.2 : 1.2, strokeDasharray: used ? undefined : "4 4",
        opacity: used || nearby ? 1 : .42}}];
  });
  return <div className="pattern-flow" onKeyDownCapture={event => {
    if (!(event.target instanceof Element) || (event.key !== "Enter" && event.key !== " ")) return;
    const id = event.target.closest<HTMLElement>(".react-flow__node")?.dataset.id;
    if (id) { event.preventDefault(); event.stopPropagation(); pick(id); }
  }}>
    <ReactFlow<RoleNode> nodes={nodes} edges={edges} nodeTypes={nodeTypes} fitView fitViewOptions={{padding: .16}}
      minZoom={.2} maxZoom={1.5} nodesDraggable={false} nodesConnectable={false} elementsSelectable={false}
      edgesFocusable={false} connectionMode={ConnectionMode.Loose}
      zoomOnScroll={false} preventScrolling={false} onNodeClick={(_, node) => pick(node.id)}>
      <Background gap={18} color="#cfdce5" />
      <Controls showInteractive={false} />
    </ReactFlow>
  </div>;
}

function Score({ok, children}: {ok: boolean; children: string}) {
  const Icon = ok ? Check : Minus;
  return <span className={ok ? "replay-pass" : "replay-fail"}><Icon size={14} />{children}</span>;
}

function PatternSelect({name, value, change}: {name: string; value: string; change: (id: string) => void}) {
  return <label>{name}<select value={value} onChange={event => change(event.target.value)}>
    {evidence.patterns.map(id => <option key={id} value={id}>{profile(id).name}</option>)}
  </select></label>;
}

export default function PatternWorkbench() {
  const [pattern, setPattern] = useState("task_fused");
  const [baseline, setBaseline] = useState("star");
  const [caseId, setCaseId] = useState("0a19c044");
  const [activeRole, setRole] = useState<string | null>(null);
  const [usedOnly, setUsedOnly] = useState(false);
  const study = cases.find(item => item.id === caseId)!;
  const route = study.routes[pattern], current = summaries[pattern], control = summaries[baseline];
  const active = activeRole ?? study.root;
  const assigned = study.owners.filter(item => item.role === active).map(item => item.ref);
  const roleEvents = route.events.filter(event => event.source === active || event.target === active);
  const roleEdges = route.allowed.filter(edge => edge.includes(active));
  const stats = [
    {label: "정답·근거 동시 통과", value: percent(current.pass, current.total), sub: `${number.format(current.pass)} / ${number.format(current.total)}`, compare: percent(control.pass, control.total)},
    {label: "복수 제공 참조 통과", value: percent(current.multiPass, current.multiTotal), sub: `${current.multiPass} / ${current.multiTotal}`, compare: percent(control.multiPass, control.multiTotal)},
    {label: "실제 근거 ID 전송", value: number.format(current.messages), sub: `${number.format(current.bytes)} B`, compare: number.format(control.messages)},
    {label: "예약한 역할×라운드", value: number.format(current.scheduled), compare: number.format(control.scheduled)},
  ];

  return <div className="patterns-page">
    <header className="patterns-header">
      <a className="patterns-brand" href="./"><GitFork size={20} />Filing Relay</a>
      <nav aria-label="워크벤치 화면"><a href="./">답변 검토</a><a href="?view=replay">공시 결합 재생</a><a href="?view=patterns" aria-current="page">전체 패턴 비교</a></nav>
    </header>
    <main className="patterns-main">
      <div className="patterns-title"><div><h1>FinDER 통신 패턴 비교</h1>
        <p>8개 역할 · 패턴 {evidence.patterns.length}개 · 문항 {number.format(current.total)}개</p></div>
        <div className="patterns-selects"><PatternSelect name="살펴볼 패턴" value={pattern} change={setPattern} />
          <PatternSelect name="비교 기준" value={baseline} change={setBaseline} /></div>
      </div>
      <div className="patterns-stats" aria-label="전량 실험 결과" aria-live="polite">
        {stats.map(stat => <div key={stat.label}><span>{stat.label}</span><strong>{stat.value}</strong>
          {stat.sub && <small>{stat.sub}</small>}<small className="patterns-control">{profile(baseline).name} {stat.compare}</small></div>)}
      </div>
      <p className="patterns-note">답변 품질은 FinDER 답안과 인용을 사용한 모델 채점입니다. 전송량은 근거 ID 페이로드입니다.</p>
      <div className="patterns-columns">
        <section className="pattern-card pattern-topology" aria-labelledby="topology-heading">
          <div className="pattern-card-header"><div><h2 id="topology-heading">{profile(pattern).name}의 통신 경로</h2><p>{profile(pattern).reason}</p></div>
            <label>원문 검토 사례<select value={caseId} onChange={event => {setCaseId(event.target.value); setRole(null);}}>
              {cases.map(item => <option key={item.id} value={item.id}>{item.issuer} FY{item.year}</option>)}
            </select></label></div>
          <CaseGraph key={`${pattern}/${caseId}`} {...{study, route, pattern, active, usedOnly}} pick={setRole} />
          <div className="pattern-legend"><span><i />재생에서 실제 전달</span><span><i />허용 경로</span>
            <label><input type="checkbox" checked={usedOnly} onChange={event => setUsedOnly(event.target.checked)} />사용한 경로만</label></div>
          <p className="patterns-note">허용 {route.allowed.length}개 · 재생 전달 {route.events.length}건 · 답변 담당이 확보한 근거 {route.seen.length}/{study.owners.length}개</p>
        </section>
        <section className="pattern-card pattern-inspect" aria-labelledby="receipt-heading">
          <h2 id="receipt-heading">{study.issuer} FY{study.year} 재고회전율</h2>
          <div className="pattern-source"><span>원문 재계산 <strong>{Number(study.expected).toFixed(2)}회</strong></span>
            <a href={study.sourceUrl} target="_blank" rel="noreferrer">SEC 원문 ↗</a></div>
          <div className="pattern-verdict"><h3>B200 저장 답변</h3><Score ok={route.hasValue}>{route.hasValue ? "원문 수치 일치" : "원문 수치 미확인"}</Score>
            <Score ok={route.hasCitations}>{route.hasCitations ? "필수 인용 모두 확인" : "필수 인용 미확인"}</Score></div>
          <div className="pattern-role-detail"><div className="pattern-role-head"><h3>역할별 근거</h3>
            <select aria-label="검토할 역할" value={active} onChange={event => setRole(event.target.value)}>
              {evidence.roles.map(id => <option key={id} value={id}>{roleNames[id]}</option>)}
            </select></div>
            <p>처음 배정된 참조 <code>{assigned.join(", ") || "없음"}</code></p>
            <p>연결된 허용 경로 {roleEdges.length}개</p>
            {roleEvents.length > 0 ? <ul>{roleEvents.map(event => <li key={`${event.wave}/${event.source}/${event.target}`}>
              <small>{event.wave}차</small> {roleNames[event.source]} <ArrowRight size={12} /> {roleNames[event.target]} <code>{event.ids.join(", ")}</code>
            </li>)}</ul> : <p>이 역할의 재생 전달 기록이 없습니다.</p>}
          </div>
        </section>
      </div>
      <section className="pattern-card patterns-table" aria-labelledby="all-patterns-heading">
        <h2 id="all-patterns-heading">17개 패턴 실측 결과</h2>
        <div tabIndex={0} aria-label="통신 패턴 실측 표"><table>
          <thead><tr><th scope="col">패턴</th><th scope="col">전체 통과율</th><th scope="col">복수 참조</th><th scope="col">원문 수치·인용</th>
            <th scope="col">근거 ID 전송</th><th scope="col">역할×라운드</th></tr></thead>
          <tbody>{evidence.patterns.map(id => {const row = summaries[id]; return <tr key={id} className={id === pattern ? "pattern-selected" : undefined}>
            <th scope="row"><button type="button" aria-pressed={id === pattern} onClick={() => setPattern(id)}>{profile(id).name}</button></th>
            <td>{percent(row.pass, row.total)}</td><td>{row.multiPass}/{row.multiTotal}</td><td>{row.sourcePass}/{row.sourceTotal}</td>
            <td>{number.format(row.messages)}</td><td>{number.format(row.scheduled)}</td></tr>;})}</tbody>
        </table></div>
      </section>
      <p className="patterns-note">그래프는 고정 FinDER 자료에서 같은 분배기와 통신 워커로 재생했습니다. 품질과 전량 비용은 저장된 B200 결과입니다.</p>
    </main>
  </div>;
}
