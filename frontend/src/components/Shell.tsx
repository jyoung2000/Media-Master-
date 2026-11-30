import { Outlet } from "react-router-dom";
import { Brand } from "./Brand";
import { HeaderLinks, PreviewSwitch } from "./PreviewSwitch";
import { SubHeader } from "./SubHeader";
import { ActivityBar } from "./ActivityBar";

/** The one shell of every tab (UI_SPEC v4 §1, §2.1, §2.2): header, sub-header, activity bar, then the
 * tab's content. Routes below it render in `<Outlet />`. */
export function Shell() {
  return (
    <div className="app shell">
      <header className="app-header">
        <Brand />
        <PreviewSwitch />
        <HeaderLinks />
      </header>
      <SubHeader />
      <ActivityBar />
      <main className="shell-main" id="main">
        <Outlet />
      </main>
    </div>
  );
}
