import { lazy, Suspense, useEffect } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../lib/api";
import { useSaveRegistry } from "../lib/saveRegistry";
import { Brand } from "../components/Brand";
import { HeaderLinks, PreviewSwitch } from "../components/PreviewSwitch";
import FoldersCard from "../components/FoldersCard";
import { AboutCard, ActivityCard, AdvancedCard, NamingCard, RulesCard } from "../components/SettingsCards";
import { MediaServersCard, RoutingCard, WebhookCard } from "../components/RoutingCards";
import { NfoCard, SpokenLanguageCard } from "../components/ExtrasCards";
import { CompressCard } from "../components/CompressCard";

const SourcesCards = lazy(() => import("../components/SourcesCards"));

/** UI_SPEC §4 Settings screen: one scrolling page of cards, one Save changes
 * (reference: design/Settings.dc.html). */
export default function Settings() {
  const { reg, dirty, saveAll, saving, note, failed } = useSaveRegistry();
  const location = useLocation();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const logout = useMutation({
    mutationFn: () => api<void>("/auth/logout", { method: "POST" }),
    onSettled: () => {
      qc.clear();
      navigate("/login", { replace: true });
    },
  });

  // Old links (/settings/sources, #activity) scroll to their card.
  useEffect(() => {
    const id = location.hash.slice(1) || location.pathname.split("/")[2];
    if (id) window.setTimeout(() => document.getElementById(`h-${id}`)?.scrollIntoView(), 100);
  }, [location]);

  useEffect(() => {
    const warn = (e: BeforeUnloadEvent) => {
      if (dirty) e.preventDefault();
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  return (
    <div className="app">
      <header className="app-header">
        <Brand />
        <span className="spacer" />
        <PreviewSwitch />
        <HeaderLinks here="settings" />
        <button type="button" className="btn" onClick={() => logout.mutate()}>Sign out</button>
        <Link to="/" className="btn">Back to files</Link>
      </header>
      <div className="settings mm-cards">
        <div>
          <h1 className="settings-title">Settings</h1>
          <p className="mm-muted">Change where your media lives, which sources identify it, and the keys those sources need.</p>
        </div>
        <FoldersCard reg={reg} />
        <Suspense fallback={<p className="mm-muted">Loading sources…</p>}>
          <SourcesCards reg={reg} showSave={false} />
        </Suspense>
        <NamingCard reg={reg} />
        <RoutingCard reg={reg} />
        <RulesCard />
        <MediaServersCard reg={reg} />
        <WebhookCard reg={reg} />
        <NfoCard reg={reg} />
        <SpokenLanguageCard reg={reg} />
        <CompressCard reg={reg} />
        <AdvancedCard reg={reg} />
        <ActivityCard />
        <AboutCard />
        <div className="mm-savebar settings-save">
          <span role="status" className={failed ? "mm-result" : "mm-muted"}>{note}</span>
          <button type="button" className="mm-primary" disabled={!dirty || saving} onClick={() => saveAll()}>
            {saving ? "Saving…" : "Save changes"}
          </button>
        </div>
      </div>
    </div>
  );
}
