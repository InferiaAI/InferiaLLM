import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";

// Only null grants future listings. An empty selection must never grant access.
export type ModelAccess = string[] | null;
const limit = 256;

export function AccessSummary({ ids }: { ids: ModelAccess }) {
  return <p className="min-w-0 [overflow-wrap:anywhere]">
    <span className="mr-2 text-muted-foreground">Model access</span>
    {ids === null ? "All current and future distributor models" : ids?.join(", ") || "Unavailable"}
  </p>;
}

type Props = {
  models: string[];
  busy: boolean;
  submit: (email: string, ids: ModelAccess) => void;
  edit?: { email: string; ids: ModelAccess; cancel: () => void };
};

export function DistributorAccess({ models, busy, submit, edit }: Props) {
  const [email, setEmail] = useState(edit?.email ?? "");
  const [ids, setIds] = useState<ModelAccess>(edit ? edit.ids : []);
  const [filter, setFilter] = useState("");
  const selected = new Set(ids);
  const available = new Set(models);
  const removed = ids?.filter(id => !available.has(id)) ?? [];
  const query = filter.trim().toLowerCase();
  const visible = query ? models.filter(id => id.toLowerCase().includes(query)) : models;
  const same = edit && (edit.ids === ids ||
    (edit.ids && ids && edit.ids.length === ids.length && edit.ids.every(id => selected.has(id))));
  const invalid = ids !== null && (!ids.length || ids.length > limit || removed.length > 0);
  const disabled = busy || !email.trim() || !!same || invalid;

  return <form className="space-y-3" onSubmit={event => {
    event.preventDefault();
    if (disabled) return;
    if (edit && ids === null && !window.confirm("Allow " + email + " to use all current and future distributor models?")) return;
    submit(email.trim(), ids);
  }}>
    <div className="flex flex-wrap items-end gap-3">
      {!edit && <label className="grid w-full max-w-sm gap-1">Distributor email
        <Input type="email" required value={email} autoComplete="off" disabled={busy} onChange={event => setEmail(event.target.value)} />
      </label>}
      <label className="grid w-full gap-1 sm:w-60">{edit ? "Change model access" : "Model access"}
        <Select value={ids === null ? "all" : "selected"} disabled={busy} onChange={event => {
          setIds(event.target.value === "all" ? null : edit?.ids ?? []);
          setFilter("");
        }}>
          <option value="selected">Selected models only</option>
          <option value="all">All distributor models</option>
        </Select>
      </label>
    </div>
    {ids === null ? <p className="text-sm text-muted-foreground">Includes future models published for distributors.</p> :
      <fieldset disabled={busy} className="min-w-0 space-y-2">
        <legend className="text-muted-foreground" aria-live="polite">
          {!models.length ? "No models are published for distributors." : !ids.length ? "Select at least one model." :
            ids.length === limit ? "256 models selected. Remove one to add another." : ids.length + " selected"}
        </legend>
        {models.length > 12 && <Input type="search" aria-label="Filter models" className="max-w-sm"
          value={filter} placeholder="Filter models" onChange={event => setFilter(event.target.value)}
          onKeyDown={event => { if (event.key === "Enter") event.preventDefault(); }} />}
        {query && !visible.length && <p>No matching models.</p>}
        {removed.length > 0 && <p role="alert">Uncheck unavailable models before saving.</p>}
        {(visible.length > 0 || removed.length > 0) && <div className="grid max-h-52 overflow-y-auto border p-1 sm:grid-cols-2 xl:grid-cols-3">
          {[...removed, ...visible].map(id => <label key={id} className="flex min-h-10 min-w-0 cursor-pointer items-center gap-2 px-3 py-2 hover:bg-muted">
            <input className="size-4 shrink-0 accent-foreground" type="checkbox" checked={selected.has(id)}
              disabled={!selected.has(id) && selected.size >= limit}
              onChange={event => setIds(event.target.checked ? [...ids, id] : ids.filter(item => item !== id))} />
            <span className="break-all">{id}{!available.has(id) && " (unavailable)"}</span>
          </label>)}
        </div>}
      </fieldset>}
    <div className="flex flex-wrap items-center gap-3">
      <Button disabled={disabled}>{edit ? "Save access" : "Issue key"}</Button>
      {edit ? <Button variant="outline" type="button" disabled={busy} onClick={edit.cancel}>Cancel</Button> :
        <p className="text-sm text-muted-foreground">New accounts start with zero credit. No email is sent.</p>}
    </div>
  </form>;
}
