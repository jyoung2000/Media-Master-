import { NavLink } from "react-router-dom";

/** The header links: Files · History · Shared Links · Settings. The current one is marked
 * by NavLink (aria-current="page"). `here` is kept for the pages that still pass it. */
export function HeaderLinks(_props: { here?: string }) {
  return (
    <nav className="header-links" aria-label="Screens">
      <NavLink to="/" end className="btn nav-link">Files</NavLink>
      <NavLink to="/history" className="btn nav-link">History</NavLink>
      <NavLink to="/shares" className="btn nav-link">Shared Links</NavLink>
      <NavLink to="/settings" className="btn nav-link">Settings</NavLink>
    </nav>
  );
}
