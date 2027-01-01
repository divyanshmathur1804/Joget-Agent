import { ArrowUp } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import type { Session } from "../session";

export default function Composer({ session, sending, elsewhere, jiraOn, value, onChange, onSend }: {
  session: Session; sending: boolean; elsewhere: boolean; jiraOn: boolean; value: string;
  onChange: (v: string) => void; onSend: (text: string, ticket: string) => void;
}) {
  const [ticket, setTicket] = useState("");
  const [warn, setWarn] = useState("");
  const box = useRef<HTMLTextAreaElement>(null);
  const ready = !session.busy && !sending;

  useEffect(() => { if (value) box.current?.focus(); setWarn(""); }, [value]);

  function submit(event?: FormEvent) {
    event?.preventDefault();
    const text = value.trim(), key = jiraOn ? ticket.trim().toUpperCase() : "";
    if (!ready || (!text && !key)) return;
    if (/<(name|topic|old label|new label|form|process|step|condition|api name)>/.test(text)) {
      setWarn("Replace the words in < > with your own names first.");
      return;
    }
    onSend(text, key);
    setTicket("");
  }

  return (
    <form className="composer" onSubmit={submit}>
      <div className="composer-box">
        {jiraOn && <input className="ticket" value={ticket} onChange={e => setTicket(e.target.value)} placeholder="Ticket" aria-label="Jira ticket key (optional)" />}
        <textarea ref={box} rows={2} value={value} onChange={e => onChange(e.target.value)} aria-label="Describe the change"
          placeholder={elsewhere ? "The agent is busy in another chat" : session.busy ? "The agent is working" : "Message the agent"}
          onKeyDown={e => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); submit(); } }} />
        <button className="btn primary send" disabled={!ready || (!value.trim() && !ticket.trim())} aria-label="Send"><ArrowUp size={18} /></button>
      </div>
      <p className={warn ? "hint warn-text" : "hint"}>
        {warn || `Enter sends, Shift+Enter adds a line. What the agent reads is sent to ${session.model === "OpenAI" ? "OpenAI" : session.model ? "Anthropic" : "your AI provider"}.`}
      </p>
    </form>
  );
}
