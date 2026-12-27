import { useEffect, useRef, useState } from "react";

interface SearchResult {
  node_id: string;
  slug: string;
  node_type: string;
  code_label: string;
  title: string;
  citation: string | null;
  status: string;
  canonical_path?: string | null;
}

interface SearchResponse {
  query: string;
  mode: "exact" | "fts" | "scope_required" | "empty";
  results: SearchResult[];
  message?: string;
  candidates?: string[];
}

const ACT_CANDIDATES: Record<string, { label: string; path: string }> = {
  IN_CEN_1872_09: { label: "Indian Contract Act, 1872", path: "/acts/indian-contract-act-1872" },
};

function routeForResult(result: SearchResult): string {
  if (result.canonical_path) return result.canonical_path;
  if (result.node_type === "INSTRUMENT") return `/acts/${result.slug}`;
  if (result.node_type === "CASE") return `/cases/${result.slug}`;
  return `/acts/indian-contract-act-1872/${result.slug}`;
}

export default function SearchBar() {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [response, setResponse] = useState<SearchResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const previousFocus = useRef<HTMLElement | null>(null);

  useEffect(() => {
    function openFromShortcut() {
      setOpen(true);
    }
    function onKeyDown(event: KeyboardEvent) {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setOpen(true);
      }
    }
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("lexgraph:open-search", openFromShortcut);
    const pending = Boolean((window as unknown as { __lexgraphSearchPending?: boolean }).__lexgraphSearchPending);
    if (pending) {
      (window as unknown as { __lexgraphSearchPending?: boolean }).__lexgraphSearchPending = false;
      setOpen(true);
    }
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("lexgraph:open-search", openFromShortcut);
    };
  }, []);

  useEffect(() => {
    if (open) {
      previousFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      const timer = window.setTimeout(() => inputRef.current?.focus(), 0);
      return () => window.clearTimeout(timer);
    }
    if (previousFocus.current) {
      previousFocus.current.focus();
      previousFocus.current = null;
    }
    return undefined;
  }, [open]);

  useEffect(() => {
    if (!open) return undefined;
    const trimmed = query.trim();
    if (!trimmed) {
      setResponse(null);
      setLoading(false);
      setActiveIndex(0);
      return undefined;
    }
    setLoading(true);
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      try {
        const res = await fetch(`/api/search?q=${encodeURIComponent(trimmed)}`, {
          signal: controller.signal,
        });
        if (!res.ok) throw new Error("search failed");
        const data = (await res.json()) as SearchResponse;
        setResponse(data);
        setLoading(false);
        setActiveIndex(0);
      } catch (error) {
        if (error instanceof DOMException && error.name === "AbortError") return;
        setResponse({ query: trimmed, mode: "empty", results: [], message: "Search is unavailable." });
        setLoading(false);
      }
    }, 120);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [query, open]);

  useEffect(() => {
    function onEscape(event: KeyboardEvent) {
      if (event.key === "Escape" && open) {
        setOpen(false);
      }
    }
    window.addEventListener("keydown", onEscape);
    return () => window.removeEventListener("keydown", onEscape);
  }, [open]);

  const results = response?.results ?? [];
  const scopeCandidates = response?.mode === "scope_required" ? response.candidates ?? [] : [];

  function navigate(path: string) {
    setOpen(false);
    window.location.href = path;
  }

  function onInputKeyDown(event: React.KeyboardEvent<HTMLInputElement>) {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (results.length > 0) setActiveIndex((index) => Math.min(index + 1, results.length - 1));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setActiveIndex((index) => Math.max(index - 1, 0));
    } else if (event.key === "Enter") {
      if (results.length > 0) {
        event.preventDefault();
        const result = results[Math.min(activeIndex, results.length - 1)];
        if (result) navigate(routeForResult(result));
      } else if (scopeCandidates.length > 0) {
        const candidate = scopeCandidates[0];
        const info = ACT_CANDIDATES[candidate];
        if (info) {
          event.preventDefault();
          navigate(info.path);
        }
      }
    }
  }

  return (
    <>
      <button
        type="button"
        className="rp-btn"
        aria-label="Search LexGraph India"
        aria-haspopup="dialog"
        data-search-trigger
        onClick={() => setOpen(true)}
      >
        <span aria-hidden="true">⌕</span>
        <span>Search</span>
        <kbd className="hidden rounded border border-[#C9A96E]/30 px-1 text-[10px] text-[#F5F0E8]/60 sm:inline">
          Ctrl K
        </kbd>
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
            aria-label="Search LexGraph India"
            data-testid="search-dialog"
          >
            <div className="flex items-center gap-2 border-b border-[#C9A96E]/20 pb-3">
              <span aria-hidden="true" className="text-[#C9A96E]">
                ⌕
              </span>
              <input
                ref={inputRef}
                type="search"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                onKeyDown={onInputKeyDown}
                placeholder="Search sections, cases or keywords…"
                aria-label="Search LexGraph India"
                role="combobox"
                aria-expanded={response !== null}
                aria-controls="search-results"
                className="w-full bg-transparent text-base text-[#F5F0E8] outline-none placeholder:text-[#F5F0E8]/40"
                id="global-search-input"
              />
              <button type="button" className="rp-btn" onClick={() => setOpen(false)} aria-label="Close search">
                Esc
              </button>
            </div>

            <div className="mt-3 text-sm text-[#F5F0E8]/80">
              {!query.trim() ? (
                <p className="text-[#F5F0E8]/55">Search the 8-node pilot by section, citation, or keyword.</p>
              ) : loading ? (
                <p className="text-[#F5F0E8]/55">Searching…</p>
              ) : !response ? (
                <p className="text-[#F5F0E8]/55">Searching…</p>
              ) : response.mode === "scope_required" ? (
                <div data-testid="search-scope" className="space-y-3">
                  <p>{response.message ?? "Specify an Act for this section."}</p>
                  <div className="flex flex-wrap gap-2">
                    {scopeCandidates.map((candidate) => {
                      const info = ACT_CANDIDATES[candidate] ?? {
                        label: candidate,
                        path: "/acts/indian-contract-act-1872",
                      };
                      return (
                        <a
                          key={candidate}
                          href={info.path}
                          className="rp-btn"
                          onClick={(event) => {
                            event.preventDefault();
                            navigate(info.path);
                          }}
                        >
                          {info.label}
                        </a>
                      );
                    })}
                  </div>
                </div>
              ) : response.mode === "empty" ? (
                <p data-testid="search-empty" className="text-[#F5F0E8]/65">
                  {response.message ?? "No matching nodes."}
                </p>
              ) : results.length === 0 ? (
                <p data-testid="search-empty" className="text-[#F5F0E8]/65">
                  No matching nodes.
                </p>
              ) : (
                <div>
                  <p className="mb-2 text-[11px] uppercase tracking-widest text-[#C9A96E]">
                    {response.mode === "exact" ? "Exact match" : "Search results"}
                  </p>
                  <ul id="search-results" role="listbox" className="space-y-1">
                    {results.map((result, index) => {
                      const path = routeForResult(result);
                      const active = index === activeIndex;
                      return (
                        <li key={result.node_id} role="option" aria-selected={active}>
                          <a
                            href={path}
                            onClick={(event) => {
                              event.preventDefault();
                              navigate(path);
                            }}
                            onMouseEnter={() => setActiveIndex(index)}
                            className={`flex items-start justify-between gap-3 rounded-lg border px-3 py-2 ${
                              active
                                ? "border-[#C9A96E] bg-[#C9A96E]/10"
                                : "border-transparent hover:border-[#C9A96E]/40"
                            }`}
                          >
                            <span className="min-w-0">
                              <span className="block text-xs text-[#C9A96E]">{result.code_label}</span>
                              <span className="block truncate text-sm text-[#F5F0E8]">{result.title}</span>
                            </span>
                            <span className="shrink-0 text-[10px] uppercase tracking-wider text-[#F5F0E8]/45">
                              {result.node_type}
                            </span>
                          </a>
                        </li>
                      );
                    })}
                  </ul>
                </div>
              )}
            </div>
          </div>
        </div>
      ) : null}
    </>
  );
}
