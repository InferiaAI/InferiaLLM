import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useSandboxTask } from "@/hooks/useSandboxTask";
import { checkRecording, SandboxError, synthesize, transcribe } from "@/lib/sandboxGateway";
import { audioTasks } from "@/lib/audioTasks";
import { Recording } from "./Recording";

const labels = { speech: "Text to speech", transcription: "Speech to text" };

export function AudioInterface({ model, engine }: { model: string; engine?: string }) {
  const tasks = audioTasks(engine);
  const [task, setTask] = useState(tasks[0]);
  return (
    <>
      <div className="flex flex-wrap items-center gap-x-1 border-b">
        {tasks.length === 1 ? <h2 className="px-4 py-3 text-sm font-medium">{labels[task]}</h2> : tasks.map(option => (
          <Button key={option} variant="ghost" aria-pressed={task === option}
            className="border-b-2 border-transparent text-muted-foreground aria-pressed:border-foreground aria-pressed:text-foreground"
            onClick={() => setTask(option)}>{labels[option]}</Button>
        ))}
        <Link to="/dashboard/multi-model" className="ml-auto px-4 py-2 text-sm underline underline-offset-4">Open Multi-model</Link>
      </div>
      <AudioForm key={task} model={model} speech={task === "speech"} selectable={tasks.length > 1} />
    </>
  );
}

function AudioForm({ model, speech, selectable }: { model: string; speech: boolean; selectable: boolean }) {
  const { run, pending, cancel, error, result } = useSandboxTask<{ text: string } | { audio: Blob }>();
  const [file, setFile] = useState<File>();
  const [input, setInput] = useState("");
  const [voice, setVoice] = useState("alloy");

  function submit(event: FormEvent) {
    event.preventDefault();
    void run(async ({ post }) => {
      if (speech) {
        if (!voice.trim()) throw new SandboxError("Enter a voice supported by this model.");
        return synthesize(post, model, input.trim(), voice.trim());
      }
      checkRecording(file);
      return transcribe(post, model, file);
    });
  }

  return (
    <form onSubmit={submit} className="space-y-5 p-4 text-sm sm:p-6">
      <fieldset disabled={pending} className="min-w-0 space-y-4">
        {selectable && <p className="text-muted-foreground">Choose a task supported by this deployment.</p>}
        {speech ? <>
          <label className="block font-medium">Text
            <textarea className="mt-2 block min-h-28 w-full resize-y border bg-background p-3 font-normal"
              required maxLength={4096} value={input} onChange={e => setInput(e.target.value)} placeholder="Enter up to 4,096 characters" />
          </label>
          <label className="block max-w-sm font-medium">Voice
            <Input className="mt-2 font-normal" value={voice} maxLength={64} required onChange={e => setVoice(e.target.value)} />
          </label>
        </> : <label className="block font-medium">Recording
          <input type="file" accept="audio/*" aria-describedby="recording-limit"
            className="my-2 block max-w-full font-normal file:mr-3 file:border file:bg-muted file:px-3 file:py-2"
            onChange={e => setFile(e.target.files?.[0])} />
          <span id="recording-limit" className="text-xs font-normal text-muted-foreground">Up to 24 MiB</span>
        </label>}
      </fieldset>
      <div className="flex justify-end">
        {pending ? <Button key="cancel" variant="outline" type="button" onClick={cancel}>Cancel</Button>
          : <Button key="submit" type="submit" disabled={speech ? !input.trim() || !voice.trim() : !file}>
            {speech ? "Generate speech" : "Transcribe"}
          </Button>}
      </div>
      {error && <p role="alert">{error}</p>}
      <div role="status">
        {pending && (speech ? "Generating speech…" : "Transcribing…")}
        {result && <section className="space-y-3 border-t pt-4">
          <h2 className="font-semibold">{"text" in result ? "Transcript" : "Speech"}</h2>
          {"text" in result ? <p className="whitespace-pre-wrap break-words leading-6">{result.text}</p>
            : <Recording blob={result.audio} />}
        </section>}
      </div>
    </form>
  );
}
