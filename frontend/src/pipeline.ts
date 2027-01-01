/* Where a task is, worked out from its events. */
import type { Task, TaskEvent } from "./types";

export type StageState = "todo" | "active" | "waiting" | "done" | "warning" | "failed" | "skipped";
export interface Stage { key: string; label: string; state: StageState; note: string }

const isApply = (name: string) => name === "apply_change" || name === "run_case_action";
const isPreview = (name: string) => name.startsWith("preview_");
const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

export function pipeline(task: Task): Stage[] {
  const events = task.events;
  const over = !["running", "waiting"].includes(task.status);
  const of = <T extends TaskEvent["type"]>(type: T) =>
    events.filter(e => e.type === type) as Extract<TaskEvent, { type: T }>[];

  const steps = of("step");
  const reads = steps.filter(s => !isPreview(s.text) && !isApply(s.text)).length;
  const previews = steps.filter(s => isPreview(s.text)).length;
  const asks = of("approve");
  const answers = of("answer");
  const yes = answers.filter(a => a.ok).length;
  const saved = of("saved");
  const ran = of("ran");
  const results = saved.length + ran.length;

  const last = [...events].reverse().find(e => ["step", "answer", "approve", "saved", "ran", "text"].includes(e.type));
  const now = over ? "" :
    !last ? "read" :
    last.type === "step" ? (isApply(last.text) ? "apply" : isPreview(last.text) ? "prepare" : "read") :
    last.type === "answer" ? (last.ok ? "apply" : "prepare") :
    last.type === "saved" || last.type === "ran" ? "verify" : "";

  const stage = (key: string, label: string, reached: boolean, note: string, state?: StageState): Stage => ({
    key, label, note,
    state: state ?? (now === key ? "active" : reached ? "done" : over ? "skipped" : "todo"),
  });

  const pending = task.status === "waiting";
  const unanswered = over && asks.length > answers.length;
  const approval: StageState | undefined =
    pending ? "waiting" : unanswered ? "failed" : yes ? "done" : answers.length ? "failed" : undefined;
  const applyFailed = over && yes > results;
  const unverified = saved.some(s => !s.verified);

  return [
    stage("request", "Request", true, task.ticket ?? "Received", "done"),
    stage("read", "Investigate", reads > 0, reads ? plural(reads, "lookup") : over ? "Not needed" : "Reading the app"),
    stage("prepare", "Prepare", previews > 0, previews ? plural(previews, "preview") : over ? "No change" : ""),
    stage("approval", "Approve", asks.length > 0,
      pending ? "Waiting for you" : unanswered ? "Not answered" : yes ? `Approved${yes > 1 ? ` ${yes}` : ""}` :
      answers.length ? "Declined" : over ? "Not asked" : "", approval),
    stage("apply", "Apply", results > 0,
      applyFailed ? "Did not complete" : results ? plural(results, "change") : now === "apply" ? "Writing" : over ? "Nothing written" : "",
      applyFailed ? "failed" : undefined),
    stage("verify", "Verify", results > 0,
      unverified ? "Check in Joget" : saved.length ? "Read back and matched" : ran.length ? "Confirmed" : over ? "Nothing to check" : "",
      unverified ? "warning" : results && (over || now !== "apply") ? "done" : undefined),
  ];
}

export const STATUS_LABEL: Record<Task["status"], string> = {
  running: "Running", waiting: "Needs approval", saved: "Saved", done: "Answered",
  declined: "Declined", failed: "Failed", stopped: "Stopped",
};

export function nextStep(task: Task, live: boolean): string {
  switch (task.status) {
    case "waiting": return live ? "Read the change below. Approve it only if the app, item and lines are what you expect." : "This approval is no longer open.";
    case "running": return "The agent is working. Nothing is written without your approval.";
    case "saved": return "Open the screen in Joget and test it. If it is wrong, ask to restore the backup.";
    case "declined": return "Nothing was saved. Send a new task saying what to do differently.";
    case "failed": return "The task did not finish. Try a smaller or more exact request.";
    case "stopped": return "The connection closed before this finished. Anything not approved was not saved.";
    default: return "No change was saved. Send a follow-up if you want one made.";
  }
}

export function toolLabel(name: string): string {
  const labels: [RegExp, string][] = [
    [/^apply_change/, "Save the change"], [/^run_case_action/, "Run the action"], [/^preview_deploy/, "Prepare plugin install"],
    [/^preview_/, "Prepare a change"], [/^recall/, "Read saved notes"], [/^(remember|forget)/, "Update notes"],
    [/^find_/, "Search"], [/^list_/, "List"], [/^(get_|read_)/, "Read"],
  ];
  const label = labels.find(([p]) => p.test(name))?.[1] ?? "Work";
  const subject = name.replace(/^(apply|run|preview|find|list|get|read)_/, "").replace(/_/g, " ");
  return /^(Search|List|Read)$/.test(label) ? `${label} ${subject}` :
    label === "Prepare a change" ? `Prepare: ${subject}` : label;
}
