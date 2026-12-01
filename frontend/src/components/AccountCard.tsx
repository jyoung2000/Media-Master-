import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, keys, type Me, type SetupStatus } from "../lib/api";

/** Settings > Sign-in (user request 2026-11-30): a new install signs in with admin / admin, and
 *  this card is where the username and the password are changed. The current password is always
 *  asked for, so somebody at a borrowed screen cannot lock the owner out, and saving signs the
 *  other devices out. Changing it clears the warning shown while the default is still in use. */
export default function AccountCard() {
  const qc = useQueryClient();
  const me = useQuery({ queryKey: keys.me, queryFn: () => api<Me>("/auth/me") });
  const status = useQuery({ queryKey: keys.setup, queryFn: () => api<SetupStatus>("/setup") });
  const current = me.data?.username ?? "";
  const [username, setUsername] = useState<string | null>(null);
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [now, setNow] = useState("");
  const [note, setNote] = useState<string | null>(null);
  const name = username ?? current;

  const nameChanged = name.trim().length > 0 && name.trim() !== current;
  const mismatch = confirm.length > 0 && confirm !== password;
  const tooShort = password.length > 0 && password.length < 8;
  const nothingToDo = !nameChanged && password.length === 0;

  const save = useMutation({
    mutationFn: () =>
      api<{ username: string }>("/auth/account", {
        method: "PATCH",
        body: JSON.stringify({
          current_password: now,
          ...(nameChanged ? { username: name.trim() } : {}),
          ...(password ? { new_password: password } : {}),
        }),
      }),
    onSuccess: async (r) => {
      setPassword(""); setConfirm(""); setNow(""); setUsername(null);
      setNote(`Saved. You sign in as “${r.username}” from now on, and your other devices were signed out.`);
      await qc.invalidateQueries({ queryKey: keys.me });
      await qc.invalidateQueries({ queryKey: keys.setup });
    },
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    setNote(null);
    if (!nothingToDo && !mismatch && !tooShort && now) save.mutate();
  };

  return (
    <section className="mm-card" aria-labelledby="h-account">
      <div>
        <h2 id="h-account">Sign-in</h2>
        <p className="mm-muted">The username and password you use to open mediaMaster. There is one account.</p>
      </div>
      {status.data?.default_credentials && (
        <p className="mm-warn" role="status">
          You are still signing in with the default <strong>admin</strong> / <strong>admin</strong>.
          Anyone who can reach this app can open it. Change it here.
        </p>
      )}
      <form className="mm-account" onSubmit={submit}>
        <label className="mm-field">
          Username
          <input className="mm-input" autoComplete="username" value={name}
            onChange={(e) => setUsername(e.target.value)} />
        </label>
        <label className="mm-field">
          New password <span className="mm-note">Leave both boxes empty to keep the password you have. At least 8 characters.</span>
          <input className="mm-input" type="password" autoComplete="new-password" value={password}
            onChange={(e) => setPassword(e.target.value)} />
        </label>
        <label className="mm-field">
          New password again
          <input className="mm-input" type="password" autoComplete="new-password" value={confirm}
            onChange={(e) => setConfirm(e.target.value)} />
        </label>
        <label className="mm-field">
          Your current password <span className="mm-note">Needed to save any change.</span>
          <input className="mm-input" type="password" autoComplete="current-password" value={now}
            onChange={(e) => setNow(e.target.value)} required />
        </label>
        {tooShort && <p className="error" role="alert">A password needs at least 8 characters.</p>}
        {mismatch && <p className="error" role="alert">The two new passwords are not the same.</p>}
        {save.isError && <p className="error" role="alert">{save.error.message}</p>}
        {note && <p className="mm-saved" role="status">{note}</p>}
        <div className="mm-account-do">
          <button type="submit" className="btn-primary"
            disabled={save.isPending || nothingToDo || mismatch || tooShort || !now}>
            {save.isPending ? "Saving…" : "Save sign-in"}
          </button>
          {nothingToDo && <span className="mm-note">Change the username or type a new password first.</span>}
        </div>
      </form>
    </section>
  );
}
