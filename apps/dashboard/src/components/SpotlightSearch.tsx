import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { Search, X, type LucideIcon } from "lucide-react";
import { cn } from "@/lib/utils";

export type PageLink = { label: string; href: string; icon: LucideIcon; keywords?: string };

export function SpotlightSearch({ items, onClose }: { items: PageLink[]; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const current = useRef<HTMLAnchorElement>(null);
  const [text, setText] = useState("");
  const [active, setActive] = useState(0);
  const query = text.trim().toLowerCase();
  const matches = items.filter(item =>
    [item.label, item.keywords, item.href].some(value => value?.toLowerCase().includes(query)));
  useEffect(() => {
    const element = dialog.current!;
    element.showModal();
    return () => element.close();
  }, []);
  useEffect(() => { current.current?.scrollIntoView?.({ block: "nearest" }); }, [active]);

  return (
    <dialog ref={dialog} onCancel={onClose} aria-label="Search console"
      className="top-[14vh] mx-auto my-0 w-[calc(100%-2rem)] max-w-lg border bg-card text-foreground shadow-xl backdrop:bg-black/25"
      onClick={event => { if (event.target === dialog.current) onClose(); }}>
      <div className="flex items-center gap-3 border-b px-4">
        <Search size={17} className="text-muted-foreground" />
        <input autoFocus type="search" aria-label="Search pages" value={text} placeholder="Search pages and actions"
          className="h-14 min-w-0 flex-1 bg-transparent text-sm focus-visible:outline-none"
          onChange={event => { setText(event.target.value); setActive(0); }}
          onKeyDown={event => {
            if (event.key === "Enter") current.current?.click();
            if (!matches.length || !["ArrowUp", "ArrowDown"].includes(event.key)) return;
            event.preventDefault();
            setActive((active + (event.key === "ArrowUp" ? -1 : 1) + matches.length) % matches.length);
          }} />
        <button onClick={onClose} className="console-icon" aria-label="Close search"><X size={17}/></button>
      </div>
      <div className="max-h-[56vh] overflow-y-auto p-2">
        {!matches.length && <p className="p-5 text-center text-sm text-muted-foreground">No matching pages</p>}
        {matches.map(({ href, label, icon: Icon }, index) => (
          <Link key={href} to={href} onClick={onClose} ref={index === active ? current : null}
            className={cn("flex items-center gap-3 p-2.5 text-sm hover:bg-muted", active === index && "bg-accent")}>
            <Icon size={16}/>{label}
          </Link>
        ))}
      </div>
    </dialog>
  );
}
