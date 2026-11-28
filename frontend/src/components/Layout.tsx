import { NavLink, Outlet, useNavigate } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Suspense } from "react";
import { api } from "../lib/api";
import { useLiveUpdates } from "../lib/events";
import { ProgressHeader } from "./ProgressHeader";
import { PreviewBanner } from "./PreviewBanner";

const NAV = [
  { to: "/", label: "Home", end: true },
  { to: "/sorted", label: "Sorted" },
  { to: "/duplicates", label: "Duplicates" },
  { to: "/activity", label: "Activity" },
  { to: "/settings", label: "Settings" },
];

export function Layout({ username }: { username: string }) {
  useLiveUpdates(true);
  const qc = useQueryClient();
  const navigate = useNavigate();
  const logout = useMutation({
    mutationFn: () => api<void>("/auth/logout", { method: "POST" }),
    onSettled: () => {
      qc.clear();
      navigate("/login", { replace: true });
    },
  });

  return (
    <div className="shell">
      <header className="topbar">
        <span className="brand">mediamaster</span>
        <nav aria-label="Main">
          {NAV.map((n) => (
            <NavLink key={n.to} to={n.to} end={n.end}>
              {n.label}
            </NavLink>
          ))}
        </nav>
        <span className="user">
          {username}
          <button type="button" className="link" onClick={() => logout.mutate()} disabled={logout.isPending}>
            Sign out
          </button>
        </span>
      </header>
      <PreviewBanner />
      <ProgressHeader />
      <main>
        <Suspense fallback={<p className="muted">Loading…</p>}>
          <Outlet />
        </Suspense>
      </main>
    </div>
  );
}
