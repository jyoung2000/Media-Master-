/** SPEC §11.2 status language: each word has its own icon and color, never color alone. */

export type StatusWord = "waiting" | "ready" | "needs_you" | "sorted" | "problem" | "skipped";

export const STATUS: Record<StatusWord, { label: string; meaning: string }> = {
  waiting: { label: "Waiting", meaning: "Found, not yet processed" },
  ready: { label: "Ready", meaning: "Matched; will be sorted (or would be, in preview)" },
  needs_you: { label: "Needs you", meaning: "A question only you can answer" },
  sorted: { label: "Sorted", meaning: "In the library" },
  problem: { label: "Problem", meaning: "Failed; the reason is shown in plain words" },
  skipped: { label: "Skipped", meaning: "Deliberately left alone; the reason is shown" },
};

const PATHS: Record<StatusWord, string> = {
  waiting: "M12 7v5l3 2M12 21a9 9 0 1 1 0-18 9 9 0 0 1 0 18z",
  ready: "M8 12l3 3 5-6M12 21a9 9 0 1 1 0-18 9 9 0 0 1 0 18z",
  needs_you: "M9.5 9a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .9-1 1.6V14M12 17.5v.01M12 21a9 9 0 1 1 0-18 9 9 0 0 1 0 18z",
  sorted: "M4 7l8-4 8 4v10l-8 4-8-4zM8.5 12l2.5 2.5 4.5-5",
  problem: "M12 4l9 16H3zM12 10v4M12 17v.01",
  skipped: "M6 6l7 6-7 6zM16 6v12",
};

export function StatusIcon({ status, size = 16 }: { status: StatusWord; size?: number }) {
  return (
    <svg
      className={`status-icon status-${status}`}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={PATHS[status]} />
    </svg>
  );
}

export function StatusBadge({ status }: { status: StatusWord }) {
  return (
    <span className={`badge status-${status}`}>
      <StatusIcon status={status} />
      {STATUS[status].label}
    </span>
  );
}

export function StatusLegend() {
  return (
    <dl className="legend">
      {(Object.keys(STATUS) as StatusWord[]).map((s) => (
        <div key={s}>
          <dt>
            <StatusBadge status={s} />
          </dt>
          <dd>{STATUS[s].meaning}</dd>
        </div>
      ))}
    </dl>
  );
}
