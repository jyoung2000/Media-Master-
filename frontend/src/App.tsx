import { lazy, Suspense } from "react";
import { useQuery } from "@tanstack/react-query";
import { Navigate, Route, Routes, useSearchParams } from "react-router-dom";
import { ApiError, api, keys, type Me, type SetupStatus } from "./lib/api";
import { useLiveUpdates } from "./lib/events";
import Login from "./pages/Login";
import Setup from "./pages/Setup";
import { BulkConfirmProvider } from "./components/BulkConfirm";
import { SaySoProvider } from "./components/SaySo";
import { Shell } from "./components/Shell";

// All signed-in tabs, including Shared Links, live inside one
// shell (header, sub-header, activity bar). Each tab is a lazy chunk.
const SharedLinks = lazy(() => import("./pages/SharedLinks"));
const Browse = lazy(() => import("./pages/Browse"));
const Discover = lazy(() => import("./pages/Discover"));
const History = lazy(() => import("./pages/History"));
const Settings = lazy(() => import("./pages/Settings"));

/** `/compress` and its old `?tab=images` now live in Files (UI_SPEC v4 §1). */
function CompressRedirect() {
  const [params] = useSearchParams();
  const kind = params.get("tab") === "images" ? "image" : "video";
  return <Navigate to={`/?view=compress&kind=${kind}`} replace />;
}

export default function App() {
  const setup = useQuery({ queryKey: keys.setup, queryFn: () => api<SetupStatus>("/setup") });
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
    <BulkConfirmProvider><SaySoProvider>
      <Suspense fallback={<p className="center muted">Loading…</p>}>
        <Routes>
          <Route path="/login" element={<Navigate to="/" replace />} />
          <Route path="/setup" element={<Setup />} />
          <Route element={<Shell />}>
            <Route index element={<Browse />} />
            <Route path="discover" element={<Discover />} />
            <Route path="history" element={<History />} />
            <Route path="shares" element={<SharedLinks />} />
            <Route path="settings" element={<Settings />} />
            <Route path="settings/:section" element={<Settings />} />
            {/* The earlier destinations (UI_SPEC v4 §1). */}
            <Route path="compress" element={<CompressRedirect />} />
            <Route path="quarantine" element={<Navigate to="/?view=quarantine" replace />} />
            <Route path="sorted" element={<Navigate to="/?view=sorted" replace />} />
            <Route path="duplicates" element={<Navigate to="/?view=duplicates" replace />} />
            <Route path="activity" element={<Navigate to="/history" replace />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Route>
        </Routes>
      </Suspense>
    </SaySoProvider></BulkConfirmProvider>
  );
}
