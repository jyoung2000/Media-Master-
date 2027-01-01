import { Glyph } from "./Explorer";
import { NavLink } from "react-router-dom";

/** The header links: Files · Discover · History · Shared Links · Settings. The current one is marked
 * by NavLink (aria-current="page"). `here` is kept for the pages that still pass it. */
export function HeaderLinks(_props: { here?: string }) {
  return (
    <nav className="header-links" aria-label="Screens">
      <NavLink to="/" end className="btn nav-link"><Glyph name="all" size={17} />Files</NavLink>
      <NavLink to="/discover" className="btn nav-link"><Glyph name="search" size={17} />Discover</NavLink>
      <NavLink to="/history" className="btn nav-link"><Glyph name="history" size={17} />History</NavLink>
      <NavLink to="/shares" className="btn nav-link"><Glyph name="shares" size={17} />Shared Links</NavLink>
      <NavLink to="/settings" className="btn nav-link"><Glyph name="settings" size={17} />Settings</NavLink>
    </nav>
  );
}
