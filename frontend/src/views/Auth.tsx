import { useState, type FormEvent } from "react";
import { api } from "../api";
import { ErrorNote, Field } from "../ui";

export default function Auth({ onDone }: { onDone: () => void }) {
  const [create, setCreate] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    try {
      await api(create ? "/api/signup" : "/api/login", "POST", { email: form.get("email"), password: form.get("password") });
      onDone();
    } catch (e) { setError((e as Error).message); }
  }

  return (
    <div className="auth">
      <section className="auth-side">
        <div className="brand"><span className="mark" aria-hidden><i /><i /><i /></span>Joget Agent</div>
        <h1>Describe the change. Check it. Save it.</h1>
        <ol>
          <li><strong>Investigate</strong>The agent finds the app, form or process you mean.</li>
          <li><strong>Approve</strong>You see every line before anything is written.</li>
          <li><strong>Verify</strong>The saved result is read back from Joget.</li>
        </ol>
      </section>
      <form className="auth-form" onSubmit={submit}>
        <h2>{create ? "Create your account" : "Log in"}</h2>
        <p className="muted">This is for Joget Agent, not your Joget login. It stays on this computer.</p>
        <ErrorNote text={error} />
        <Field label="Email"><input name="email" type="email" required autoComplete="username" /></Field>
        <Field label="Password" hint={create ? "At least 8 characters" : undefined}>
          <input name="password" type="password" required minLength={8} autoComplete={create ? "new-password" : "current-password"} />
        </Field>
        <button className="btn primary wide">{create ? "Create account" : "Log in"}</button>
        <button type="button" className="btn link" onClick={() => { setCreate(!create); setError(""); }}>
          {create ? "I already have an account" : "Create an account"}
        </button>
      </form>
    </div>
  );
}
