import { useEffect, useRef, useState } from "react";

interface ManifestNode {
  node_id: string;
  node_type: string;
  title: string;
  slug: string;
  canonical_path?: string | null;
}

interface ManifestResponse {
  manifest: {
    nodes: ManifestNode[];
  };
}

const CODE_LABELS: Record<string, string> = {
  "IN_CEN_1872_09": "ICA, 1872",
  "IN_CEN_1872_09:PRELIM": "Preliminary",
  "IN_CEN_1872_09:CH2": "Chapter II",
  "IN_CEN_1872_09:S2": "Section 2",
  "IN_CEN_1872_09:S11": "Section 11",
  "IN_CEN_1872_09:S25": "Section 25",
  "IN_CEN_1872_09:S2:CL_D": "Section 2(d)",
  "CASE_1903_PC_MOHORI_BIBEE": "Mohori Bibee (1903)",
};

function pathFor(node: ManifestNode): string {
  if (node.canonical_path) return node.canonical_path;
  if (node.node_type === "INSTRUMENT") return `/acts/${node.slug}`;
  if (node.node_type === "CASE") return `/cases/${node.slug}`;
  if (node.node_type === "SUB_CLAUSE") {
    return `/acts/indian-contract-act-1872/indian-contract-act-1872-section-2/${node.slug}`;
  }
  return `/acts/indian-contract-act-1872/${node.slug}`;
}

export default function DirectoryModal() {
  const [open, setOpen] = useState(false);
  const [tab, setTab] = useState<"sections" | "cases">("sections");
  const [nodes, setNodes] = useState<ManifestNode[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);
  const previousFocus = useRef<HTMLElement | null>(null);

  useEffect(() => {
    if (!open) return undefined;
    previousFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const timer = window.setTimeout(() => closeButtonRef.current?.focus(), 0);
    if (nodes !== null) return () => window.clearTimeout(timer);
    let cancelled = false;
    (async () => {
      try {
        const res = await fetch("/api/acts/IN_CEN_1872_09/manifest");
        if (!res.ok) throw new Error("manifest unavailable");
        const data = (await res.json()) as ManifestResponse;
        if (!cancelled) {
          setNodes(data.manifest.nodes ?? []);
          setError(null);
        }
      } catch {
        if (!cancelled) {
          setError("Directory is unavailable.");
          setNodes([]);
        }
      }
    })();
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [open, nodes]);

  useEffect(() => {
    if (open) return undefined;
    if (previousFocus.current) {
      previousFocus.current.focus();
      previousFocus.current = null;
    }
    return undefined;
  }, [open]);

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape" && open) setOpen(false);
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open]);

  const byId = new Map((nodes ?? []).map((node) => [node.node_id, node]));
  const instrument = byId.get("IN_CEN_1872_09");
  const preliminary = ["IN_CEN_1872_09:PRELIM", "IN_CEN_1872_09:S2", "IN_CEN_1872_09:S2:CL_D"]
    .map((id) => byId.get(id))
    .filter((node): node is ManifestNode => Boolean(node));
  const chapterTwo = ["IN_CEN_1872_09:CH2", "IN_CEN_1872_09:S11", "IN_CEN_1872_09:S25"]
    .map((id) => byId.get(id))
    .filter((node): node is ManifestNode => Boolean(node));
  const cases = (nodes ?? []).filter((node) => node.node_type === "CASE");

  function renderNodeList(items: ManifestNode[]) {
    return (
      <ul className="space-y-1">
        {items.map((node) => (
          <li key={node.node_id}>
            <a
              href={pathFor(node)}
              onClick={() => setOpen(false)}
              className="flex items-center justify-between gap-3 rounded-lg border border-transparent px-3 py-2 hover:border-[#C9A96E]/40 hover:bg-[#C9A96E]/10"
            >
              <span className="min-w-0">
                <span className="block text-xs text-[#C9A96E]">{CODE_LABELS[node.node_id] ?? node.node_type}</span>
                <span className="block truncate text-sm text-[#F5F0E8]">{node.title}</span>
              </span>
            </a>
          </li>
        ))}
      </ul>
    );
  }

  return (
    <>
      <button
        type="button"
        className="rp-btn"
        onClick={() => setOpen(true)}
        aria-haspopup="dialog"
      >
        Directory
      </button>
      {open ? (
        <div
          className="modal-backdrop"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) setOpen(false);
          }}
        >
          <div
            className="modal-card"
            role="dialog"
            aria-modal="true"
            aria-label="LexGraph India directory"
            data-testid="directory-modal"
          >
            <div className="flex items-center justify-between gap-3 border-b border-[#C9A96E]/20 pb-3">
              <h2 className="text-lg font-semibold text-[#F5F0E8]">Directory</h2>
              <button
                ref={closeButtonRef}
                type="button"
                className="rp-btn"
                onClick={() => setOpen(false)}
                aria-label="Close directory"
              >
                Close
              </button>
            </div>

            <div role="tablist" aria-label="Directory sections" className="mt-3 flex gap-2">
              <button
                type="button"
                role="tab"
                aria-selected={tab === "sections"}
                className={`rp-btn ${tab === "sections" ? "active" : ""}`}
                onClick={() => setTab("sections")}
              >
                Sections
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={tab === "cases"}
                className={`rp-btn ${tab === "cases" ? "active" : ""}`}
                onClick={() => setTab("cases")}
              >
                Landmark Cases
              </button>
            </div>

            <div className="mt-4">
              {error ? (
                <p className="text-sm text-[#EF4444]">{error}</p>
              ) : nodes === null ? (
                <p className="text-sm text-[#F5F0E8]/60">Loading directory…</p>
              ) : tab === "sections" ? (
                <div role="tabpanel" aria-label="Sections" className="space-y-5">
                  <a
                    href={instrument ? pathFor(instrument) : "/acts/indian-contract-act-1872"}
                    onClick={() => setOpen(false)}
                    className="block rounded-xl border border-[#C9A96E]/60 bg-[#C9A96E]/10 px-4 py-4 hover:bg-[#C9A96E]/20"
                    data-testid="directory-instrument-card"
                  >
                    <span className="block text-[11px] uppercase tracking-widest text-[#C9A96E]">Act</span>
                    <span className="mt-1 block text-base font-semibold text-[#F5F0E8]">
                      ICA, 1872 · Basic History &amp; Section 1
                    </span>
                    <span className="mt-1 block text-sm text-[#F5F0E8]/70">
                      {instrument?.title ?? "The Indian Contract Act, 1872"}
                    </span>
                  </a>
                  <section>
                    <h3 className="mb-2 text-[11px] uppercase tracking-widest text-[#C9A96E]">Preliminary</h3>
                    {renderNodeList(preliminary)}
                  </section>
                  <section>
                    <h3 className="mb-2 text-[11px] uppercase tracking-widest text-[#C9A96E]">Chapter II</h3>
                    {renderNodeList(chapterTwo)}
                  </section>
                </div>
              ) : (
                <div role="tabpanel" aria-label="Landmark Cases" className="space-y-2">
                  {cases.length === 0 ? (
                    <p className="text-sm text-[#F5F0E8]/60">No landmark cases in this release.</p>
                  ) : (
                    cases.map((node) => (
                      <a
                        key={node.node_id}
                        href={pathFor(node)}
                        onClick={() => setOpen(false)}
                        className="block rounded-xl border border-[#C9A96E]/30 bg-[#141B2D] px-4 py-3 hover:border-[#C9A96E]"
                      >
                        <span className="block text-sm font-semibold text-[#F5F0E8]">{node.title}</span>
                        <span className="mt-1 block text-xs text-[#F5F0E8]/60">(1903) 30 IA 114</span>
                      </a>
                    ))
                  )}
                </div>
              )}
            </div>
          </div>
        </div>
      ) : null}
    </>
  );
}
