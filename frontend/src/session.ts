/* One live connection to the agent, for one chat. It stays open while you look at other
   screens and chats, so a running task and a waiting approval are not lost. It moves to
   another chat only when you send a message there. */
import { useCallback, useEffect, useRef, useState } from "react";
import type { Status, Task, TaskEvent } from "./types";

export interface Session {
  projectId: number | null;
  chatId: number | null;
  state: "idle" | "connecting" | "ready" | "closed";
  model: string;
  error: string;
  live: Task | null;          // the newest task sent over this connection
  busy: boolean;
  send: (projectId: number, chatId: number, text: string, ticket: string) => void;
  answer: (askId: string, ok: boolean) => void;
  close: () => void;
}

const PENDING = -1; // until the server says which id the new task has

function nextStatus(task: Task, event: TaskEvent): Status {
  if (event.type === "approve") return "waiting";
  if (event.type === "answer") return "running";
  if (event.type === "error" || (event.type === "done" && event.error)) return "failed";
  if (event.type === "done") {
    if (task.events.some(e => e.type === "saved" || e.type === "ran")) return "saved";
    return task.events.some(e => e.type === "answer" && !e.ok) ? "declined" : "done";
  }
  return task.status;
}

const add = (task: Task, event: TaskEvent): Task => {
  const next = { ...task, events: [...task.events, { at: Date.now() / 1000, ...event }] };
  return { ...next, status: nextStatus(next, event) };
};

export function useSession(): Session {
  const socket = useRef<WebSocket | null>(null);
  const target = useRef<{ chat: number | null; ready: boolean }>({ chat: null, ready: false });
  const [projectId, setProjectId] = useState<number | null>(null);
  const [chatId, setChatId] = useState<number | null>(null);
  const [state, setState] = useState<Session["state"]>("idle");
  const [model, setModel] = useState("");
  const [error, setError] = useState("");
  const [live, setLive] = useState<Task | null>(null);

  const close = useCallback(() => {
    const old = socket.current;
    socket.current = null;
    old?.close();
    target.current = { chat: null, ready: false };
    setProjectId(null); setChatId(null); setState("idle"); setLive(null); setError(""); setModel("");
  }, []);

  const connect = useCallback((project: number, chat: number, first: string) => {
    const old = socket.current;
    socket.current = null;
    old?.close();
    target.current = { chat, ready: false };
    setProjectId(project); setChatId(chat); setState("connecting"); setError(""); setModel("");
    const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
    socket.current = ws;
    ws.onopen = () => ws.send(JSON.stringify({ type: "connect", project_id: project, chat_id: chat }));
    ws.onclose = () => {
      if (socket.current !== ws) return;
      target.current.ready = false;
      setState("closed");
      setLive(task => task && (task.status === "running" || task.status === "waiting") ? { ...task, status: "stopped" } : task);
    };
    ws.onmessage = message => {
      if (socket.current !== ws) return;
      const { task_id, ...event } = JSON.parse(message.data);
      if (event.type === "connected") {
        target.current.ready = true;
        setState("ready"); setModel(event.model);
        ws.send(first);   // the message that started this connection
        return;
      }
      if (task_id === undefined) {            // about the connection, not a task
        if (event.type === "error") {
          setError(event.text);
          setLive(task => task?.id === PENDING ? null : task);
          // A connection that never became ready is no use: the next message makes a new one.
          if (!target.current.ready) { socket.current = null; ws.close(); setState("closed"); }
        }
        return;
      }
      setLive(task => {
        if (!task) return task;
        // A task started from a ticket key alone takes the ticket's summary as its title.
        const title = event.type === "ticket" && task.title === task.ticket ? event.summary : task.title;
        return add({ ...task, id: task_id, title }, event as TaskEvent);
      });
    };
  }, []);

  const send = useCallback((project: number, chat: number, text: string, ticket: string) => {
    setError("");
    setLive({ id: PENDING, title: text || ticket, ticket: ticket || null, status: "running",
              created: Date.now() / 1000, events: text ? [{ type: "request", text }] : [] });
    const message = JSON.stringify({ type: "task", text, ticket });
    const open = socket.current?.readyState === WebSocket.OPEN && target.current.ready && target.current.chat === chat;
    if (open) socket.current!.send(message);
    else connect(project, chat, message);
  }, [connect]);

  const answer = useCallback((id: string, ok: boolean) => {
    if (socket.current?.readyState !== WebSocket.OPEN) return;
    socket.current.send(JSON.stringify({ type: "answer", id, ok }));
    setLive(task => task && add(task, { type: "answer", id, ok }));
  }, []);

  useEffect(() => () => socket.current?.close(), []);

  const busy = !!live && (live.status === "running" || live.status === "waiting");
  return { projectId, chatId, state, model, error, live, busy, send, answer, close };
}
