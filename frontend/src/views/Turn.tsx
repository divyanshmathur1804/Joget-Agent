import { Check, CheckCircle2, ChevronRight, CircleDashed, Clock, Minus, TriangleAlert, X } from "lucide-react";
import { useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { api } from "../api";
import { nextStep, pipeline, toolLabel, type Stage } from "../pipeline";
import type { Task, TaskEvent } from "../types";
import { ErrorNote, when } from "../ui";
import Approval from "./Approval";

const ICONS = { done: Check, failed: X, warning: TriangleAlert, waiting: Clock, skipped: Minus, active: CircleDashed, todo: CircleDashed };

function Pipeline({ stages }: { stages: Stage[] }) {
  return (
    <ol className="pipeline" aria-label="Task progress">
      {stages.map(s => {
        const Icon = ICONS[s.state];
        return (
          <li key={s.key} className={s.state} aria-current={s.state === "active" || s.state === "waiting" ? "step" : undefined}>
            <span className="node"><Icon size={14} strokeWidth={2.5} aria-hidden /></span>
            <b>{s.label}</b>
            <small>{s.note}</small>
          </li>
        );
      })}
    </ol>
  );
}

type Step = Extract<TaskEvent, { type: "step" }>;
type Block = { steps: Step[] } | { event: TaskEvent; index: number };

// Lookups that follow each other are shown as one collapsible block.
function blocks(events: TaskEvent[]): Block[] {
  const out: Block[] = [];
  events.forEach((event, index) => {
    const last = out[out.length - 1];
    if (event.type === "step") {
      if (last && "steps" in last) last.steps.push(event);
      else out.push({ steps: [event] });
    } else if (event.type !== "answer" && event.type !== "request") out.push({ event, index });
  });
  return out;
}

function Activity({ steps, running }: { steps: Step[]; running: boolean }) {
  const [openState, setOpen] = useState<boolean | null>(null);
  const open = openState ?? running;
  const last = steps[steps.length - 1];
  return (
    <div className="activity">
      <button aria-expanded={open} onClick={() => setOpen(!open)}>
        <ChevronRight size={14} className={open ? "turn" : ""} aria-hidden />
        {running ? toolLabel(last.text) : `${steps.length} ${steps.length === 1 ? "step" : "steps"}`}
        {running && <span className="spinner" aria-label="working" />}
      </button>
      {open && (
        <ul>
          {steps.map((s, i) => <li key={i}><span>{toolLabel(s.text)}</span>{s.detail && <em>{s.detail}</em>}<time>{s.at && new Date(s.at * 1000).toLocaleTimeString([], { hour12: false })}</time></li>)}
        </ul>
      )}
    </div>
  );
}

function JiraDraft({ event }: { event: Extract<TaskEvent, { type: "draft" }> }) {
  const [text, setText] = useState(event.comment);
  const [review, setReview] = useState(false);
  const [result, setResult] = useState("");
  const [error, setError] = useState("");
  const [sending, setSending] = useState(false);
  return (
    <div className="card">
      <header><h3>Comment for {event.key}</h3><span className="muted">Nothing reaches Jira until you post it.</span></header>
      {!event.saved && <p className="warn-line">No change was saved, so this ticket is not fixed yet.</p>}
      <textarea value={text} onChange={e => setText(e.target.value)} aria-label="Comment to post" rows={8} />
      <label className="check"><input type="checkbox" checked={review} onChange={e => setReview(e.target.checked)} />Also move the ticket to In Review</label>
      <ErrorNote text={error} />
      {result ? <p className="ok-line">{result}</p> : (
        <button className="btn primary" disabled={sending} onClick={async () => {
          setSending(true); setError("");
          try {
            const reply = await api("/api/jira/comment", "POST", { key: event.key, comment: text, review });
            setResult(reply.warning || "Posted to Jira.");
          } catch (e) { setError((e as Error).message); setSending(false); }
        }}>Post to Jira</button>
      )}
    </div>
  );
}

/* One message and everything the agent did about it. The pipeline appears once there is
   something to follow: a running task, or a change. A plain question stays a plain chat. */
export default function Turn({ task, live, latest, answer, follow }: {
  task: Task; live: boolean; latest: boolean; answer: (id: string, ok: boolean) => void; follow: (text: string) => void;
}) {
  const running = live && task.status === "running";
  const list = blocks(task.events);
  const answers = new Map(task.events.flatMap(e => (e.type === "answer" ? [[e.id, e.ok] as const] : [])));
  const request = task.events.find(e => e.type === "request");
  const text = request?.type === "request" ? request.text : task.ticket && task.title !== task.ticket ? task.title : "";
  const changing = task.events.some(e => e.type === "approve" || (e.type === "step" && e.text.startsWith("preview_")));
  const attention = ["waiting", "failed", "stopped", "declined", "saved"].includes(task.status);
  return (
    <article className="exchange">
      <div className="you">
        <p>{task.ticket && <span className="key">{task.ticket}</span>}{text}</p>
        <time>{when(task.created)}</time>
      </div>
      {(changing || running) && <Pipeline stages={pipeline(task)} />}
      {latest && attention && <p className={`next next-${task.status}`}>{nextStep(task, live)}</p>}

      <div className="timeline">
        {list.map((block, i) => {
          if ("steps" in block) return <Activity key={i} steps={block.steps} running={running && i === list.length - 1} />;
          const e = block.event;
          switch (e.type) {
            case "text": return (
              <div className="reply" key={i}>
                {/* No images and no clickable links: text from Joget or a model must not call out. */}
                <Markdown remarkPlugins={[remarkGfm]} disallowedElements={["img"]}
                  components={{ a: ({ children, href }) => <span>{children} ({href})</span> }}>{e.text}</Markdown>
              </div>
            );
            case "ticket": return (
              <div className="card" key={i}><header><h3>{e.key}: {e.summary}</h3></header><p className="pre">{e.text}</p>{e.cut_off && <p className="muted">Ticket text was cut off.</p>}</div>
            );
            case "approve": return <Approval key={i} event={e} decision={answers.get(e.id)} open={live && task.status === "waiting"} answer={answer} />;
            case "saved": return (
              <div className={e.verified ? "result good" : "result warn"} key={i}>
                {e.verified ? <CheckCircle2 size={18} aria-hidden /> : <TriangleAlert size={18} aria-hidden />}
                <div>
                  <b>{e.verified ? "Saved and read back" : "Saved, but the stored result differs. Check it in Joget."}</b>
                  {e.backup && <p>Backup: <code>{e.backup}</code></p>}
                  {e.where && <p>Item: <code>{e.where}</code></p>}
                </div>
              </div>
            );
            case "ran": return (
              <div className="result good" key={i}><CheckCircle2 size={18} aria-hidden /><div><b>Ran in Joget</b><p>{e.action} on case <code>{e.case}</code></p></div></div>
            );
            case "draft": return <JiraDraft key={i} event={e} />;
            case "error": return <ErrorNote key={i} text={e.text} />;
            case "done": return e.error ? <ErrorNote key={i} text="The task did not finish." /> :
              e.cost != null ? <div className="cost" key={i}>API cost so far: ${e.cost.toFixed(4)}</div> : null;
            default: return null;
          }
        })}
        {running && !("steps" in (list[list.length - 1] ?? {})) && <div className="working"><span className="spinner" />Working</div>}
        {live && latest && task.status === "saved" && (
          <div className="follow">
            <button className="btn small" onClick={() => follow("Restore the backup you just made")}>Restore the backup</button>
            <button className="btn small" onClick={() => follow("Show me what you changed")}>Explain the change</button>
          </div>
        )}
      </div>
    </article>
  );
}
