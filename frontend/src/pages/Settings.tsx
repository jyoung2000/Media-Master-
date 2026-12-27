import { lazy, Suspense, useEffect } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../lib/api";
import { useSaveRegistry } from "../lib/saveRegistry";
import SettingsSearch from "../components/SettingsSearch";
import FoldersCard from "../components/FoldersCard";
import AccountCard from "../components/AccountCard";
import { ArrSettings } from "../components/ArrSettings";
import ImdbDatasetCard from "../components/ImdbDatasetCard";
import { AboutCard, AdvancedCard, NamingCard, RulesCard } from "../components/SettingsCards";
import { HistoryCard, QuarantineCard } from "../components/HistoryCards";
import { MediaServersCard, RoutingCard, WebhookCard } from "../components/RoutingCards";
import { NfoCard, SpokenLanguageCard } from "../components/ExtrasCards";
import { CompressCard } from "../components/CompressCard";
import { SharesCard } from "../components/SharesCard";
import "../styles_history_settings.css";

const SourcesCards = lazy(() => import("../components/SourcesCards"));
const AnimeScraperCard = lazy(() => import("../components/AnimeScraperCard"));
const KeylessScraperCard = lazy(() => import("../components/KeylessScraperCard"));

/** UI_SPEC v4 §4 Settings: one scrolling page of cards and one Save changes. The anchors
 * `#folders`, `#compress`, `#history`, `#quarantine` scroll to their card (the older `#h-…` ids too). */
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

  // Old links (/settings/sources, #activity) and the new anchors scroll to their card.
  useEffect(() => {
    const id = location.hash.slice(1) || location.pathname.split("/")[2];
    if (!id) return;
    const to = window.setTimeout(() => {
      const el = document.getElementById(id) ?? document.getElementById(`h-${id}`);
      el?.scrollIntoView({ block: "start" });
    }, 100);
    return () => window.clearTimeout(to);
  }, [location]);

  useEffect(() => {
    const warn = (e: BeforeUnloadEvent) => {
      if (dirty) e.preventDefault();
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  return (
    <div className="settings mm-cards">
      <div>
        <h1 className="settings-title">Settings</h1>
        <p className="mm-muted">Change where your media lives, which sources identify it, and the keys those sources need.</p>
      </div>
      <SettingsSearch>
        <AccountCard />
        <FoldersCard reg={reg} />
        <Suspense fallback={<p className="mm-muted">Loading sources…</p>}>
          <SourcesCards reg={reg} showSave={false} />
        </Suspense>
        <Suspense fallback={<p className="mm-muted">Loading anime scraper…</p>}>
          <AnimeScraperCard />
        </Suspense>
        <Suspense fallback={<p className="mm-muted">Loading TV and movie metadata…</p>}>
          <KeylessScraperCard kind="tv" />
          <KeylessScraperCard kind="movie" />
        </Suspense>
        <ImdbDatasetCard reg={reg} />
        <NamingCard reg={reg} />
        <RoutingCard reg={reg} />
        <RulesCard />
        <MediaServersCard reg={reg} />
        <ArrSettings />
        <WebhookCard reg={reg} />
        <NfoCard reg={reg} />
        <SpokenLanguageCard reg={reg} />
        <CompressCard reg={reg} />
        <SharesCard />
        <HistoryCard />
        <QuarantineCard reg={reg} />
        <AdvancedCard reg={reg} />
        <AboutCard />
      </SettingsSearch>
      <div className="mm-savebar settings-save">
        <span role="status" className={failed ? "mm-result" : "mm-muted"}>{note}</span>
        <button type="button" className="mm-primary" disabled={!dirty || saving} onClick={() => saveAll()}>
          {saving ? "Saving…" : "Save changes"}
        </button>
      </div>
      {/* UI_SPEC v4 §1: the header links are Files, History and Settings only, so Sign out sits at the foot of Settings. */}
      <div className="settings-foot">
        <button type="button" className="mm-btn" disabled={logout.isPending} onClick={() => logout.mutate()}>Sign out</button>
      </div>
    </div>
  );
}
