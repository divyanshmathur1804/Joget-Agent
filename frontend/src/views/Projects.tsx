import { Plus, Trash2 } from "lucide-react";
import { useState, type FormEvent } from "react";
import { api } from "../api";
import type { Session } from "../session";
import type { Project } from "../types";
import { ErrorNote, Field, PageHead } from "../ui";

const SWITCHES = [
  { key: "allow_write", label: "Saving", detail: "Approved changes are written to your apps.",
    ask: (n: string) => `Allow saving changes to ${n}? Each one still needs your approval.` },
  { key: "allow_run", label: "Cases", detail: "Start cases and complete tasks. Cannot be undone.",
    ask: (n: string) => `Allow starting cases and completing tasks in ${n}? These cannot be undone. Each still needs your approval.` },
  { key: "allow_deploy", label: "Plugins", detail: "Build and install plugins on the server. Needs Saving.",
    ask: (n: string) => `Allow installing plugins on ${n}? A plugin affects the whole Joget server. Use a test server. Each still needs your approval.` },
  { key: "allow_users", label: "Users", detail: "Create users and groups, change group members. Needs Saving.",
    ask: (n: string) => `Allow changing users and groups on ${n}? This changes who can get into what, for the whole server. Each still needs your approval.` },
] as const;

export default function Projects({ projects, session, reload, open }: {
  projects: Project[]; session: Session; reload: () => Promise<unknown>; open: (p: Project) => void;
}) {
  const [adding, setAdding] = useState(false);
  const [testing, setTesting] = useState(false);
  const [error, setError] = useState("");
  const showForm = adding || !projects.length;

  async function run(action: () => Promise<unknown>) {
    setError("");
    try { await action(); await reload(); return true; }
    catch (e) { setError((e as Error).message); return false; }
  }

  // The agent reads these when it connects, so a changed project must connect again.
  const drop = (id: number) => {
    if (session.projectId !== id) return true;
    if (session.busy && !confirm("A task is still running on this project. Stop it?")) return false;
    session.close();
    return true;
  };

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = Object.fromEntries(new FormData(form));
    setTesting(true);
    const ok = await run(() => api("/api/projects", "POST", { ...data, allow_write: data.allow_write === "on" }));
    setTesting(false);
    if (ok) { form.reset(); setAdding(false); }
  }

  return (
    <div className="page">
      <PageHead title="Projects" sub="Each project is one Joget server and login, with its own history, notes and backups.">
        {!showForm && <button className="btn primary" onClick={() => setAdding(true)}><Plus size={16} />Add project</button>}
      </PageHead>
      <ErrorNote text={error} />

      {showForm && (
        <form className="panel form-grid" onSubmit={submit}>
          <h2>Add a project</h2>
          <p className="muted">Start with a test or UAT server. If it is behind a VPN, connect the VPN first.</p>
          <Field label="Project name"><input name="name" required autoComplete="off" placeholder="LendingKart UAT" /></Field>
          <Field label="Joget address" hint="Usually ends in /jw"><input name="url" required placeholder="https://your-server/jw" /></Field>
          <Field label="Joget username" hint="An account that can open the App Center and builders"><input name="username" required autoComplete="off" /></Field>
          <Field label="Joget password" hint="Stored encrypted on this computer"><input name="password" type="password" required autoComplete="off" /></Field>
          <label className="check"><input type="checkbox" name="allow_write" />Allow saving changes. Each one still needs your approval.</label>
          <div className="actions">
            <button className="btn primary" disabled={testing}>{testing ? "Testing the connection" : "Test and save"}</button>
            {!!projects.length && <button type="button" className="btn" onClick={() => setAdding(false)}>Cancel</button>}
          </div>
        </form>
      )}

      <div className="cards">
        {projects.map(p => (
          <article className="panel project" key={p.id}>
            <header>
              <div><h2>{p.name}</h2><p className="muted">{p.url}</p><p className="muted">Signed in as {p.username}</p></div>
              <button className="btn primary" onClick={() => open(p)}>Open</button>
            </header>
            {SWITCHES.map(s => (
              <label className="switch" key={s.key}>
                <span><b>{s.label}</b><small>{s.detail}</small></span>
                <input type="checkbox" role="switch" checked={p[s.key]} onChange={e => {
                  const on = e.target.checked;
                  if ((on && !confirm(s.ask(p.name))) || !drop(p.id)) return;
                  run(() => api(`/api/projects/${p.id}`, "PATCH", { [s.key]: on }));
                }} />
              </label>
            ))}
            <button className="btn link danger" onClick={() => {
              if (!confirm(`Remove ${p.name}? Its task history and notes are removed. Your Joget apps are not affected.`) || !drop(p.id)) return;
              run(() => api(`/api/projects/${p.id}`, "DELETE", {}));
            }}><Trash2 size={14} />Remove project</button>
          </article>
        ))}
      </div>
    </div>
  );
}
