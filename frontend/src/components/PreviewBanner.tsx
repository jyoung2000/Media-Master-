import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api, keys, type PublicSettings } from "../lib/api";

/** Visible whenever preview (dry-run) is on. Defaults to on (SPEC §13.4). */
export function PreviewBanner() {
  const { data } = useQuery({
    queryKey: keys.settings,
    queryFn: () => api<PublicSettings>("/settings"),
    staleTime: Infinity,
  });
  // Fail safe: show the banner until the server says preview is off.
  if (data && !data.dry_run) return null;
  return (
    <div className="preview-banner" role="status">
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} aria-hidden="true">
        <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z" />
        <circle cx="12" cy="12" r="3" />
      </svg>
      <span>
        <strong>Preview mode is on.</strong> Nothing is moved, renamed or deleted; mediamaster only shows what it
        would do.
      </span>
      <Link to="/settings/advanced">Change</Link>
    </div>
  );
}
