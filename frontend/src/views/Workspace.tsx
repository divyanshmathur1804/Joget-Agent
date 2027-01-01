import { NotebookPen, Plus } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api";
import type { Session } from "../session";
import type { App_, Chat, ChatSummary, Project, Task } from "../types";
import { ErrorNote } from "../ui";
import Composer from "./Composer";
import Notes from "./Notes";
import Sidebar from "./Sidebar";
import Turn from "./Turn";

export default function Workspace({ project, projects, session, jiraOn, open, go }: {
  project: Project | null; projects: Project[]; session: Session; jiraOn: boolean; open: (p: Project) => void; go: () => void;
}) {
  const [apps, setApps] = useState<App_[]>([]);
  const [loadingApps, setLoadingApps] = useState(false);
  const [chats, setChats] = useState<ChatSummary[]>([]);
  const [current, setCurrent] = useState<Chat | null>(null);
  const [history, setHistory] = useState<Task[]>([]);
  const [notes, setNotes] = useState(false);
  const [draft, setDraft] = useState("");
  const [error, setError] = useState("");
  const [appsError, setAppsError] = useState("");
  const [sending, setSending] = useState(false);
  const scroller = useRef<HTMLDivElement>(null);
  const shown = useRef<number | null>(null);
  shown.current = current?.id ?? null;

  const { live } = session;
  const mine = !!project && session.projectId === project.id;
  const here = mine && current?.id != null && session.chatId === current.id;

  const loadApps = useCallback(() => {
    if (!project) return;
    setLoadingApps(true); setAppsError("");
    api<App_[]>(`/api/projects/${project.id}/apps`).then(setApps).catch(e => setAppsError(e.message)).finally(() => setLoadingApps(false));
  }, [project]);
  useEffect(loadApps, [loadApps]);

  const loadChats = useCallback(() => {
    if (project) api<ChatSummary[]>(`/api/projects/${project.id}/chats`).then(setChats).catch(e => setError(e.message));
  }, [project]);
  useEffect(loadChats, [loadChats, live?.id, live?.status]);

  const loadHistory = useCallback(() => {
    const id = current?.id;
    if (id == null) { setHistory([]); return; }
    // A slow answer for a chat you have left is ignored.
    api<{ tasks: Task[] }>(`/api/chats/${id}`).then(c => shown.current === id && setHistory(c.tasks)).catch(e => setError(e.message));
  }, [current?.id]);
  useEffect(loadHistory, [loadHistory, here ? live?.id : null, here ? live?.status : null]);

  const tasks = here && live ? [...history.filter(t => t.id !== live.id), live] : history;

  useEffect(() => {
    const box = scroller.current;
    if (box) box.scrollTo({ top: box.scrollHeight });
  }, [current?.id, tasks.length, here ? live?.events.length : 0]);

  if (!projects.length || !project) {
    return (
      <div className="page narrow">
        <div className="panel empty">
          <h1>{projects.length ? "Choose a project" : "Connect your first Joget project"}</h1>
          <p className="muted">Each project has its own apps and chats.</p>
          {projects.map(p => <button key={p.id} className="btn" onClick={() => open(p)}>{p.name}</button>)}
          {!projects.length && <button className="btn primary" onClick={go}>Add a project</button>}
        </div>
      </div>
    );
  }

  const start = (app: App_) => { setCurrent({ id: null, app_id: app.id, app_name: app.name, title: "" }); setHistory([]); setError(""); };
  const pick = (chat: ChatSummary) => { if (chat.id !== current?.id) { setHistory([]); setError(""); setCurrent(chat); } };

  async function remove(chat: ChatSummary) {
    if (!confirm(`Delete the chat "${chat.title || "New chat"}"? Saved changes in Joget stay.`)) return;
    if (current?.id === chat.id) { setCurrent(null); setHistory([]); }
    if (session.chatId === chat.id) session.close();
    try { await api(`/api/chats/${chat.id}`, "DELETE", {}); } catch (e) { setError((e as Error).message); }
    loadChats();
  }

  async function send(text: string, ticket: string) {
    const chat = current ?? { id: null, app_id: "", app_name: "General", title: "" };
    setError(""); setSending(true);
    try {
      let id = chat.id;
      if (id === null) {
        id = (await api<{ id: number }>(`/api/projects/${project!.id}/chats`, "POST", { app_id: chat.app_id, app_name: chat.app_name })).id;
        shown.current = id;
        setCurrent({ ...chat, id, title: text || ticket });
      }
      session.send(project!.id, id, text, ticket);
      setDraft("");
    } catch (e) { setError((e as Error).message); }
    setSending(false);
  }

  const appName = current ? apps.find(a => a.id === current.app_id)?.name ?? (current.app_name || "General") : "";

  return (
    <div className="workspace">
      <header className="topbar">
        <select aria-label="Project" value={project.id} onChange={e => open(projects.find(p => p.id === Number(e.target.value))!)}>
          {projects.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
        {mine && (
          <span className={`conn conn-${session.state}`}>
            {session.state === "ready" ? `Connected, using ${session.model}` : session.state === "connecting" ? "Connecting" : "Not connected"}
          </span>
        )}
        <span className="perms">
          <i className={project.allow_write ? "on" : ""}>Saving {project.allow_write ? "on" : "off"}</i>
          <i className={project.allow_run ? "on" : ""}>Cases {project.allow_run ? "on" : "off"}</i>
          <i className={project.allow_deploy ? "on" : ""}>Plugins {project.allow_deploy ? "on" : "off"}</i>
          <i className={project.allow_users ? "on" : ""}>Users {project.allow_users ? "on" : "off"}</i>
        </span>
        <button className="btn small" onClick={() => setNotes(true)}><NotebookPen size={14} />Notes</button>
      </header>

      <div className="split">
        <Sidebar apps={apps} chats={chats} current={current} loading={loadingApps} pick={pick} start={start} remove={remove} />
        <section className="detail">
          {current && (
            <header className="chat-head">
              <div><small>{appName}</small><h2>{current.title || "New chat"}</h2></div>
              <button className="btn small" onClick={() => start({ id: current.app_id, name: appName })}><Plus size={14} />New chat</button>
            </header>
          )}
          <div className="scroller" ref={scroller}>
            <ErrorNote text={(mine ? session.error : "") || error} />
            {appsError && <><ErrorNote text={appsError} /><p><button className="btn small" onClick={loadApps}>Try again</button></p></>}
            <div className="thread">
              {tasks.map((t, i) => (
                <Turn key={t.id} task={t} live={here && live?.id === t.id} latest={i === tasks.length - 1} answer={session.answer} follow={setDraft} />
              ))}
            </div>
            {!tasks.length && <Welcome app={current && current.app_id ? appName : ""} started={current?.id != null} pick={setDraft} />}
          </div>
          <Composer session={session} sending={sending} elsewhere={session.busy && !here} jiraOn={jiraOn} value={draft} onChange={setDraft} onSend={send} />
        </section>
      </div>
      {notes && <Notes project={project} close={() => setNotes(false)} />}
    </div>
  );
}

function Welcome({ app, started, pick }: { app: string; started: boolean; pick: (text: string) => void }) {
  if (started) return null;
  const examples = app ? [
    "Explain what this app does: its forms, lists and processes",
    "Rename the field <old label> to <new label> on form <form>",
    "Create a process <name>: Maker submits, Checker approves or sends it back",
    "Add a branch to process <process> after <step> when <condition>",
    "Explain what the API <api name> exposes",
  ] : [
    "List my apps and what is in each one",
    "Create a new app called <name>",
  ];
  return (
    <div className="welcome">
      <h1>{app ? `Work on ${app}` : "What should change?"}</h1>
      <p className="muted">{app ? "Everything in this chat is about this app, and the agent keeps the thread of the conversation."
        : "Pick an app on the left and start a chat in it. Or type here for questions that are not about one app."}</p>
      <div className="examples">{examples.map(text => <button key={text} onClick={() => pick(text)}>{text}</button>)}</div>
    </div>
  );
}
