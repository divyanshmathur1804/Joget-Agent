import { CalendarDays, FolderCog, LogOut, MessagesSquare, Ticket } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { api } from "./api";
import { useSession } from "./session";
import type { Project } from "./types";
import Auth from "./views/Auth";
import Jira, { type JiraAccount } from "./views/Jira";
import Projects from "./views/Projects";
import Timesheet from "./views/Timesheet";
import Workspace from "./views/Workspace";

const PAGES = [
  { key: "chats", label: "Chats", icon: MessagesSquare },
  { key: "projects", label: "Projects", icon: FolderCog },
  { key: "timesheet", label: "Timesheet", icon: CalendarDays },
  { key: "jira", label: "Jira", icon: Ticket },
] as const;
type Page = (typeof PAGES)[number]["key"];

const pageFromHash = (): Page => PAGES.find(p => `#${p.key}` === location.hash)?.key ?? "chats";

export default function App() {
  const [signedIn, setSignedIn] = useState<boolean | null>(null);
  const [projects, setProjects] = useState<Project[]>([]);
  const [jira, setJira] = useState<JiraAccount | null>(null);
  const [page, setPage] = useState<Page>(pageFromHash);
  const session = useSession();
  const [projectId, setProjectId] = useState<number | null>(() => {
    try { return Number(localStorage.getItem("project")) || null; } catch { return null; }
  });
  const project = projects.find(p => p.id === projectId) ?? (projects.length === 1 ? projects[0] : null);

  const reload = useCallback(async () => {
    try {
      const list = await api<Project[]>("/api/projects");
      setProjects(list);
      setSignedIn(true);
      setJira(await api<JiraAccount | null>("/api/jira").catch(() => null));
      return list;
    } catch {
      setSignedIn(false);
      return [];
    }
  }, []);

  useEffect(() => {
    reload().then(list => { if (!list.length && !location.hash) location.hash = "projects"; });
    const changed = () => setPage(pageFromHash());
    window.addEventListener("hashchange", changed);
    return () => window.removeEventListener("hashchange", changed);
  }, [reload]);

  const go = (next: Page) => { location.hash = next; setPage(next); };

  const open = (next: Project) => {
    setProjectId(next.id);
    try { localStorage.setItem("project", String(next.id)); } catch { /* not kept */ }
    go("chats");
  };

  if (signedIn === null) return <div className="boot">Loading</div>;
  if (!signedIn) return <Auth onDone={() => reload().then(list => go(list.length ? "chats" : "projects"))} />;

  return (
    <div className="shell">
      <nav className="side" aria-label="Main">
        <div className="brand"><span className="mark" aria-hidden><i /><i /><i /></span>Joget Agent</div>
        {PAGES.map(({ key, label, icon: Icon }) => (
          <button key={key} className={page === key ? "nav on" : "nav"} aria-current={page === key ? "page" : undefined}
                  onClick={() => go(key)}>
            <Icon size={17} aria-hidden /><span>{label}</span>
            {key === "chats" && session.live?.status === "waiting" && <b className="dot" title="Waiting for your approval" />}
          </button>
        ))}
        <div className="side-foot">
          <button className="nav" onClick={async () => { session.close(); await api("/api/logout", "POST", {}); setSignedIn(false); }}>
            <LogOut size={17} aria-hidden /><span>Log out</span>
          </button>
        </div>
      </nav>
      <main>
        {/* Kept mounted, so your place and an unsent draft survive a visit to another screen. */}
        <div className="keep" hidden={page !== "chats"}>
          <Workspace key={project?.id ?? 0} project={project} projects={projects} session={session} jiraOn={!!jira} open={open} go={() => go("projects")} />
        </div>
        {page === "projects" && <Projects projects={projects} session={session} reload={reload} open={open} />}
        {page === "timesheet" && <Timesheet projects={projects} />}
        {page === "jira" && <Jira account={jira} reload={reload} />}
      </main>
    </div>
  );
}
