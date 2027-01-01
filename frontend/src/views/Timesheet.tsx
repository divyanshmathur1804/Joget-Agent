import { Download } from "lucide-react";
import { useState, type FormEvent } from "react";
import { api } from "../api";
import type { Project } from "../types";
import { ErrorNote, Field, PageHead } from "../ui";

interface Row { date: string; task: string; hours: number | null; off: boolean }

const remembered = () => { try { return localStorage.getItem("sheet-name") ?? ""; } catch { return ""; } };
const thisMonth = () => { const n = new Date(); return `${n.getFullYear()}-${String(n.getMonth() + 1).padStart(2, "0")}`; };

export default function Timesheet({ projects }: { projects: Project[] }) {
  const [rows, setRows] = useState<Row[] | null>(null);
  const [query, setQuery] = useState("");
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const next = new URLSearchParams(data as unknown as Record<string, string>).toString();
    try { localStorage.setItem("sheet-name", String(data.get("name"))); } catch { /* not kept */ }
    setError("");
    try { setRows(await api<Row[]>(`/api/timesheet?${next}`)); setQuery(next); }
    catch (e) { setError((e as Error).message); setRows(null); }
  }

  const total = (date: string) => rows!.filter(r => r.date === date).reduce((sum, r) => sum + (r.hours ?? 0), 0);

  return (
    <div className="page">
      <PageHead title="Timesheet" sub="Built from saved changes and Jira tickets. A day with work is 8 hours, split across its tasks." />
      <ErrorNote text={error} />
      <form className="panel sheet-form" onSubmit={submit} onChange={() => setRows(null)}>
        <Field label="Month"><input name="month" type="month" required defaultValue={thisMonth()} /></Field>
        <Field label="Project">
          <select name="project"><option value="">All projects</option>{projects.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}</select>
        </Field>
        <Field label="Your name"><input name="name" required maxLength={31} defaultValue={remembered()} autoComplete="name" /></Field>
        <Field label="Holidays" hint="Day numbers, such as 25"><input name="holidays" inputMode="numeric" autoComplete="off" /></Field>
        <button className="btn primary">Show timesheet</button>
      </form>

      {rows && (
        <div className="panel flush">
          <header className="table-head">
            <div>
              <h2>{rows.reduce((sum, r) => sum + (r.hours ?? 0), 0)} hours</h2>
              {!rows.some(r => r.hours) && <p className="muted">Nothing recorded for this month. You can still download the blank sheet.</p>}
            </div>
            <a className="btn" href={`/api/timesheet?${query}&format=xlsx`}><Download size={16} />Download Excel</a>
          </header>
          <div className="scroll-x">
            <table className="sheet">
              <thead><tr><th>Date</th><th>Task details</th><th>Hours</th><th>Total</th></tr></thead>
              <tbody>
                {rows.map((r, i) => (
                  <tr key={i} className={r.off ? "off" : ""}>
                    <td>{rows[i - 1]?.date === r.date ? "" : new Date(`${r.date}T00:00`).toLocaleDateString([], { day: "2-digit", month: "short", weekday: "short" })}</td>
                    <td>{r.task}</td>
                    <td className="num">{r.hours ?? ""}</td>
                    <td className="num">{rows[i + 1]?.date === r.date ? "" : total(r.date) || ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
