import { useEffect, useRef, useState } from "react";
import BareActBox from "./BareActBox";
import CaseMetadataGrid from "./CaseMetadataGrid";
import DropBox from "./DropBox";

interface BreadcrumbItem {
  node_id: string;
  title: string;
  code_label?: string;
  canonical_path?: string;
}

interface ConnectedNodeItem {
  node_id: string;
  title: string;
  code_label?: string;
  rel_type?: string;
  canonical_path?: string;
}

interface SiblingItem {
  node_id: string;
  code_label?: string;
  title?: string;
  canonical_path?: string;
}

interface NodeResponse {
  release_id: string;
  data: Record<string, unknown>;
  meta: {
    node_id: string;
    revision_id: string;
    r2_key: string;
    source_hash: string;
    editorial_review_state: string;
  };
}

interface ReadingPanelProps {
  selectedNodeId: string;
  onSelectNode: (nodeId: string) => void;
}

const CASE_DROPBOXES: Array<{ key: string; title: string }> = [
  { key: "factsInSummary", title: "Facts in Summary" },
  { key: "legalIssuesDiscussed", title: "Legal Issues Discussed" },
  { key: "judgment", title: "Judgment" },
  { key: "keyLegalTakeaways", title: "Key Legal Takeaways" },
  { key: "connectedNodes", title: "Connected Nodes" },
];

function clampWidth(value: number): number {
  if (typeof window === "undefined") return 460;
  return Math.min(Math.max(value, 300), Math.round(window.innerWidth * 0.82));
}

function listFrom(value: unknown): string[] {
  if (Array.isArray(value)) {
    return value.map((item) => {
      if (typeof item === "string") return item;
      if (item && typeof item === "object") {
        const record = item as Record<string, unknown>;
        const label = typeof record.label === "string" ? record.label : "";
        const text = typeof record.text === "string" ? record.text : "";
        if (label && text) return `${label} — ${text}`;
        if (text) return text;
        return JSON.stringify(record);
      }
      return String(item);
    });
  }
  if (typeof value === "string") return [value];
  return [];
}

export default function ReadingPanel({ selectedNodeId, onSelectNode }: ReadingPanelProps) {
  const panelRef = useRef<HTMLElement>(null);
  const [node, setNode] = useState<NodeResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [width, setWidth] = useState(460);
  const [dragging, setDragging] = useState(false);
  const [isExpanded, setIsExpanded] = useState(false);
  const widthRef = useRef(460);
  const dragRef = useRef<{ startX: number; startWidth: number } | null>(null);
  widthRef.current = width;

  function persistWidth(value: number) {
    try {
      window.localStorage.setItem("lexgraph:rp-width", String(Math.round(value)));
    } catch {
      // storage may be unavailable
    }
  }

  function applyWidth(value: number, persist: boolean) {
    const next = clampWidth(value);
    setWidth(next);
    widthRef.current = next;
    if (typeof window !== "undefined") {
      setIsExpanded(next > Math.max(480, window.innerWidth * 0.5));
    }
    if (persist) persistWidth(next);
  }

  useEffect(() => {
    try {
      const stored = window.localStorage.getItem("lexgraph:rp-width");
      if (stored) {
        const parsed = Number(stored);
        if (Number.isFinite(parsed) && parsed >= 300) {
          applyWidth(parsed, false);
        }
      }
    } catch {
      // ignore storage failures
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    fetch(`/api/node/${encodeURIComponent(selectedNodeId)}`)
      .then(async (response) => {
        if (!response.ok) throw new Error("node request failed");
        return (await response.json()) as NodeResponse;
      })
      .then((data) => {
        if (cancelled) return;
        setNode(data);
        setLoading(false);
      })
      .catch(() => {
        if (cancelled) return;
        setError("Could not load this node.");
        setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedNodeId]);

  useEffect(() => {
    if (!dragging) return undefined;
    document.body.classList.add("rp-dragging");
    const handleMove = (event: MouseEvent | TouchEvent) => {
      const drag = dragRef.current;
      if (!drag) return;
      const clientX = "touches" in event ? event.touches[0]?.clientX : event.clientX;
      if (clientX === undefined) return;
      if ("touches" in event && event.cancelable) event.preventDefault();
      applyWidth(drag.startWidth + (drag.startX - clientX), false);
    };
    const handleUp = () => {
      persistWidth(widthRef.current);
      setDragging(false);
      dragRef.current = null;
    };
    window.addEventListener("mousemove", handleMove);
    window.addEventListener("mouseup", handleUp);
    window.addEventListener("touchmove", handleMove, { passive: false });
    window.addEventListener("touchend", handleUp);
    window.addEventListener("touchcancel", handleUp);
    return () => {
      document.body.classList.remove("rp-dragging");
      window.removeEventListener("mousemove", handleMove);
      window.removeEventListener("mouseup", handleUp);
      window.removeEventListener("touchmove", handleMove);
      window.removeEventListener("touchend", handleUp);
      window.removeEventListener("touchcancel", handleUp);
    };
  }, [dragging]);

  function startDrag(clientX: number) {
    dragRef.current = { startX: clientX, startWidth: widthRef.current };
    setDragging(true);
  }

  function resetWidth() {
    dragRef.current = null;
    setDragging(false);
    applyWidth(460, true);
  }

  function toggleExpanded() {
    if (typeof window === "undefined") return;
    if (isExpanded) {
      applyWidth(460, true);
    } else {
      applyWidth(Math.round(window.innerWidth * 0.65), true);
    }
  }

  function setAllDropboxes(open: boolean) {
    panelRef.current?.querySelectorAll<HTMLDetailsElement>("details.rp-dropbox").forEach((details) => {
      details.open = open;
    });
  }

  const data = node?.data ?? {};
  const content = data as Record<string, unknown>;
  const editorial = (content.editorial ?? {}) as { simpleLanguage?: unknown };
  const breadcrumbs = (Array.isArray(content.breadcrumbs) ? content.breadcrumbs : []) as BreadcrumbItem[];
  const connectedNodes = (
    Array.isArray(content.connectedNodes) ? content.connectedNodes : []
  ) as ConnectedNodeItem[];
  const nodeType = typeof content.node_type === "string" ? content.node_type : "";
  const title = typeof content.title === "string" ? content.title : selectedNodeId;
  const codeLabel = typeof content.code_label === "string" ? content.code_label : "";
  const provenance = (content.provenance ?? {}) as Record<string, unknown>;
  const bareAct = typeof content.bareAct === "string" ? content.bareAct : "";
  const metadataGrid = (content.metadataGrid ?? null) as
    | {
        citation?: string | null;
        neutralCitation?: string | null;
        court?: string | null;
        year?: number | string | null;
        bench?: string[] | string | null;
        status?: string | null;
      }
    | null;
  const dropboxes = (content.dropboxes ?? {}) as Record<string, unknown>;
  const prevSibling =
    content.prevSibling && typeof content.prevSibling === "object"
      ? (content.prevSibling as SiblingItem)
      : null;
  const nextSibling =
    content.nextSibling && typeof content.nextSibling === "object"
      ? (content.nextSibling as SiblingItem)
      : null;
  const parentCrumb = breadcrumbs.length >= 2 ? breadcrumbs[breadcrumbs.length - 2] : null;

  function renderConnectedList(items: ConnectedNodeItem[]) {
    return (
      <ul className="space-y-1">
        {items.map((item) => (
          <li key={`${item.node_id}-${item.rel_type ?? ""}`}>
            <a
              href={item.canonical_path ?? "#"}
              onClick={(event) => {
                event.preventDefault();
                onSelectNode(item.node_id);
              }}
              className="text-[#C9A96E] underline decoration-[#C9A96E]/50 underline-offset-2"
            >
              {item.code_label ? `${item.code_label} — ` : ""}
              {item.title}
              {item.rel_type ? <span className="ml-2 text-[10px] uppercase text-[#F5F0E8]/45">{item.rel_type}</span> : null}
            </a>
          </li>
        ))}
      </ul>
    );
  }

  const sectionOneStart = bareAct.indexOf("1. Short title");
  const sectionOne = sectionOneStart >= 0 ? bareAct.slice(sectionOneStart) : bareAct;

  return (
    <aside
      id="reading-panel"
      ref={panelRef}
      style={{ width: `${width}px` }}
      className="min-w-0 p-4"
      aria-label="Reading panel"
    >
      <div
        id="rp-resizer"
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize reading panel"
        className={dragging ? "dragging" : ""}
        onMouseDown={(event) => {
          event.preventDefault();
          startDrag(event.clientX);
        }}
        onTouchStart={(event) => {
          const touch = event.touches[0];
          if (touch) startDrag(touch.clientX);
        }}
        onDoubleClick={resetWidth}
      />

      <div className="mb-3 flex flex-wrap items-center gap-2">
        <button type="button" className="rp-btn" data-rp-action="expand" onClick={() => setAllDropboxes(true)}>
          Expand All
        </button>
        <button type="button" className="rp-btn" data-rp-action="collapse" onClick={() => setAllDropboxes(false)}>
          Collapse All
        </button>
        <button
          type="button"
          id="rp-width-toggle"
          className="rp-btn ml-auto"
          aria-label={isExpanded ? "Default width (460px)" : "Expanded width (65vw)"}
          title={isExpanded ? "Default width (460px)" : "Expanded width (65vw)"}
          onClick={toggleExpanded}
        >
          {isExpanded ? "⇔" : "⇥"}
        </button>
      </div>

      {loading ? (
        <p className="text-sm text-[#F5F0E8]/60">Loading node…</p>
      ) : error ? (
        <p className="text-sm text-[#EF4444]">{error}</p>
      ) : node ? (
        <>
          <header className="pinned-headers">
            {breadcrumbs.length > 0 ? (
              <nav aria-label="Breadcrumb" className="breadcrumbs mb-2">
                {breadcrumbs.map((crumb, index) => (
                  <span key={crumb.node_id} className="inline-flex items-center gap-1">
                    {index > 0 ? <span aria-hidden="true">›</span> : null}
                    <a
                      href={crumb.canonical_path ?? "#"}
                      onClick={(event) => {
                        event.preventDefault();
                        onSelectNode(crumb.node_id);
                      }}
                    >
                      {crumb.node_id === "IN_CEN_1872_09"
                        ? "ICA, 1872"
                        : crumb.node_id === "IN_CEN_1872_09:S2"
                          ? "Section 2"
                          : crumb.node_id.endsWith(":CL_D")
                            ? "2(d)"
                            : crumb.code_label || crumb.title}
                    </a>
                  </span>
                ))}
              </nav>
            ) : null}

            {parentCrumb ? (
              <a
                href={parentCrumb.canonical_path ?? "#"}
                className="rp-btn mb-2 inline-flex"
                onClick={(event) => {
                  event.preventDefault();
                  onSelectNode(parentCrumb.node_id);
                }}
              >
                ← Back
              </a>
            ) : null}

            <p className="text-[11px] uppercase tracking-widest text-[#C9A96E]">{codeLabel}</p>
            <h2 className="mt-1 text-xl font-semibold text-[#F5F0E8]">{title}</h2>
            {typeof content.citation === "string" && content.citation ? (
              <p className="mt-1 text-sm text-[#C9A96E]" data-testid="case-primary-citation">
                {content.citation}
              </p>
            ) : null}
            {provenance.source_authority ? (
              <p className="mt-2">
                <span className="provenance-badge">
                  {String(provenance.source_authority)} · {String(provenance.provenance ?? "VERIFIED")}
                  {provenance.page_or_para ? ` · ${String(provenance.page_or_para)}` : ""}
                </span>
              </p>
            ) : null}
            {nodeType === "CASE" && metadataGrid ? <CaseMetadataGrid metadata={metadataGrid} /> : null}
          </header>

          {prevSibling || nextSibling ? (
            <nav
              aria-label="Sibling navigation"
              data-testid="sibling-navigation"
              className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[#A78BFA]/25 bg-[#141B2D] px-3 py-2 text-xs"
            >
              {prevSibling ? (
                <a
                  href={prevSibling.canonical_path ?? "#"}
                  data-testid="previous-sibling"
                  className="text-[#A78BFA] underline decoration-[#A78BFA]/50 underline-offset-2"
                  onClick={(event) => {
                    event.preventDefault();
                    onSelectNode(prevSibling.node_id);
                  }}
                >
                  ← Previous{prevSibling.code_label ? `: ${prevSibling.code_label}` : ""}
                </a>
              ) : (
                <span className="text-[#F5F0E8]/35">← Previous</span>
              )}
              {nextSibling ? (
                <a
                  href={nextSibling.canonical_path ?? "#"}
                  data-testid="next-sibling"
                  className="text-[#A78BFA] underline decoration-[#A78BFA]/50 underline-offset-2"
                  onClick={(event) => {
                    event.preventDefault();
                    onSelectNode(nextSibling.node_id);
                  }}
                >
                  Next{nextSibling.code_label ? `: ${nextSibling.code_label}` : ""} →
                </a>
              ) : (
                <span className="text-[#F5F0E8]/35">Next →</span>
              )}
            </nav>
          ) : null}

          <div className="rp-dropboxes mt-4">
            {bareAct ? (
              <DropBox title="Bare Act" count={1}>
                <BareActBox text={bareAct} />
              </DropBox>
            ) : null}

            {Array.isArray(content.basicLegislativeHistory) ? (
              <DropBox title="Basic Legislative History" count={content.basicLegislativeHistory.length}>
                <ul className="space-y-1 text-sm text-[#F5F0E8]/85">
                  {(content.basicLegislativeHistory as unknown[]).map((item, index) => (
                    <li key={index}>{String(item)}</li>
                  ))}
                </ul>
              </DropBox>
            ) : null}

            {nodeType === "INSTRUMENT" && bareAct ? (
              <DropBox title="Section 1" count={1}>
                <div className="bare-act text-sm">{sectionOne}</div>
              </DropBox>
            ) : null}

            {editorial.simpleLanguage && nodeType !== "CASE" ? (
              <DropBox title="Simple Language" count={listFrom(editorial.simpleLanguage).length}>
                <ul className="space-y-2 text-sm text-[#F5F0E8]/85">
                  {listFrom(editorial.simpleLanguage).map((item, index) => (
                    <li key={index}>{item}</li>
                  ))}
                </ul>
              </DropBox>
            ) : null}

            {Array.isArray(content.explanations) ? (
              <DropBox title="Explanations" count={content.explanations.length}>
                <ul className="space-y-2 text-sm text-[#F5F0E8]/85">
                  {(content.explanations as Array<{ label?: string; text?: string }>).map((item, index) => (
                    <li key={index}>
                      <strong className="text-[#C9A96E]">{item.label}</strong> — {item.text}
                    </li>
                  ))}
                </ul>
              </DropBox>
            ) : null}

            {Array.isArray(content.illustrations) ? (
              <DropBox title="Illustrations" count={content.illustrations.length}>
                <ul className="space-y-2 text-sm text-[#F5F0E8]/85">
                  {(content.illustrations as Array<{ label?: string; text?: string }>).map((item, index) => (
                    <li key={index}>
                      <strong className="text-[#C9A96E]">{item.label}</strong> {item.text}
                    </li>
                  ))}
                </ul>
              </DropBox>
            ) : null}

            {nodeType === "CASE"
              ? CASE_DROPBOXES.map(({ key, title: boxTitle }) => {
                  const value = dropboxes[key];
                  if (key === "connectedNodes") {
                    return (
                      <DropBox key={key} title={boxTitle} count={connectedNodes.length}>
                        {renderConnectedList(connectedNodes)}
                      </DropBox>
                    );
                  }
                  const items = listFrom(value);
                  return (
                    <DropBox key={key} title={boxTitle} count={items.length}>
                      <ul className="space-y-2 text-sm text-[#F5F0E8]/85">
                        {items.map((item, index) => (
                          <li key={index}>{item}</li>
                        ))}
                      </ul>
                    </DropBox>
                  );
                })
              : connectedNodes.length > 0 && nodeType !== "INSTRUMENT" ? (
                  <DropBox title="Connected Nodes" count={connectedNodes.length}>
                    {renderConnectedList(connectedNodes)}
                  </DropBox>
                ) : null}

            {nodeType === "INSTRUMENT" && connectedNodes.length > 0 ? (
              <DropBox title="Connected Nodes" count={connectedNodes.length}>
                {renderConnectedList(connectedNodes)}
              </DropBox>
            ) : null}
          </div>
        </>
      ) : null}
    </aside>
  );
}
