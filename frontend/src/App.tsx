import { lazy } from "react";
import { useQuery } from "@tanstack/react-query";
import { Navigate, Route, Routes } from "react-router-dom";
import { ApiError, api, keys, type Me } from "./lib/api";
import { Layout } from "./components/Layout";
import Login from "./pages/Login";
import Setup from "./pages/Setup";

const Home = lazy(() => import("./pages/Home"));
const Sorted = lazy(() => import("./pages/Sorted"));
const Duplicates = lazy(() => import("./pages/Duplicates"));
const Activity = lazy(() => import("./pages/Activity"));
const Settings = lazy(() => import("./pages/Settings"));
const SettingsSection = lazy(() => import("./pages/Settings").then((m) => ({ default: m.SettingsSection })));

export default function App() {
  const setup = useQuery({ queryKey: keys.setup, queryFn: () => api<{ needs_setup: boolean }>("/setup") });
  const me = useQuery({
    queryKey: keys.me,
    queryFn: () => api<Me>("/auth/me"),
    enabled: setup.data?.needs_setup === false,
    retry: (n, err) => !(err instanceof ApiError && err.status === 401) && n < 2,
  });

  if (setup.isPending) return <p className="center muted">Loading…</p>;
  if (setup.isError) return <p className="center error">mediamaster is not reachable. {setup.error.message}</p>;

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
    <Routes>
      <Route path="/login" element={<Navigate to="/" replace />} />
      <Route path="/setup" element={<Setup />} />
      <Route element={<Layout username={me.data.username} />}>
        <Route index element={<Home />} />
        <Route path="sorted" element={<Sorted />} />
        <Route path="duplicates" element={<Duplicates />} />
        <Route path="activity" element={<Activity />} />
        <Route path="settings" element={<Settings />}>
          <Route index element={<Navigate to="folders" replace />} />
          <Route path=":section" element={<SettingsSection />} />
        </Route>
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
