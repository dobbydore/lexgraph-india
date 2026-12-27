import { useState } from "react";

export async function copyTextToClipboard(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // fall through to the legacy fallback
  }
  try {
    const textarea = document.createElement("textarea");
    textarea.value = text;
    textarea.setAttribute("readonly", "");
    textarea.style.position = "fixed";
    textarea.style.opacity = "0";
    document.body.appendChild(textarea);
    textarea.select();
    const exec = (document as unknown as { execCommand?: (command: string) => boolean }).execCommand;
    const ok = exec ? exec("copy") : false;
    document.body.removeChild(textarea);
    return ok;
  } catch {
    return false;
  }
}

interface BareActBoxProps {
  text: string;
}

export default function BareActBox({ text }: BareActBoxProps) {
  const [copied, setCopied] = useState(false);

  async function handleCopy() {
    await copyTextToClipboard(text);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1800);
  }

  return (
    <div>
      <div className="bare-act" data-bare-act-source>
        {text}
      </div>
      <div className="mt-3 flex justify-end">
        <button type="button" className="rp-btn" onClick={handleCopy} data-testid="copy-bare-act">
          {copied ? "Copied" : "Copy Bare Act"}
        </button>
      </div>
    </div>
  );
}
