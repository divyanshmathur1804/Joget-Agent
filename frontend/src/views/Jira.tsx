import { useState, type FormEvent } from "react";
import { api } from "../api";
import { ErrorNote, Field, PageHead } from "../ui";

export interface JiraAccount { url: string; email: string }

export default function Jira({ account, reload }: { account: JiraAccount | null; reload: () => Promise<unknown> }) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function run(action: () => Promise<unknown>) {
    setError(""); setBusy(true);
    try { await action(); await reload(); } catch (e) { setError((e as Error).message); }
    setBusy(false);
  }

  return (
    <div className="page narrow">
      <PageHead title="Jira" sub="Optional. Work from ticket keys and post the result back as a comment you can edit." />
      <ErrorNote text={error} />
      {account ? (
        <div className="panel">
          <h2>Connected</h2>
          <p className="muted">{account.url}<br />{account.email}</p>
          <button className="btn" disabled={busy} onClick={() => confirm("Disconnect Jira?") && run(() => api("/api/jira", "DELETE", {}))}>Disconnect</button>
        </div>
      ) : (
        <form className="panel form-grid" onSubmit={(e: FormEvent<HTMLFormElement>) => {
          e.preventDefault();
          const data = Object.fromEntries(new FormData(e.currentTarget));
          run(() => api("/api/jira", "POST", data));
        }}>
          <Field label="Jira address"><input name="url" required placeholder="https://yourteam.atlassian.net" /></Field>
          <Field label="Atlassian email"><input name="email" type="email" required autoComplete="off" /></Field>
          <Field label="API token" hint={<>Create one without scopes at <a href="https://id.atlassian.com/manage-profile/security/api-tokens" target="_blank" rel="noreferrer">id.atlassian.com</a></>}>
            <input name="token" type="password" required autoComplete="off" />
          </Field>
          <div className="actions"><button className="btn primary" disabled={busy}>Connect Jira</button></div>
        </form>
      )}
    </div>
  );
}
