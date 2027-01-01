import { AlertTriangle } from "lucide-react";
import type { ReactNode } from "react";
import { fixFor } from "./api";
import { STATUS_LABEL } from "./pipeline";
import type { Status } from "./types";

export const Badge = ({ status }: { status: Status }) =>
  <span className={`badge badge-${status}`}>{STATUS_LABEL[status]}</span>;

export function ErrorNote({ text }: { text: string }) {
  if (!text) return null;
  const fix = fixFor(text);
  return (
    <div className="alert" role="alert">
      <AlertTriangle size={16} aria-hidden />
      <div><strong>{text}</strong>{fix && <p>{fix}</p>}</div>
    </div>
  );
}

export const Field = ({ label, hint, children }: { label: string; hint?: ReactNode; children: ReactNode }) =>
  <label className="field"><span>{label}</span>{children}{hint && <small>{hint}</small>}</label>;

export function PageHead({ title, sub, children }: { title: string; sub?: string; children?: ReactNode }) {
  return (
    <header className="page-head">
      <div><h1>{title}</h1>{sub && <p>{sub}</p>}</div>
      {children}
    </header>
  );
}

export const when = (seconds: number) => {
  const date = new Date(seconds * 1000);
  const today = date.toDateString() === new Date().toDateString();
  return today ? date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
               : date.toLocaleDateString([], { day: "numeric", month: "short" });
};
