import type { UiStatus } from "../lib/api";

/** UI_SPEC §2 statuses: a word with its own color and icon, never color alone. SPEC §11.2 maps
 * the internal states; a file in a duplicate pair shows Duplicate; Intentional skips are not failures. */
export const STATUS: Record<UiStatus, { label: string; meaning: string }> = {
  sorted: { label: "Sorted", meaning: "In the library" },
  ready: { label: "Ready", meaning: "Matched; will be sorted (or would be, in preview)" },
  waiting: { label: "Waiting", meaning: "Found, not yet processed" },
  needs_you: { label: "Needs you", meaning: "A question only you can answer" },
  duplicate: { label: "Duplicate", meaning: "A second copy; both are kept until you decide" },
  left_alone: { label: "Left in place", meaning: "Intentionally skipped or identified as an extra" },
  problem: { label: "Problem", meaning: "Failed; the reason is shown in plain words" },
};

const PATHS: Record<UiStatus, string> = {
  waiting: "M12 7v5l3 2M12 21a9 9 0 1 1 0-18 9 9 0 0 1 0 18z",
  ready: "M8 12l3 3 5-6M12 21a9 9 0 1 1 0-18 9 9 0 0 1 0 18z",
  needs_you: "M9.5 9a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .9-1 1.6V14M12 17.5v.01M12 21a9 9 0 1 1 0-18 9 9 0 0 1 0 18z",
  sorted: "M4 7l8-4 8 4v10l-8 4-8-4zM8.5 12l2.5 2.5 4.5-5",
  duplicate: "M8 8h11v11H8zM5 16V5h11",
  left_alone: "M5 12h14M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0-18",
  problem: "M12 4l9 16H3zM12 10v4M12 17v.01",
};

export function StatusChip({ status }: { status: UiStatus }) {
  return (
    <span className={`chip chip-${status}`}>
      <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2.4}
        strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d={PATHS[status]} />
      </svg>
      {STATUS[status].label}
    </span>
  );
}
