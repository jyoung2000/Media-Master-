import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api, keys, type Summary } from "../lib/api";
import { StatusIcon, type StatusWord } from "./Status";

const fmt = new Intl.NumberFormat();

/** SPEC §11.3: segmented bar + one sentence on every page; each number links to its list. */
export function ProgressHeader() {
  const { data, isError } = useQuery({
    queryKey: keys.summary,
    queryFn: () => api<Summary>("/summary"),
    staleTime: Infinity, // refreshed by SSE "summary" events, never polled
  });

  if (isError) return <div className="progress muted">Progress is unavailable right now.</div>;
  const s = data ?? { total: 0, sorted: 0, waiting: 0, ready: 0, needs_you: 0, problems: 0, skipped: 0 };

  const segments: { status: StatusWord; value: number }[] = [
    { status: "sorted", value: s.sorted },
    { status: "ready", value: s.ready },
    { status: "waiting", value: s.waiting },
    { status: "needs_you", value: s.needs_you },
    { status: "problem", value: s.problems },
    { status: "skipped", value: s.skipped },
  ];
  const total = Math.max(s.total, 1);

  return (
    <section className="progress" aria-label="Progress">
      <div
        className="bar"
        role="img"
        aria-label={`${s.sorted} of ${s.total} sorted`}
      >
        {segments
          .filter((seg) => seg.value > 0)
          .map((seg) => (
            <span
              key={seg.status}
              className={`seg status-${seg.status}`}
              style={{ width: `${(seg.value / total) * 100}%` }}
              title={`${seg.value} ${seg.status.replace("_", " ")}`}
            />
          ))}
      </div>
      <p className="sentence">
        <Link to="/sorted">
          <StatusIcon status="sorted" />
          {fmt.format(s.sorted)} of {fmt.format(s.total)} sorted
        </Link>
        {" · "}
        <Link to="/activity?status=waiting">
          <StatusIcon status="waiting" />
          {fmt.format(s.waiting)} waiting
        </Link>
        {" · "}
        <Link to="/?filter=needs_you">
          <StatusIcon status="needs_you" />
          {fmt.format(s.needs_you)} need you
        </Link>
        {" · "}
        <Link to="/activity?status=problem">
          <StatusIcon status="problem" />
          {fmt.format(s.problems)} {s.problems === 1 ? "problem" : "problems"}
        </Link>
      </p>
    </section>
  );
}
