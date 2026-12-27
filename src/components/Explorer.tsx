import { useEffect, useMemo, useRef, useState } from "react";
import GraphCanvas from "./GraphCanvas";
import ReadingPanel from "./ReadingPanel";
import type { PublicGraphData } from "../lib/graph";

interface ExplorerProps {
  initialGraph: PublicGraphData;
  initialNodeId: string;
}

export default function Explorer({ initialGraph, initialNodeId }: ExplorerProps) {
  const [selectedNodeId, setSelectedNodeId] = useState(initialNodeId);
  const [mobileView, setMobileView] = useState<"graph" | "reader">("graph");
  const lastTriggerId = useRef<string | null>(null);

  const pathById = useMemo(
    () => new Map(initialGraph.nodes.map((node) => [node.node_id, node.canonical_path])),
    [initialGraph.nodes]
  );
  const pathToNodeId = useMemo(
    () => new Map(initialGraph.nodes.map((node) => [node.canonical_path, node.node_id])),
    [initialGraph.nodes]
  );

  function selectNode(nodeId: string) {
    setSelectedNodeId(nodeId);
    const path = pathById.get(nodeId);
    if (path && typeof window !== "undefined" && window.location.pathname !== path) {
      window.history.pushState({ nodeId }, "", path);
    }
  }

  function openReader(nodeId: string, triggerId?: string) {
    if (triggerId) lastTriggerId.current = triggerId;
    selectNode(nodeId);
    setMobileView("reader");
  }

  useEffect(() => {
    function onPopState() {
      const path = window.location.pathname;
      const nodeId = pathToNodeId.get(path) ?? initialNodeId;
      setSelectedNodeId(nodeId);
    }
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, [initialNodeId, pathToNodeId]);

  function showGraphView() {
    setMobileView("graph");
    window.setTimeout(() => {
      const triggerId = lastTriggerId.current;
      if (triggerId) {
        const element = document.getElementById(triggerId);
        if (element instanceof HTMLElement) element.focus();
      }
    }, 0);
  }

  return (
    <div id="pilot-explorer" className="space-y-3">
      <div
        className="flex items-center gap-2 md:hidden"
        role="tablist"
        aria-label="Graph or Reader view"
      >
        <button
          type="button"
          role="tab"
          id="mobile-graph-tab"
          aria-selected={mobileView === "graph"}
          className={`rp-btn ${mobileView === "graph" ? "active" : ""}`}
          onClick={showGraphView}
        >
          Graph
        </button>
        <button
          type="button"
          role="tab"
          id="mobile-reader-tab"
          aria-selected={mobileView === "reader"}
          className={`rp-btn ${mobileView === "reader" ? "active" : ""}`}
          onClick={() => setMobileView("reader")}
        >
          Reader
        </button>
      </div>

      <div className="flex min-w-0 flex-col gap-4 md:flex-row md:items-start">
        <div
          className={`min-w-0 md:block md:flex-1 ${mobileView === "graph" ? "block" : "hidden"}`}
          data-testid="graph-column"
        >
          <GraphCanvas
            initialGraph={initialGraph}
            selectedNodeId={selectedNodeId}
            onSelectNode={selectNode}
            onOpenReader={openReader}
          />
        </div>
        <div
          className={`w-full md:block md:w-auto ${mobileView === "reader" ? "block" : "hidden"}`}
          data-testid="reader-column"
        >
          <ReadingPanel selectedNodeId={selectedNodeId} onSelectNode={selectNode} />
        </div>
      </div>
    </div>
  );
}
