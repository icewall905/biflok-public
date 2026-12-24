import { useState, type FormEvent } from "react";
import { api } from "../lib/api";
import type { User } from "../lib/types";
import { BrandMark } from "../shell/brand";

export function SignIn({ onSignIn, activated }: { onSignIn: (user: User) => void; activated?: string }) {
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setProblem("");
    try {
      onSignIn(await api<User>("/login", Object.fromEntries(form)));
    } catch (error) {
      setProblem(String((error as Error).message));
    } finally {
      setBusy(false);
    }
  }
  return <main className="signin">
    <div className="signin-title"><BrandMark /><span>Biflok</span></div>
    <h1>Sign in</h1>
    {activated && <p role="status">Your account is active. Sign in with your new password.</p>}
    <form onSubmit={submit}>
      <label>Username<input name="username" defaultValue={activated} autoComplete="username" maxLength={128} required /></label>
      <label>Password<input type="password" name="password" autoComplete="current-password" maxLength={512} required /></label>
      {problem && <p className="error" role="alert">{problem}</p>}
      <button className="action" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
    </form>
  </main>;
}
