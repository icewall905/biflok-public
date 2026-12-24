import { useState, type FormEvent } from "react";
import { api } from "../lib/api";
import { BrandMark } from "../shell/brand";

export function InviteSignUp({ token, onFinish }: { token: string; onFinish: (username?: string) => void }) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setProblem("");
    try {
      const account = await api<{ username: string }>("/accounts/accept", { token, password: form.get("password") });
      onFinish(account.username);
    } catch (error) {
      setProblem((error as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return <main className="signin">
    <div className="signin-title"><BrandMark /><span>Biflok</span></div>
    <h1>Accept your invite</h1>
    <p className="helper">Choose a password with at least 16 characters.</p>
    <form onSubmit={submit}>
      <label>New password<input type="password" name="password" autoComplete="new-password"
        minLength={16} maxLength={512} required disabled={busy} /></label>
      {problem && <p className="error" role="alert">{problem}</p>}
      <button className="action" disabled={busy}>{busy ? "Activating…" : "Activate account"}</button>
      <button type="button" className="secondary" disabled={busy} onClick={() => onFinish()}>Back to Biflok</button>
    </form>
  </main>;
}
