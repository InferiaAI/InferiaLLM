export type TextOptions = {
  temperature?: number;
  top_p?: number;
  max_tokens?: number;
  stream?: boolean;
};

export function TextSettings({ options, onChange }: { options: TextOptions; onChange: (next: TextOptions) => void }) {
  return (
    <div className="grid grid-cols-2 items-end gap-3 text-xs sm:grid-cols-4">
      {([
        ["temperature", "Temperature", 0, 2, 0.01],
        ["top_p", "Top P", 0, 1, 0.01],
        ["max_tokens", "Max tokens", 1, undefined, 1],
      ] as const).map(([key, label, min, max, step]) => (
        <label key={key} className="space-y-1">
          <span>{label}</span>
          <input type="number" min={min} max={max} step={step} placeholder="Default"
            className="block h-9 w-full border border-input bg-background px-2 text-sm"
            value={options[key] ?? ""}
            onChange={event => onChange({ ...options, [key]: event.target.value ? event.target.valueAsNumber : undefined })} />
        </label>
      ))}
      <label className="flex h-9 items-center gap-2">
        <input type="checkbox" className="accent-foreground" checked={!!options.stream}
          onChange={event => onChange({ ...options, stream: event.target.checked })} />
        Stream output
      </label>
    </div>
  );
}
