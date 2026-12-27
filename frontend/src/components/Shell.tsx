import { Glyph, Shortcuts, useHistoryBounds } from "./Explorer";
import { Link, Outlet } from "react-router-dom";
import { Brand } from "./Brand";
import { HeaderLinks } from "./HeaderLinks";
import { SubHeader } from "./SubHeader";
import { ActivityBar } from "./ActivityBar";

export function Shell() {
  const bounds = useHistoryBounds();
  return (
    <div className="app shell">
      <header className="app-header">
        <Brand />
        <HeaderLinks />
        <div className="header-tools">
          <Link className="undo-link" to="/history?revertible=true" title="Search changes you can undo from the last 7 days">
            <Glyph name="undo" size={17} />Undo changes
          </Link>
          <Shortcuts />
        </div>
      </header>
      <main className="shell-main" id="main">
        <Outlet context={bounds} />
      </main>
      <footer className="statusbar">
        <SubHeader />
        <ActivityBar />
      </footer>
    </div>
  );
}
