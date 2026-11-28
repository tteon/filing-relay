import { Background, MarkerType, Position, ReactFlow, type Edge, type Node } from "@xyflow/react";

const graphNodes: Node[] = [
  {id: "q", position: {x: 0, y: 64}, data: {label: "질문 분해"}},
  {id: "notes", position: {x: 128, y: 15}, data: {label: "Footnotes"}},
  {id: "numbers", position: {x: 128, y: 113}, data: {label: "Financials"}},
  {id: "merge", position: {x: 274, y: 63}, data: {label: "Assembler"}},
  {id: "verify", position: {x: 274, y: 139}, data: {label: "검증"}},
].map(node => ({...node, sourcePosition: node.id === "merge" ? Position.Bottom : Position.Right,
  targetPosition: node.id === "verify" ? Position.Top : Position.Left}));

export default function ReviewAgentGraph({ violation }: {violation: boolean}) {
  const graphEdges: Edge[] = [["q", "notes"], ["q", "numbers"], ["notes", "merge"], ["numbers", "merge"], ["merge", "verify"]]
    .map(([source, target]) => {
      const flagged = violation && source === "numbers" && target === "merge";
      const color = flagged ? "#b84939" : "#849cb0";
      return {id: source + target, source, target, type: "smoothstep",
        markerEnd: {type: MarkerType.ArrowClosed, color},
        style: {stroke: color, strokeWidth: flagged ? 3 : 1.5},
        label: flagged ? "범위 충돌" : undefined};
    });
  return <div className="review-flow">
      <ReactFlow nodes={graphNodes} edges={graphEdges} fitView fitViewOptions={{padding: 0.14}}
        nodesDraggable={false} nodesConnectable={false} zoomOnScroll={false} preventScrolling={false}
        panOnDrag={false} zoomOnDoubleClick={false} elementsSelectable={false}>
        <Background gap={13} color="#d0dae4" />
      </ReactFlow>
    </div>;
}
