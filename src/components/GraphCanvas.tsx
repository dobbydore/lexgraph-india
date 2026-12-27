import { useEffect, useMemo, useRef, useState } from "react";
import type { Core } from "cytoscape";
import type { GraphEdgeData, GraphNodeData, PublicGraphData } from "../lib/graph";
import { safeElementId } from "../lib/graph";

const MAX_VISIBLE_NODES = 60;

interface GraphCanvasProps {
  initialGraph: PublicGraphData;
  selectedNodeId: string;
  onSelectNode: (nodeId: string) => void;
  onOpenReader?: (nodeId: string, triggerId?: string) => void;
}

interface EgoGraphState {
  center: string;
  nodes: GraphNodeData[];
  edges: GraphEdgeData[];
  truncated?: boolean;
  paged_out?: number;
}

function applyNodeCap(
  nodes: GraphNodeData[],
  edges: GraphEdgeData[],
  centerId: string,
  subclauseParentId: string | null
): { nodes: GraphNodeData[]; edges: GraphEdgeData[]; pagedOut: number } {
  if (nodes.length <= MAX_VISIBLE_NODES) {
    return { nodes, edges, pagedOut: 0 };
  }
  const center = nodes.find((node) => node.node_id === centerId) ?? nodes[0];
  const bloomRank = (node: GraphNodeData) =>
    subclauseParentId && node.node_type === "SUB_CLAUSE" && node.parent_id === subclauseParentId ? 0 : 1;
  const rest = nodes
    .filter((node) => node.node_id !== center.node_id)
    .sort(
      (a, b) =>
        bloomRank(a) - bloomRank(b) ||
        (b.authority_score ?? 0) - (a.authority_score ?? 0) ||
        (a.node_id < b.node_id ? -1 : a.node_id > b.node_id ? 1 : 0)
    );
  const kept = [center, ...rest.slice(0, MAX_VISIBLE_NODES - 1)];
  const keptIds = new Set(kept.map((node) => node.node_id));
  return {
    nodes: kept,
    edges: edges.filter((edge) => keptIds.has(edge.source_id) && keptIds.has(edge.target_id)),
    pagedOut: nodes.length - kept.length,
  };
}

export default function GraphCanvas({
  initialGraph,
  selectedNodeId,
  onSelectNode,
  onOpenReader,
}: GraphCanvasProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const cyRef = useRef<Core | null>(null);
  const [showSubclauses, setShowSubclauses] = useState(false);
  const [egoData, setEgoData] = useState<EgoGraphState | null>(null);
  const [egoLoading, setEgoLoading] = useState(false);
  const [egoError, setEgoError] = useState<string | null>(null);
  const egoRequest = useRef<AbortController | null>(null);

  const initialById = useMemo(
    () => new Map(initialGraph.nodes.map((node) => [node.node_id, node])),
    [initialGraph.nodes]
  );

  const selectRef = useRef(onSelectNode);
  const enterEgoRef = useRef<(nodeId: string) => void>(() => {});
  selectRef.current = onSelectNode;

  const graphNodes = egoData?.nodes ?? initialGraph.nodes;
  const graphEdges = egoData?.edges ?? initialGraph.edges;
  const selectedNode = initialById.get(selectedNodeId);
  const subclauseParentId = showSubclauses
    ? selectedNode?.node_type === "SUB_CLAUSE" ? selectedNode.parent_id
      : selectedNode?.has_subclauses ? selectedNode.node_id : null
    : null;
  // In the overview, bloom the selected provision's children (or siblings of
  // a selected child). The root overview can show children from any provision.
  const visibleNodes = useMemo(() => egoData ? graphNodes : graphNodes.filter((node) =>
    node.node_type !== "SUB_CLAUSE" || node.node_id === selectedNodeId ||
    (showSubclauses && (!subclauseParentId || node.parent_id === subclauseParentId))
  ), [egoData, graphNodes, selectedNodeId, showSubclauses, subclauseParentId]);

  const visibleEdges = useMemo(() => {
    const ids = new Set(visibleNodes.map((node) => node.node_id));
    return graphEdges.filter((edge) => {
      if (!ids.has(edge.source_id) || !ids.has(edge.target_id)) return false;
      if (!egoData && !showSubclauses && edge.rel_type === "SUB_CLAUSE" && edge.source_id !== selectedNodeId) return false;
      return true;
    });
  }, [egoData, graphEdges, selectedNodeId, showSubclauses, visibleNodes]);

  const centerId = egoData?.center ?? (initialById.has(selectedNodeId) ? selectedNodeId : "IN_CEN_1872_09");
  const capped = useMemo(
    () => applyNodeCap(visibleNodes, visibleEdges, centerId, egoData ? null : subclauseParentId),
    [visibleNodes, visibleEdges, centerId, egoData, subclauseParentId]
  );
  const pagedOut = egoData?.paged_out ?? capped.pagedOut;
  useEffect(() => () => egoRequest.current?.abort(), []);

  useEffect(() => {
    let disposed = false;
    let cy: Core | null = null;

    async function init() {
      if (!containerRef.current) return;
      const cytoscapeModule = await import("cytoscape");
      if (disposed || !containerRef.current) return;
      const cytoscape = cytoscapeModule.default;

      const compoundIds = new Set(
        capped.edges.filter((edge) => edge.rel_type === "SUB_CLAUSE").map((edge) => edge.target_id)
      );
      const edgeId = (edge: GraphEdgeData) =>
        `${edge.source_id}__${edge.rel_type}__${edge.target_id}`;

      const elements = [
        ...capped.nodes.map((node) => {
          const compound = node.has_subclauses || compoundIds.has(node.node_id);
          const classes = [
            node.node_type === "SUB_CLAUSE" ? "subclause" : "",
            node.node_type === "CASE" ? "case-node" : "",
            compound ? "compound" : "",
            node.node_id === selectedNodeId ? "selected" : "",
          ]
            .filter(Boolean)
            .join(" ");
          return {
            data: {
              id: node.node_id,
              label: `${node.code_label}${compound ? " +" : ""}`,
              title: node.title,
              nodeType: node.node_type,
            },
            classes,
          };
        }),
        ...capped.edges.map((edge) => ({
          data: {
            id: edgeId(edge),
            source: edge.source_id,
            target: edge.target_id,
            relType: edge.rel_type,
            label: edge.label ?? edge.rel_type,
          },
          classes: edge.rel_type === "SUB_CLAUSE" ? "subclause-edge" : "",
        })),
      ];

      cy = cytoscape({
        container: containerRef.current,
        elements,
        style: [
          {
            selector: "node",
            style: {
              "background-color": "#1A2135",
              "border-color": "#C9A96E",
              "border-width": 1.5,
              color: "#F5F0E8",
              label: "data(label)",
              "font-size": 10,
              "text-wrap": "wrap",
              "text-max-width": "84px",
              "text-valign": "center",
              "text-halign": "center",
              width: 66,
              height: 66,
            },
          },
          {
            selector: "node.compound",
            style: {
              "border-style": "dashed",
              "border-width": 3,
              "border-color": "#C9A96E",
              "background-color": "#1A2135",
            },
          },
          {
            selector: "node.subclause",
            style: {
              "background-color": "#A78BFA",
              color: "#111624",
              "border-color": "#A78BFA",
            },
          },
          {
            selector: "node.case-node",
            style: {
              "background-color": "#F59E0B",
              color: "#111624",
              "border-color": "#F59E0B",
            },
          },
          {
            selector: "node.selected",
            style: {
              "border-width": 4,
              "border-color": "#C9A96E",
            },
          },
          {
            selector: "edge",
            style: {
              "line-color": "rgba(201,169,110,0.55)",
              "target-arrow-color": "rgba(201,169,110,0.7)",
              "target-arrow-shape": "triangle",
              "curve-style": "bezier",
              width: 1.5,
            },
          },
          {
            selector: "edge.subclause-edge",
            style: {
              "line-style": "dashed",
              "line-color": "#A78BFA",
              "target-arrow-color": "#A78BFA",
            },
          },
        ],
        layout: {
          name: "breadthfirst",
          roots: capped.nodes.some((node) => node.node_id === centerId) ? [centerId] : undefined,
          directed: false,
          padding: 32,
          spacingFactor: 1.25,
          animate: false,
        } as never,
        wheelSensitivity: 0.2,
      });

      cy.on("tap", "node", (event) => {
        const nodeId = event.target.id() as string;
        selectRef.current(nodeId);
      });
      cy.on("dbltap", "node", (event) => {
        const nodeId = event.target.id() as string;
        selectRef.current(nodeId);
        enterEgoRef.current(nodeId);
      });
      cyRef.current = cy;
    }

    init().catch(() => {
      setEgoError("Graph could not be rendered.");
    });

    return () => {
      disposed = true;
      if (cy) {
        cy.destroy();
      }
      cyRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [capped.nodes, capped.edges, centerId]);

  useEffect(() => {
    const cy = cyRef.current;
    if (!cy) return;
    cy.nodes().forEach((node) => {
      node.toggleClass("selected", node.id() === selectedNodeId);
    });
  }, [selectedNodeId]);

  async function enterEgoFocus(nodeId: string, expand = showSubclauses) {
    egoRequest.current?.abort();
    const request = new AbortController();
    egoRequest.current = request;
    setEgoLoading(true);
    setEgoError(null);
    try {
      const response = await fetch(
        `/api/graph/ego/${encodeURIComponent(nodeId)}?limit=${MAX_VISIBLE_NODES}&expandSubclauses=${expand ? 1 : 0}`,
        { signal: request.signal }
      );
      if (!response.ok) throw new Error("ego failed");
      const data = (await response.json()) as {
        center: string;
        nodes: Array<Omit<GraphNodeData, "instrument_id" | "parent_id" | "canonical_path" | "has_subclauses">>;
        edges: GraphEdgeData[];
        truncated?: boolean;
        paged_out?: number;
      };
      if (request.signal.aborted) return;
      setEgoData({
        center: data.center,
        nodes: data.nodes.map((node) => {
          const known = initialById.get(node.node_id);
          return {
            ...node,
            parent_id: known?.parent_id ?? null,
            instrument_id: known?.instrument_id ?? "IN_CEN_1872_09",
            canonical_path: known?.canonical_path ?? `/acts/${node.slug}`,
            has_subclauses: known?.has_subclauses ?? false,
          };
        }),
        edges: data.edges,
        truncated: Boolean(data.truncated),
        paged_out: data.paged_out,
      });
      setShowSubclauses(expand);
    } catch {
      if (!request.signal.aborted) setEgoError("Ego focus could not be loaded.");
    } finally {
      if (!request.signal.aborted) setEgoLoading(false);
    }
  }
  enterEgoRef.current = enterEgoFocus;

  function exitEgoFocus() {
    egoRequest.current?.abort();
    setEgoLoading(false);
    setEgoData(null);
    setEgoError(null);
  }

  const orderedNodes = [...capped.nodes].sort(
    (a, b) => (a.authority_score ?? 0) - (b.authority_score ?? 0) || a.node_id.localeCompare(b.node_id)
  );
  const compoundIds = new Set(
    capped.edges.filter((edge) => edge.rel_type === "SUB_CLAUSE").map((edge) => edge.target_id)
  );
  const hasSubclauseNodes = initialGraph.nodes.some((node) => node.node_type === "SUB_CLAUSE");

  return (
    <section className="graph-shell flex min-w-0 flex-col" aria-label="Pilot graph">
      <div className="flex flex-wrap items-center gap-2 border-b border-[#C9A96E]/15 p-3">
        <span id="graph-counter" data-testid="graph-counter" className="text-xs text-[#C9A96E]">
          {capped.nodes.length} nodes · {capped.edges.length} edges
          {pagedOut > 0 ? ` · ${pagedOut} paged out` : ""}
        </span>
        {hasSubclauseNodes ? (
          <button
            type="button"
            id="expand-subclauses"
            className="rp-btn"
            aria-pressed={showSubclauses}
            disabled={egoLoading}
            onClick={() => egoData ? enterEgoFocus(egoData.center, !showSubclauses) : setShowSubclauses((value) => !value)}
          >
            {showSubclauses ? "Collapse Sub-Clauses on Graph" : "Expand Sub-Clauses on Graph"}
          </button>
        ) : null}
        {egoData ? (
          <span
            id="ego-mode-indicator"
            className="inline-flex flex-wrap items-center gap-2 rounded-full border border-[#C9A96E]/40 px-2 py-1 text-[11px] text-[#C9A96E]"
          >
            Ego Focus Mode: {egoData.center}
            <button type="button" className="rp-btn" onClick={exitEgoFocus}>
              Exit Ego Focus
            </button>
          </span>
        ) : null}
        {egoLoading ? <span className="text-xs text-[#F5F0E8]/55">Loading ego focus…</span> : null}
        <button
          type="button"
          id="open-active-node"
          className="rp-btn md:hidden"
          onClick={() => onOpenReader?.(selectedNodeId, "open-active-node")}
        >
          Open active node
        </button>
      </div>
      {egoError ? <p className="px-3 py-2 text-xs text-[#EF4444]">{egoError}</p> : null}
      {pagedOut > 0 || egoData?.truncated ? (
        <p
          id="graph-paged-indicator"
          className="border-b border-[#C9A96E]/15 px-3 py-2 text-xs text-[#F59E0B]"
        >
          {pagedOut > 0
            ? `${pagedOut} nodes paged out (60-node cap)`
            : "Additional neighbors paged out (60-node cap)"}
        </p>
      ) : null}
      <div
        ref={containerRef}
        id="graph-canvas"
        data-testid="graph-canvas"
        role="img"
        aria-label="Knowledge graph of the Indian Contract Act, 1872 pilot nodes"
      />
      <div className="border-t border-[#C9A96E]/15 p-3">
        <h3 className="mb-2 text-[11px] uppercase tracking-widest text-[#C9A96E]">
          Nodes (keyboard accessible)
        </h3>
        <ul id="graph-node-list" data-testid="graph-node-list" className="flex flex-wrap gap-2">
          {orderedNodes.map((node) => {
            const compound = node.has_subclauses || compoundIds.has(node.node_id);
            const elementId = `node-list-${safeElementId(node.node_id)}`;
            return (
              <li key={node.node_id}>
                <button
                  type="button"
                  id={elementId}
                  data-node-id={node.node_id}
                  data-node-type={node.node_type}
                  data-parent-id={node.parent_id ?? ""}
                  data-testid="node-list-item"
                  className={`rp-btn text-left ${node.node_id === selectedNodeId ? "active" : ""} ${
                    node.node_type === "SUB_CLAUSE" ? "subclause-node" : ""
                  }`}
                  onClick={() => {
                    onOpenReader?.(node.node_id, elementId);
                    if (!onOpenReader) onSelectNode(node.node_id);
                  }}
                  onDoubleClick={() => {
                    onSelectNode(node.node_id);
                    enterEgoFocus(node.node_id);
                  }}
                >
                  {node.code_label}
                  {compound ? " +" : ""} — {node.title}
                </button>
              </li>
            );
          })}
        </ul>
      </div>
    </section>
  );
}
