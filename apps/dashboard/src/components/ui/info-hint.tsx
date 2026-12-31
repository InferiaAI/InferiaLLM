import { useId, useRef, type ReactNode } from "react";
import { Info } from "lucide-react";

/** Native popovers escape scroll containers and support Escape and light dismissal. */
export function InfoHint({ label, children }: { label: string; children: ReactNode }) {
  const id = useId();
  const popover = useRef<HTMLSpanElement>(null);
  return (
    <span className="inline-flex align-middle">
      <button type="button" aria-label={`About ${label}`} aria-controls={id} popoverTarget={id}
        className="inline-flex size-6 shrink-0 items-center justify-center text-muted-foreground hover:text-foreground focus-visible:outline focus-visible:outline-1"
        onClick={event => {
          const box = popover.current;
          if (!box) return;
          const anchor = event.currentTarget.getBoundingClientRect();
          const below = anchor.bottom <= window.innerHeight / 2;
          box.style.left = `clamp(12px, ${anchor.left}px, 100vw - 19rem - 12px)`;
          box.style.top = below ? `${anchor.bottom + 6}px` : "auto";
          box.style.bottom = below ? "auto" : `${window.innerHeight - anchor.top + 6}px`;
        }}>
        <Info aria-hidden size={15} />
      </button>
      <span ref={popover} id={id} popover="auto" role="note" aria-label={`Details about ${label}`}
        className="fixed inset-auto m-0 max-h-[44vh] w-[min(19rem,calc(100vw-24px))] overflow-auto border bg-card p-4 text-left text-sm font-normal normal-case leading-5 tracking-normal text-card-foreground shadow-md">
        <strong className="mb-1 block font-semibold">{label}</strong>
        {children}
      </span>
    </span>
  );
}
