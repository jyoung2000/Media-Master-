import { lazy, Suspense } from "react";
import { NavLink, Outlet, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, keys, type PublicSettings } from "../lib/api";

const SourcesCards = lazy(() => import("../components/SourcesCards"));

export const SETTINGS_SECTIONS = [
  { slug: "folders", label: "Folders" },
  { slug: "sources", label: "Sources" },
  { slug: "naming", label: "Naming" },
  { slug: "rules", label: "Rules" },
  { slug: "advanced", label: "Advanced" },
  { slug: "about", label: "About" },
];

export default function Settings() {
  return (
    <section>
      <h1>Settings</h1>
      <nav className="subnav" aria-label="Settings sections">
        {SETTINGS_SECTIONS.map((s) => (
          <NavLink key={s.slug} to={`/settings/${s.slug}`}>
            {s.label}
          </NavLink>
        ))}
      </nav>
      <Outlet />
    </section>
  );
}

export function SettingsSection() {
  const { section } = useParams();
  const meta = SETTINGS_SECTIONS.find((s) => s.slug === section);
  if (!meta) return <p className="muted">Unknown section.</p>;
  if (meta.slug === "advanced") return <Advanced />;
  if (meta.slug === "sources")
    return (
      <Suspense fallback={<p className="muted">Loading sources…</p>}>
        <SourcesCards />
      </Suspense>
    );
  return (
    <div>
      <h2>{meta.label}</h2>
      <p className="muted">Nothing to configure here yet.</p>
    </div>
  );
}

function Advanced() {
  const qc = useQueryClient();
  const { data } = useQuery({ queryKey: keys.settings, queryFn: () => api<PublicSettings>("/settings") });
  const save = useMutation({
    mutationFn: (dry_run: boolean) =>
      api<PublicSettings>("/settings", { method: "PATCH", body: JSON.stringify({ dry_run }) }),
    onSuccess: (s) => qc.setQueryData(keys.settings, s),
  });
  return (
    <div>
      <h2>Advanced</h2>
      <label className="check">
        <input
          type="checkbox"
          checked={data?.dry_run ?? true}
          disabled={!data || save.isPending}
          onChange={(e) => save.mutate(e.target.checked)}
        />
        Preview mode (dry run): show what would happen without moving, renaming or deleting anything.
      </label>
      {save.isError && <p className="error">{save.error.message}</p>}
    </div>
  );
}
