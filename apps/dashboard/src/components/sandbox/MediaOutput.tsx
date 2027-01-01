import { useMemo } from "react";
import { mediaSource } from "@/lib/sandboxMedia";

export function MediaOutput({ kind, url, label }: { kind: "image" | "video"; url: string; label: string }) {
  const src = useMemo(() => mediaSource(kind, url), [kind, url]);
  if (!src) return <p role="alert">Unsupported media result.</p>;
  if (src.startsWith("https://")) {
    return <a className="block break-all underline underline-offset-4" href={src} target="_blank" rel="noreferrer noopener">
      Open {label.toLowerCase()} on {new URL(src).hostname}
    </a>;
  }
  return kind === "image" ? <img src={src} alt={label} className="mx-auto max-w-full border" />
    : <video src={src} aria-label={label} controls className="mx-auto max-h-96 max-w-full border" />;
}
