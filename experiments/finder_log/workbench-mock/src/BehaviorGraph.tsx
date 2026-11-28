import { useEffect, useRef, useState } from "react";
import {
  Background, Handle, MarkerType, Position, ReactFlow, ReactFlowProvider, useReactFlow,
  type Edge, type Node, type NodeProps,
} from "@xyflow/react";
import { ArrowUpRight, TriangleAlert } from "lucide-react";
import type { DecisionId, EdgeKind, Fact, ScenarioId } from "./data";
import { lookupReceipt, patternNames, replayFileSource, requestedCards, selectedArm, type ReplayConfig, type StudyId } from "./replay";
import { PatternReason } from "./ReplayPanel";

type RoleNode = Node<{ title: string; subtitle: string; highlighted: boolean; danger: boolean }, "role">;
type Link = { from: string; to: string; kind: EdgeKind; flagged?: boolean };

const colors = { actual: "#268268", allowed: "#8094a8", verify: "#7554a6", problem: "#b4493d" };

function AgentNode({ data }: NodeProps<RoleNode>) {
  return <div className={`agent-node ${data.highlighted ? "agent-node-active" : ""} ${data.danger ? "agent-node-danger" : ""}`}>
    <Handle type="target" position={Position.Left} id="left-in" />
    <Handle type="target" position={Position.Top} id="top-in" />
    <Handle type="source" position={Position.Right} id="right-out" />
    <Handle type="source" position={Position.Bottom} id="bottom-out" />
    <strong>{data.title}</strong><small>{data.subtitle}</small>
  </div>;
}

const nodeTypes = { role: AgentNode };

function FlowCanvas({ scenario, decision, selected, reveal }: {
  scenario: ScenarioId; decision: DecisionId | null; selected?: Fact; reveal: (id: string) => void;
}) {
  const container = useRef<HTMLDivElement>(null);
  const { fitView } = useReactFlow();
  const scope = scenario === "scope";
  const repaired = decision !== null && decision !== "hold";
  const activePath = selected?.agentPath ?? [];
  const middle = scope
    ? [["Footnotes", "작업 1개"], ["Financials", "작업 5개"]]
    : [["Legal", "사건 식별"], ["Risk", "위험 검토"], ["Financials", "충당금 확인"]];
  const entries = [
    { id: "Question", label: "질문 분해", subtitle: "역할 배정", x: 0, y: 76 },
    ...middle.map(([id, subtitle], index) => ({ id, label: id, subtitle, x: 160, y: 6 + index * (scope ? 125 : 72) })),
    { id: "Assembler", label: "Assembler", subtitle: "근거 수집", x: 347, y: 41 },
    { id: "SHACL", label: "SHACL", subtitle: "검토 관문", x: 347, y: 136 },
  ];
  const timing: EdgeKind = repaired ? "actual" : "allowed";
  const links: Link[] = scope
    ? [{ from: "Footnotes", to: "Assembler", kind: timing },
       { from: "Financials", to: "Assembler", kind: timing, flagged: !repaired || Boolean(selected?.violationIds.length) }]
    : [{ from: "Legal", to: "Risk", kind: timing }, { from: "Legal", to: "Financials", kind: timing },
       { from: "Legal", to: "Assembler", kind: timing }, { from: "Risk", to: "Assembler", kind: timing },
       { from: "Financials", to: "Assembler", kind: timing }, { from: "Risk", to: "Financials", kind: "allowed", flagged: true }];
  if (scope && repaired && selected?.violationIds.length) {
    links[1] = { from: "Financials", to: "Assembler", kind: "allowed", flagged: true };
  }
  links.push(
    ...middle.map(([to]): Link => ({ from: "Question", to, kind: "allowed" })),
    { from: "Assembler", to: "SHACL", kind: "verify" },
  );

  const nodes: RoleNode[] = entries.map(({ id, label, subtitle, x, y }) => ({
    id, type: "role", position: {x, y},
    data: {title: label, subtitle, highlighted: activePath.includes(id),
      danger: scope && id === "Financials" && Boolean(selected?.violationIds.length)},
    ariaLabel: `${label}, ${subtitle}`,
  }));
  const edges: Edge[] = links.map(({ from, to, kind, flagged }) => {
    const index = activePath.indexOf(from);
    const highlighted = index >= 0 && activePath[index + 1] === to;
    const stroke = flagged ? colors.problem : colors[kind];
    const vertical = (from === "Assembler" && to === "SHACL")
      || (from === "Risk" && to === "Financials");
    return {
      id: `${from}-${to}`, source: from, target: to,
      sourceHandle: vertical ? "bottom-out" : "right-out",
      targetHandle: vertical ? "top-in" : "left-in",
      type: "smoothstep",
      style: { stroke, strokeWidth: highlighted ? 3.4 : 1.6,
        strokeDasharray: kind === "allowed" ? "5 4" : undefined,
        opacity: selected && !highlighted ? (flagged ? 0.78 : 0.34) : 1 },
      markerEnd: { type: MarkerType.ArrowClosed, color: stroke },
      ariaLabel: `${from} → ${to} · ${flagged ? "문제 경로" : kind === "actual" ? "실제 전달" : kind === "verify" ? "검증 흐름" : "예정 경로"}`,
    };
  });
  useEffect(() => {
    if (!container.current) return;
    const observer = new ResizeObserver(() => { void fitView({padding: 0.17}); });
    observer.observe(container.current);
    return () => observer.disconnect();
  }, [fitView]);

  function focusNode(nodeId: string) {
    if (selected?.agentPath.includes(nodeId)) reveal(selected.id);
    else if (nodeId === "Financials" || nodeId === "Assembler" || nodeId === "SHACL" || (!scope && nodeId === "Risk")) {
      reveal(scope ? "opening" : "pendingCharge");
    }
  }

  return <div className="flow-shell" ref={container} onKeyDownCapture={event => {
    if (!(event.target instanceof Element) || (event.key !== "Enter" && event.key !== " ")) return;
    const id = event.target.closest<HTMLElement>(".react-flow__node")?.dataset.id;
    if (id) {
      event.preventDefault();
      event.stopPropagation();
      focusNode(id);
    }
  }}>
    <ReactFlow
      aria-label="에이전트 행동 그래프"
      nodes={nodes} edges={edges} nodeTypes={nodeTypes}
      fitView fitViewOptions={{padding: 0.17}} minZoom={0.3} maxZoom={1.15}
      nodesDraggable={false} nodesConnectable={false} edgesFocusable={false}
      zoomOnScroll={false} zoomOnDoubleClick={false} panOnDrag={false} preventScrolling={false}
      onNodeClick={(_, node) => focusNode(node.id)}
    >
      <Background color="#d0dae4" gap={14} size={1.2} />
    </ReactFlow>
  </div>;
}

export function BehaviorGraph(props: {
  scenario: ScenarioId; decision: DecisionId | null; selected?: Fact; reveal: (id: string) => void;
}) {
  const resumed = props.decision !== null && props.decision !== "hold";
  const scope = props.scenario === "scope";
  return <>
    <ReactFlowProvider><FlowCanvas {...props} /></ReactFlowProvider>
    <div className="edge-legend" aria-label="그래프 범례">
      <span className="actual">실제 전달</span><span className="allowed">예정·허용</span>
      <span className="verify">검증 흐름</span><span className="problem"><TriangleAlert size={11} /> 문제 경로</span>
    </div>
    {props.selected && <div className="inspect-route">
      <strong>{props.selected.agentPath.join(" → ")}</strong>
      <button className="text-button" onClick={() => props.reveal(props.selected!.id)}>채팅에서 보기 <ArrowUpRight size={13} /></button>
    </div>}
    <p className="graph-stats">허용 경로 {scope ? 2 : 5}개 중 실제 전달 {resumed ? scope ? 2 : 5 : 0}개 ·
      재조회 {resumed ? scope ? 11 : 6 : 0}회 · 초안 근거 조회 2회</p>
  </>;
}

type ReplayRole = { id: string; title: string; subtitle: string; x: number; y: number; cards?: string[]; detail: string; excluded?: boolean };

function ReplayCanvas({ roles, links, highlighted, pick }: {
  roles: ReplayRole[]; links: Link[]; highlighted: string[]; pick: (id: string) => void;
}) {
  const shell = useRef<HTMLDivElement>(null);
  const { fitView } = useReactFlow();
  useEffect(() => {
    if (!shell.current) return;
    const observer = new ResizeObserver(() => { void fitView({padding: 0.16}); });
    observer.observe(shell.current);
    return () => observer.disconnect();
  }, [fitView]);
  const nodes: RoleNode[] = roles.map(role => ({
    id: role.id, type: "role", position: {x: role.x, y: role.y},
    data: {title: role.title, subtitle: role.subtitle, highlighted: highlighted.includes(role.id), danger: Boolean(role.excluded)},
    ariaLabel: role.title,
  }));
  const edges: Edge[] = links.map(link => {
    const related = highlighted.includes(link.from) && highlighted.includes(link.to);
    const stroke = link.kind === "verify" ? colors.verify : colors.allowed;
    const from = roles.find(role => role.id === link.from);
    const to = roles.find(role => role.id === link.to);
    const vertical = from?.x === to?.x;
    return {
      id: `${link.from}--${link.to}`, source: link.from, target: link.to,
      sourceHandle: vertical ? "bottom-out" : "right-out", targetHandle: vertical ? "top-in" : "left-in",
      type: "smoothstep", markerEnd: {type: MarkerType.ArrowClosed, color: stroke},
      style: {stroke, strokeWidth: related ? 3 : 1.6, strokeDasharray: link.kind === "verify" ? undefined : "5 4"},
    };
  });
  return <div className="flow-shell replay-flow" ref={shell} onKeyDownCapture={event => {
    if (!(event.target instanceof Element) || (event.key !== "Enter" && event.key !== " ")) return;
    const id = event.target.closest<HTMLElement>(".react-flow__node")?.dataset.id;
    if (id) { event.preventDefault(); event.stopPropagation(); pick(id); }
  }}>
    <ReactFlow nodes={nodes} edges={edges} nodeTypes={nodeTypes} fitView fitViewOptions={{padding: 0.16}}
      minZoom={0.3} maxZoom={1.15} nodesDraggable={false} nodesConnectable={false}
      edgesFocusable={false} zoomOnScroll={false} zoomOnDoubleClick={false} panOnDrag={false} preventScrolling={false}
      onNodeClick={(_, node) => pick(node.id)}>
      <Background color="#d0dae4" gap={14} size={1.2} />
    </ReactFlow>
  </div>;
}

export function ReplayBehavior({ scenario, config, fact, reveal }: {
  scenario: StudyId; config: ReplayConfig; fact?: Fact; reveal: (id: string) => void;
}) {
  const [picked, setPicked] = useState<string | null>(null);
  const cards = requestedCards(scenario, config);
  const single = config.pattern === "single";
  const star = config.pattern === "star";
  const validate = config.pattern === "routed" && config.tools !== "plain";
  const calculator = validate && config.tools === "calculator";
  const receipt = lookupReceipt(scenario, config);
  const source = validate ? "scope" : "input";
  const roles: ReplayRole[] = [{
    id: "input", title: "공시 카드", subtitle: `${cards.all.length}개 입력`,
    x: 0, y: validate ? 1 : 60, cards: cards.all, detail: "같은 근거 설정 안에서 패턴마다 후보 카드가 같습니다.",
  }];
  const links: Link[] = [];
  if (validate) {
    roles.push({id: "scope", title: "Relate 범위 검증", subtitle: cards.filtered ? "허용 2 · 제외 1" : `허용 ${cards.visible.length}개`, x: 0, y: 74,
      cards: cards.visible, excluded: cards.filtered, detail: cards.filtered
        ? "FY2023 당시 범위의 FY2022 재고를 제외했습니다. FY2024 비교 범위의 기초 재고가 없습니다."
        : "발행사와 보고 범위에 맞는 카드를 다음 단계에 보냅니다."});
    links.push({from: "input", to: "scope", kind: "verify"});
  }
  if (single) {
    roles.push({id: "single", title: "단일 에이전트", subtitle: "읽기 · 계산 · 답변", x: 175, y: 60,
      cards: cards.all, detail: "한 모델 호출에서 전체 카드를 읽고 두 연도를 모두 답합니다."});
    links.push({from: source, to: "single", kind: "allowed"});
  } else {
    roles.push(
      {id: "income", title: "매출원가 담당", subtitle: "분자 추출", x: 158, y: 3, cards: star ? cards.visible : cards.costs,
        detail: "손익계산서에서 두 회계연도의 매출원가를 확인해 병합기에 메모를 보냅니다."},
      {id: "inventory", title: "재고 담당", subtitle: "기초·기말 확인", x: 158, y: 142, cards: star ? cards.visible : cards.inventories,
        detail: "재무상태표에서 평균 재고에 필요한 기초·기말 값을 확인해 병합기에 메모를 보냅니다."},
      {id: "answer", title: "답변 병합", subtitle: calculator ? "메모 + 계산 영수증" : "근거 + 담당 메모", x: 335, y: 74,
        cards: cards.visible, detail: calculator ? "역할 메모, 허용 카드, Decimal 결과와 피연산자 ID를 함께 읽습니다."
          : "두 역할의 메모와 근거 카드를 함께 읽고 모델이 회전율을 계산합니다."},
    );
    links.push({from: source, to: "income", kind: "allowed"}, {from: source, to: "inventory", kind: "allowed"},
      {from: "income", to: "answer", kind: "allowed"}, {from: "inventory", to: "answer", kind: "allowed"});
    if (calculator) {
      roles.push({id: "calculator", title: "Decimal 계산", subtitle: "도구 · 피연산자 확인", x: 158, y: 74, cards: cards.visible,
        detail: "매출원가를 기초·기말 평균 재고로 나눕니다. 같은 범위의 값이 없으면 해당 연도를 보류합니다."});
      links.push({from: "scope", to: "calculator", kind: "verify"}, {from: "calculator", to: "answer", kind: "verify"});
    }
  }
  const defaultRole = single ? "single" : fact?.replay || fact?.calculation ? "answer"
    : fact?.proof?.row === "Cost of sales" ? "income" : "inventory";
  const active = roles.find(role => role.id === picked) ?? roles.find(role => role.id === defaultRole) ?? roles[0];
  const highlighting = [active.id];
  if (active.id === "income" || active.id === "inventory") highlighting.push(source, "answer");
  if (active.id === "answer" && calculator) highlighting.push("calculator");
  return <>
    <PatternReason config={config} />
    <div className="replay-path-label"><strong>{patternNames[config.pattern]}</strong><span>설계 경로</span></div>
    <ReactFlowProvider><ReplayCanvas roles={roles} links={links} highlighted={highlighting} pick={setPicked} /></ReactFlowProvider>
    <div className="role-detail">
      <strong>{active.title}</strong><p>{active.detail}</p>
      {active.cards && <>
        <p>{active.id === "scope" ? "통과한 카드" : "입력 카드"}</p>
        <div className="citation-list">{active.cards.map(id => {
          const source = replayFileSource(scenario, id);
          return source ? <a href={source.url} target="_blank" rel="noreferrer" key={id}><code>{id}</code> · {source.row} ↗</a> : <code key={id}>{id}</code>;
        })}</div>
      </>}
      {cards.filtered && <p className="replay-fail"><TriangleAlert size={13} /> <code>original-fy2022</code> 제외</p>}
      {fact && <button className="text-button" onClick={() => reveal(fact.id)}>채팅의 숫자 보기 <ArrowUpRight size={13} /></button>}
    </div>
    <p className="graph-stats">모델 호출 {receipt.calls}회 · <code>{selectedArm(config)}</code></p>
  </>;
}
