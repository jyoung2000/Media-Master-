import { lazy, Suspense } from "react";
import { useQuery } from "@tanstack/react-query";
import { Navigate, Route, Routes } from "react-router-dom";
import { ApiError, api, keys, type Me } from "./lib/api";
import { useLiveUpdates } from "./lib/events";
import Login from "./pages/Login";
import Setup from "./pages/Setup";
import { SaySoProvider } from "./components/SaySo";

// UI_SPEC v3 §1: four screens, Browse (/), Compress (/compress), History (/history) and
// Settings (/settings);
// routes are code-split.
const Browse = lazy(() => import("./pages/Browse"));
const Compress = lazy(() => import("./pages/Compress"));
const History = lazy(() => import("./pages/History"));
const Settings = lazy(() => import("./pages/Settings"));

export default function App() {
  const setup = useQuery({ queryKey: keys.setup, queryFn: () => api<{ needs_setup: boolean }>("/setup") });
  const me = useQuery({
    queryKey: keys.me,
    queryFn: () => api<Me>("/auth/me"),
    enabled: setup.data?.needs_setup === false,
    retry: (n, err) => !(err instanceof ApiError && err.status === 401) && n < 2,
  });
  useLiveUpdates(me.isSuccess);

  if (setup.isPending) return <p className="center muted">Loading…</p>;
  if (setup.isError) return <p className="center error">mediaMaster is not reachable. {setup.error.message}</p>;

  if (setup.data.needs_setup) {
    return (
      <Routes>
        <Route path="/setup" element={<Setup />} />
        <Route path="*" element={<Navigate to="/setup" replace />} />
      </Routes>
    );
  }
  if (me.isPending) return <p className="center muted">Loading…</p>;
  if (me.isError) {
    return (
      <Routes>
        <Route path="/login" element={<Login />} />
        <Route path="*" element={<Navigate to="/login" replace />} />
      </Routes>
    );
  }
  return (
    <SaySoProvider>
    <Suspense fallback={<p className="center muted">Loading…</p>}>
      <Routes>
        <Route path="/login" element={<Navigate to="/" replace />} />
        <Route path="/setup" element={<Setup />} />
        <Route index element={<Browse />} />
        <Route path="compress" element={<Compress />} />
        <Route path="history" element={<History />} />
        <Route path="settings" element={<Settings />} />
        <Route path="settings/:section" element={<Settings />} />
        {/* The earlier destinations are status views now (UI_SPEC §1). */}
        <Route path="sorted" element={<Navigate to="/?view=sorted" replace />} />
        <Route path="duplicates" element={<Navigate to="/?view=duplicates" replace />} />
        <Route path="activity" element={<Navigate to="/history" replace />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </Suspense>
    </SaySoProvider>
  );
}
