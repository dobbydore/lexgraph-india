import type { ReactNode } from "react";

interface DropBoxProps {
  title: string;
  count?: number;
  children: ReactNode;
}

/**
 * Native <details class="rp-dropbox"> wrapper: collapsed by default, with an
 * item-count badge and rotating chevron.
 */
export default function DropBox({ title, count, children }: DropBoxProps) {
  return (
    <details className="rp-dropbox">
      <summary>
        <span className="rp-summary-title">{title}</span>
        <span className="rp-summary-meta">
          {typeof count === "number" ? (
            <span className="rp-count" aria-label={`${count} items`}>
              {count}
            </span>
          ) : null}
          <span className="rp-chevron" aria-hidden="true">
            ▸
          </span>
        </span>
      </summary>
      <div className="rp-dropbox-body">{children}</div>
    </details>
  );
}
