export interface Project {
  id: number; name: string; url: string; username: string;
  allow_write: boolean; allow_run: boolean; allow_deploy: boolean; allow_users: boolean;
}

export type Status = "running" | "waiting" | "saved" | "done" | "declined" | "failed" | "stopped";

export interface TaskSummary { id: number; title: string; ticket: string | null; status: Status; created: number }

export type TaskEvent = { at?: number } & (
  | { type: "request"; text: string }
  | { type: "ticket"; key: string; summary: string; text: string; cut_off: boolean }
  | { type: "step"; text: string; detail?: string }
  | { type: "text"; text: string }
  | { type: "approve"; id: string; diff: string; cut_off: boolean }
  | { type: "answer"; id: string; ok: boolean }
  | { type: "saved"; verified: boolean; backup: string | null; where: string | null }
  | { type: "ran"; action: string; case: string }
  | { type: "draft"; key: string; saved: number; comment: string }
  | { type: "done"; error: boolean; cost: number | null }
  | { type: "error"; text: string }
);

export interface Task extends TaskSummary { events: TaskEvent[] }

export interface App_ { id: string; name: string }
export interface ChatSummary { id: number; app_id: string; app_name: string; title: string; updated: number; status: Status | null }
export interface Chat { id: number | null; app_id: string; app_name: string; title: string } // id null: nothing sent yet
