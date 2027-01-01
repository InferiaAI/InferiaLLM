import { useState, type FormEvent } from "react";
import { Copy, Upload } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useSandboxTask } from "@/hooks/useSandboxTask";
import { SandboxError } from "@/lib/sandboxGateway";
import { encodeUpload } from "@/lib/sandboxMedia";

type Scan = { image: string; text: string; truncated: boolean };

export function ReadText({ model }: { model: string }) {
  const [file, setFile] = useState<File>();
  const [limit, setLimit] = useState("2048");
  const { run, reset, cancel, pending, result, error } = useSandboxTask<Scan>();
  const invalid = file && (!file.size || !["image/png", "image/jpeg"].includes(file.type)
    ? "Choose a PNG or JPEG image." : file.size > 8 * 1024 * 1024 ? "Choose an image of 8 MiB or less." : "");

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!file || invalid) return;
    void run(async ({ post, signal }) => {
      const image = await encodeUpload("image", file, signal);
      signal.throwIfAborted();
      const response = await post("ocr", { model, image, max_tokens: Number(limit) });
      const data = await response.json();
      if (typeof data?.text !== "string" || typeof data.truncated !== "boolean" || Array.from(data.text).length > 16384) {
        throw new SandboxError("The model returned an invalid text result.");
      }
      return { image, text: data.text, truncated: data.truncated };
    });
  }

  async function copy(text: string) {
    try {
      await navigator.clipboard.writeText(text);
      toast.success("Text copied");
    } catch {
      toast.error("Select the text and copy it manually.");
    }
  }

  return (
    <form autoComplete="off" onSubmit={submit} className="space-y-5 p-4 text-sm sm:p-6">
      <header className="space-y-1">
        <h2 className="font-semibold">Read text from an image</h2>
        <p className="text-muted-foreground">Requires a vision model. Check the result against the original before using it.</p>
      </header>
      <fieldset disabled={pending} className="min-w-0 space-y-4">
        <label className="flex cursor-pointer items-center gap-4 border border-dashed p-4 hover:bg-muted focus-within:border-solid focus-within:border-foreground">
          <Upload size={20} className="shrink-0" />
          <span className="min-w-0">
            <span className="block truncate font-medium">{file?.name || "Choose an image"}</span>
            <span className="text-xs text-muted-foreground">PNG or JPEG · Up to 8 MiB and 4096 × 4096 pixels</span>
          </span>
          <input type="file" className="sr-only" aria-label="Image to read" accept="image/png,image/jpeg"
            onChange={e => {
              const selected = e.target.files?.[0];
              e.target.value = "";
              if (selected) { reset(); setFile(selected); }
            }} />
        </label>
        <div className="flex items-end justify-between gap-3">
          <label className="space-y-2">Output limit (tokens)
            <Input type="number" min={1} max={4096} required value={limit} className="max-w-36"
              onChange={e => { reset(); setLimit(e.target.value); }} />
          </label>
          {file && <Button type="button" variant="ghost" onClick={() => { reset(); setFile(undefined); }}>Clear</Button>}
        </div>
      </fieldset>
      {(invalid || error) && <p role="alert">{invalid || error}</p>}
      <div className="flex items-center justify-end gap-4">
        {pending ? <>
          <span role="status">Reading image…</span>
          <Button type="button" variant="outline" onClick={cancel}>Cancel</Button>
        </> : <Button type="submit" disabled={!file || !!invalid}>Extract text</Button>}
      </div>
      {result && <section className="grid min-w-0 gap-5 border-t pt-5 md:grid-cols-2">
        <img className="max-h-[32rem] w-full border object-contain" alt="Original image" src={result.image} />
        <div className="min-w-0 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <h3 className="font-medium">Extracted text</h3>
            {result.text.trim() && <Button type="button" size="sm" variant="outline" onClick={() => void copy(result.text)}>
              <Copy size={14} />Copy text
            </Button>}
          </div>
          {result.truncated && <p role="alert" className="border-l-2 border-foreground pl-3">
            The model stopped early. {Number(limit) < 4096 ? "Increase the output limit or use a smaller crop." : "Try a smaller crop."}
          </p>}
          <p className="max-h-[28rem] overflow-auto whitespace-pre-wrap leading-6 [overflow-wrap:anywhere]" dir="auto">
            {result.text.trim() ? result.text : "No text found."}
          </p>
        </div>
      </section>}
    </form>
  );
}

type RankedDocument = { index: number; relevance_score: number };
const score = new Intl.NumberFormat(undefined, { maximumSignificantDigits: 5 });

function rankedDocuments(data: unknown, count: number, limit: number): RankedDocument[] {
  const seen = new Set<number>();
  if (!Array.isArray(data) || data.length !== limit || !data.every(item => {
    if (!Number.isSafeInteger(item?.index) || item.index < 0 || item.index >= count ||
        seen.has(item.index) || !Number.isFinite(item.relevance_score)) return false;
    seen.add(item.index);
    return true;
  })) throw new SandboxError("The model returned an invalid document ranking.");
  return data.sort((a, b) => b.relevance_score - a.relevance_score);
}

export function Rerank({ model }: { model: string }) {
  const [query, setQuery] = useState("");
  const [input, setInput] = useState("");
  const [limit, setLimit] = useState("");
  const { run, reset, cancel, pending, result, error } = useSandboxTask<RankedDocument[]>();
  const documents = input.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
  const count = documents.length;

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!query.trim() || !count) return;
    void run(async ({ post }) => {
      const top = limit ? Number(limit) : count;
      if (count > 100) throw new SandboxError("Enter up to 100 documents.");
      if (!Number.isInteger(top) || top < 1 || top > count) throw new SandboxError("Choose a result count within the number of documents.");
      const lengths = documents.map(doc => Array.from(doc).length);
      const long = lengths.findIndex(length => length > 8192);
      if (long >= 0) throw new SandboxError(`Shorten document ${long + 1} to 8,192 characters or less.`);
      if (lengths.reduce((a, b) => a + b, 0) > 131072) throw new SandboxError("Use up to 131,072 characters across all documents.");
      const response = await post("rerank", { model, query: query.trim(), documents, top_n: top });
      return rankedDocuments((await response.json())?.results, count, top);
    });
  }

  return (
    <form autoComplete="off" className="space-y-5 p-4 text-sm sm:p-6" onSubmit={submit}>
      <header className="space-y-1">
        <h2 className="font-semibold">Rank documents</h2>
        <p className="text-muted-foreground">Find the passages most relevant to a query. Higher scores mean a closer match.</p>
      </header>
      <fieldset disabled={pending} onChange={reset} className="min-w-0 space-y-4">
        <label className="block space-y-2">Query
          <Input value={query} maxLength={4096} required placeholder="How do I rotate an API key?" onChange={e => setQuery(e.target.value)} />
        </label>
        <label className="block space-y-2">Documents
          <textarea className="block min-h-40 w-full resize-y border bg-background p-3 leading-6" rows={6} required
            aria-describedby="document-help" placeholder="Paste one document per line…" value={input} onChange={e => setInput(e.target.value)} />
        </label>
        <p className="text-xs text-muted-foreground" id="document-help">
          {count} of 100 documents · One per line · Up to 8,192 characters each
        </p>
        <label className="block max-w-44 space-y-2">Results to show
          <Input type="number" min={1} max={count || 100} placeholder="All" value={limit} onChange={e => setLimit(e.target.value)} />
        </label>
      </fieldset>
      {error && <p role="alert">{error}</p>}
      <div className="flex items-center justify-end gap-4">
        {pending ? <>
          <span role="status">Ranking documents…</span>
          <Button type="button" variant="outline" onClick={cancel}>Cancel</Button>
        </> : <Button type="submit" disabled={!query.trim() || !count}>Rank documents</Button>}
      </div>
      {result && <section className="border-t pt-5">
        <h3 className="font-medium">Best matches</h3>
        <ol className="divide-y">
          {result.map(({ index, relevance_score }, rank) => (
            <li key={index} className="flex items-start gap-4 py-4">
              <span className="grid size-7 shrink-0 place-items-center border font-medium tabular-nums">{rank + 1}</span>
              <div className="min-w-0 flex-1 space-y-2">
                <div className="flex flex-wrap justify-between gap-2 text-xs text-muted-foreground">
                  <span>Document {index + 1}</span>
                  <span className="tabular-nums" title={String(relevance_score)}>Score {score.format(relevance_score)}</span>
                </div>
                <p dir="auto" className="leading-6 [overflow-wrap:anywhere]">{documents[index]}</p>
              </div>
            </li>
          ))}
        </ol>
      </section>}
    </form>
  );
}
