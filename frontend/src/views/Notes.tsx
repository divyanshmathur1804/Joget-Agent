import { Trash2, X } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import type { Project } from "../types";
import { ErrorNote } from "../ui";

interface Note { id: string; text: string; date: string }

export default function Notes({ project, close }: { project: Project; close: () => void }) {
  const [notes, setNotes] = useState<Note[]>([]);
  const [text, setText] = useState("");
  const [error, setError] = useState("");

  const call = useCallback(async (method = "GET", data?: unknown) => {
    setError("");
    try { setNotes(await api<Note[]>(`/api/projects/${project.id}/memory`, method, data)); return true; }
    catch (e) { setError((e as Error).message); return false; }
  }, [project.id]);
  useEffect(() => { call(); }, [call]);

  useEffect(() => {
    const key = (e: KeyboardEvent) => e.key === "Escape" && close();
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [close]);

  return (
    <div className="overlay" onClick={close}>
      <aside className="drawer" role="dialog" aria-label="Project notes" onClick={e => e.stopPropagation()}>
        <header><h2>Notes for {project.name}</h2><button className="btn icon" onClick={close} aria-label="Close"><X size={16} /></button></header>
        <p className="muted">What the agent remembers so it does not have to search again. Delete any that are wrong.</p>
        <ErrorNote text={error} />
        <ul>
          {notes.map(n => (
            <li key={n.id}><span>{n.text}</span>
              <button className="btn icon" aria-label="Delete note" onClick={() => call("DELETE", { id: n.id })}><Trash2 size={14} /></button></li>
          ))}
        </ul>
        {!notes.length && <p className="muted">No notes yet.</p>}
        <form onSubmit={async e => { e.preventDefault(); if (await call("POST", { text })) setText(""); }}>
          <input autoFocus value={text} onChange={e => setText(e.target.value)} maxLength={300} required aria-label="New note" placeholder="Loan form means appForm in app LK" />
          <button className="btn">Add note</button>
        </form>
      </aside>
    </div>
  );
}
