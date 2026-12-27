import { FolderIcon } from "./Explorer";
import { Link } from "react-router-dom";

export function Brand() {
  return (
    <Link className="brand" to="/?view=all" aria-label="mediaMaster – All files" title="All files">
      <FolderIcon brand />
      mediaMaster
    </Link>
  );
}
