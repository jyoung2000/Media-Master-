// The second line of a compress row's name (UI_SPEC v3 §10): "becomes .mkv ·" when the container
import "../../styles_compress.css";
// changes (whole, never cut), then the folder's closing part, trimmed at its start when it is too long.
import type { Row } from "../files/model";

export function CompressSub({ row }: { row: Row }) {
  const becomes = row.compress?.becomes ?? null;
  const parts = row.path.split(/[\\/]/).filter(Boolean);
  const folder = parts.length >= 2 ? `/${parts[parts.length - 2]}` : "";
  return (
    <span className="sub muted cmp-line">
      {becomes && <span className="cmp-becomes">becomes {becomes.slice(becomes.lastIndexOf("."))} · </span>}
      {folder && <span className="cmp-path-tail"><bdi>{folder}</bdi></span>}
    </span>
  );
}
