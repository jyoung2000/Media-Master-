import { Link } from "react-router-dom";

export function Brand() {
  return (
    <Link className="brand" to="/?view=all" aria-label="mediaMaster – All files" title="All files">
      <svg aria-hidden="true" width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="var(--accent)"
        strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" />
        <path d="M10 11v5l4-2.5z" />
      </svg>
      mediaMaster
    </Link>
  );
}
