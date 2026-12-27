import { FolderIcon } from "../components/Explorer";
import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { api, keys, type SetupStatus } from "../lib/api";

export default function Login() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  // A new install signs in with admin / admin, so say so until that sign-in is changed.
  const status = useQuery({ queryKey: keys.setup, queryFn: () => api<SetupStatus>("/setup") });
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const login = useMutation({
    mutationFn: () => api<void>("/auth/login", { method: "POST", body: JSON.stringify({ username, password }) }),
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: keys.me });
      navigate("/", { replace: true });
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    login.mutate();
  };
  return (
    <div className="center login-screen">
      <form className="card" onSubmit={submit}>
        <FolderIcon brand />
        <h1>Sign in to mediaMaster</h1>
        {status.data?.default_credentials && (
          <p className="mm-note" role="status">
            This install still has its first sign-in: <strong>admin</strong> and <strong>admin</strong>.
            Change it in Settings once you are in.
          </p>
        )}
        <label>
          Username
          <input autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} required autoFocus />
        </label>
        <label>
          Password
          <input
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
          />
        </label>
        {login.isError && (
          <p className="error" role="alert">
            {login.error.message}
          </p>
        )}
        <button type="submit" disabled={login.isPending}>
          {login.isPending ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </div>
  );
}
