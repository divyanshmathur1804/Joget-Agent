import { ChevronRight, Plus, Search, Trash2 } from "lucide-react";
import { useState } from "react";
import type { App_, Chat, ChatSummary } from "../types";
import { Badge, when } from "../ui";

const GENERAL: App_ = { id: "", name: "General" };

export default function Sidebar({ apps, chats, current, loading, pick, start, remove }: {
  apps: App_[]; chats: ChatSummary[]; current: Chat | null; loading: boolean;
  pick: (chat: ChatSummary) => void; start: (app: App_) => void; remove: (chat: ChatSummary) => void;
}) {
  const [filter, setFilter] = useState("");
  const [opened, setOpened] = useState<Record<string, boolean>>({});

  // Apps with chats come first, most recently used on top. Apps Joget no longer lists keep their chats.
  const known = new Map([GENERAL, ...apps].map(a => [a.id, a]));
  chats.forEach(c => { if (!known.has(c.app_id)) known.set(c.app_id, { id: c.app_id, name: c.app_name || c.app_id }); });
  const recent = [...new Set(chats.map(c => c.app_id))];
  const ordered = [...new Set(["", ...recent, ...known.keys()])].map(id => known.get(id)!);
  const needle = filter.trim().toLowerCase();
  const matches = (text: string) => text.toLowerCase().includes(needle);

  return (
    <aside className="apps">
      <label className="search"><Search size={14} aria-hidden />
        <input value={filter} onChange={e => setFilter(e.target.value)} placeholder="Search apps and chats" aria-label="Search apps and chats" />
      </label>
      <ul>
        {ordered.map(app => {
          const own = chats.filter(c => c.app_id === app.id);
          const appMatches = !needle || matches(`${app.name} ${app.id}`);
          const shown = appMatches ? own : own.filter(c => matches(c.title));
          if (!appMatches && !shown.length) return null;
          const open = needle && shown.length ? true : opened[app.id] ?? (current?.app_id === app.id || recent[0] === app.id);
          return (
            <li key={app.id || "general"}>
              <div className={current?.app_id === app.id && current.id === null ? "app on" : "app"}>
                <button className="app-name" aria-expanded={open} onClick={() => setOpened({ ...opened, [app.id]: !open })}>
                  <ChevronRight size={14} className={open ? "turn-down" : ""} aria-hidden />
                  <span><b>{app.name}</b><small>{app.id || "Not about one app"}</small></span>
                  {!!own.length && <i>{own.length}</i>}
                </button>
                <button className="btn icon" aria-label={`New chat in ${app.name}`} title="New chat"
                        onClick={() => { setOpened({ ...opened, [app.id]: true }); start(app); }}><Plus size={15} /></button>
              </div>
              {open && (
                <ul>
                  {shown.map(chat => (
                    <li key={chat.id} className={current?.id === chat.id ? "chat on" : "chat"}>
                      <button onClick={() => pick(chat)}>
                        <span className="title">{chat.title || "New chat"}</span>
                        <span className="meta">{chat.status && <Badge status={chat.status} />}<time>{when(chat.updated)}</time></span>
                      </button>
                      <button className="btn icon del-chat" aria-label="Delete chat" title="Delete chat" onClick={() => remove(chat)}><Trash2 size={13} /></button>
                    </li>
                  ))}
                  {!shown.length && <li className="none">No chats yet</li>}
                </ul>
              )}
            </li>
          );
        })}
      </ul>
      {loading && <p className="muted pad">Reading apps from Joget</p>}
    </aside>
  );
}
