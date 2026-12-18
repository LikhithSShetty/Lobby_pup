import { useState } from "react";
import { Check, Copy, FileText, X } from "lucide-react";

interface ReviewModalProps {
  readonly markdown: string | null;
  readonly onClose: () => void;
}

export function ReviewModal({ markdown, onClose }: ReviewModalProps): React.JSX.Element | null {
  const [copied, setCopied] = useState<boolean>(false);

  if (markdown === null) {
    return null;
  }

  const handleCopy = async (): Promise<void> => {
    await navigator.clipboard.writeText(markdown);
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  };

  return (
    <section
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="Shift Handover & Reliability Report"
    >
      <div className="modal-window">
        <div className="panel-header">
          <h2 className="panel-title">
            <FileText size={16} strokeWidth={2.5} />
            Shift Handover &amp; Reliability Report
          </h2>
          <div className="action-row">
            <button type="button" className="nb-btn yellow sm" onClick={() => void handleCopy()}>
              {copied ? <Check size={13} strokeWidth={2.5} /> : <Copy size={13} strokeWidth={2.5} />}
              {copied ? "COPIED!" : "COPY MARKDOWN"}
            </button>
            <button type="button" className="nb-btn sm" onClick={onClose}>
              <X size={13} strokeWidth={2.5} />
              CLOSE
            </button>
          </div>
        </div>
        <pre className="review-pre">{markdown}</pre>
      </div>
    </section>
  );
}
