export async function api<T = any>(path: string, method = "GET", data?: unknown): Promise<T> {
  const reply = await fetch(path, {
    method,
    headers: { "Content-Type": "application/json" },
    body: data ? JSON.stringify(data) : undefined,
  });
  const result = await reply.json().catch(() => ({ error: "Something went wrong." }));
  if (!reply.ok) throw new Error(result.error || "Something went wrong.");
  return result as T;
}

// What to do about an error, matched on its words.
const FIXES: [RegExp, string][] = [
  [/refused the connection|credentials/i, "Check the Joget address, username and password. The address usually ends in /jw."],
  [/could not reach/i, "Check that the address opens in your browser, and that any VPN you need is on."],
  [/wrong email or password/i, "Check the spelling, or create an account if you are new."],
  [/already has an account/i, "Log in instead."],
  [/jira refused|does not exist or you do not have access/i, "Check that the ticket opens in your browser with the same Jira site and email."],
  [/ANTHROPIC|OPENAI|api key|credit|quota|rate limit|overloaded|authentication/i, "Check the API key in .env and the balance of the account it belongs to."],
  [/agent stopped/i, "Reconnect to the project and try again."],
];
export const fixFor = (text: string) => FIXES.find(([pattern]) => pattern.test(text))?.[1];
