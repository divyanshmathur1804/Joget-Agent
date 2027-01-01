import { ShieldCheck, TriangleAlert } from "lucide-react";
import type { TaskEvent } from "../types";

type Ask = Extract<TaskEvent, { type: "approve" }>;

export default function Approval({ event, decision, open, answer }: {
  event: Ask; decision: boolean | undefined; open: boolean; answer: (id: string, ok: boolean) => void;
}) {
  const { diff } = event;
  const blank = diff.indexOf("\n\n");
  const header = (blank < 0 ? diff : diff.slice(0, blank)).split("\n")
    .filter(l => !/^(change_id|action_id):|^(nothing has been|Nothing has happened)/i.test(l));
  const lines = blank < 0 ? [] : diff.slice(blank + 2).split("\n");
  const target = header.find(l => l.startsWith("target: "))?.slice(8);
  const change = header.find(l => l.startsWith("change: "))?.slice(8);
  const warnings = header.filter(l => l.startsWith("WARNING"));
  const other = header.filter(l => !/^(target|change): |^WARNING/.test(l));

  const action = diff.startsWith("action_id:");
  const [title, yes, no] =
    action ? ["Run this in Joget? It cannot be undone.", "Run it", "Don't run"] :
    target?.startsWith("plugin-deploy ") ? ["Build this plugin and install it on the Joget server?", "Build and install", "Don't install"] :
    target?.startsWith("plugin ") ? ["Write this file on your computer?", "Write file", "Don't write"] :
    ["Save this change to Joget?", "Approve and save", "Don't save"];

  const waiting = open && decision === undefined;
  const state = decision === true ? "You approved this" : decision === false ? "You declined this. Nothing was written." :
                waiting ? "" : "Not answered. Nothing was written.";
  const added = lines.filter(l => l.startsWith("+") && !l.startsWith("+++")).length;
  const removed = lines.filter(l => l.startsWith("-") && !l.startsWith("---")).length;

  return (
    <section className={waiting ? "gate waiting" : "gate"}>
      <header>
        <ShieldCheck size={18} aria-hidden />
        <h3>{waiting ? title : "Approval"}</h3>
        {state && <span>{state}</span>}
      </header>
      <dl>
        {target && <><dt>Target</dt><dd>{target}</dd></>}
        {change && <><dt>Change</dt><dd>{change}</dd></>}
      </dl>
      {other.map((l, i) => <p key={i} className="muted gate-line">{l}</p>)}
      {warnings.map((w, i) => <p key={i} className="warn-line"><TriangleAlert size={14} aria-hidden />{w.replace(/^WARNING:\s*/, "")}</p>)}
      {event.cut_off && <p className="warn-line"><TriangleAlert size={14} aria-hidden />The diff is cut off. You are not seeing the whole change.</p>}
      {!!lines.length && (
        <div className="diff">
          <div className="diff-head">{added || removed ? <><b className="add">+{added}</b><b className="del">−{removed}</b> lines</> : "Details"}</div>
          <pre>{lines.map((l, i) => (
            <span key={i} className={/^(@@|---|\+\+\+)/.test(l) ? "hunk" : l.startsWith("+") ? "add" : l.startsWith("-") ? "del" : ""}>{l + "\n"}</span>
          ))}</pre>
        </div>
      )}
      {waiting && (
        <footer>
          <button className="btn primary" onClick={() => answer(event.id, true)}>{yes}</button>
          <button className="btn" onClick={() => answer(event.id, false)}>{no}</button>
        </footer>
      )}
    </section>
  );
}
