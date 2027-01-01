import { useQuery } from "@tanstack/react-query";
import { api } from "./api";
import type { Row } from "../components/files/model";

export const managerNames = { sonarr: "Sonarr", radarr: "Radarr" };
export type Service = keyof typeof managerNames;
export type ArrMode = "missing" | "upgrade" | "all";

export interface FolderTitle {
  identity_id: number;
  title: string;
  year: number | null;
  kind: "series" | "movie";
}

export interface CatalogTitle {
  service: Service;
  external_id: number;
  title: string;
  year: number | null;
  overview: string;
  poster: string | null;
  in_library: boolean;
  seasons: number[];
}

export interface QualityProfile {
  id: number;
  name: string;
  resolutions: number[];
  language: string | null;
  upgrades: boolean;
}

export interface TitleReview {
  title: CatalogTitle;
  profiles: QualityProfile[];
  roots: string[];
  languages: string[];
  items: LibraryItem[];
  revision: string;
  preset_revision: string;
  local: boolean;
}

export interface Results {
  ticket: string | null;
  releases: { title: string; quality: string; score: number; size: number | null; indexer: string; languages: string[]; requestable: boolean }[];
}

export interface LibraryItem {
  key: string;
  code: string;
  title: string;
  quality: string | null;
  profile_id: number;
  selected: boolean;
  state: "owned" | "missing" | "untracked" | "queued" | "upcoming" | "locked" | "local" | "excluded" | "unavailable";
}

export interface Library {
  identity_id: number;
  title: string;
  service: Service;
  items: LibraryItem[];
}

export const isMissing = (item: LibraryItem) => item.state === "missing" || item.state === "untracked";

export function seasonNumber(code: string) {
  return Number(code.slice(1).split("E")[0]);
}

export function useConnections() {
  return useQuery({ queryKey: ["arr", "settings"], staleTime: 60_000,
    queryFn: () => api<Record<Service, string>>("/arr/settings") });
}

export function useLibrary(row: Row, enabled = true, choice?: number) {
  // Resolve the folder locally first. A library root can contain thousands of
  // titles, so only contact a manager for a unique or explicitly chosen match.
  const path = row.kind === "folder" ? row.path : null;
  const folder = useQuery({
    queryKey: ["arr", "folder-titles", path], enabled: enabled && path !== null,
    retry: false, staleTime: 10_000, gcTime: 0, refetchOnWindowFocus: false,
    queryFn: ({ signal }) => api<{ titles: FolderTitle[] }>("/arr/folder-titles", {
      method: "POST", body: JSON.stringify({ folder: path }), signal,
    }),
  });
  const titles = folder.data?.titles ?? [];
  const match = choice === undefined && titles.length === 1 ? titles[0] : titles.find(t => t.identity_id === choice);
  const target = row.kind === "folder" ? { identity_id: match?.identity_id }
    : row.kind === "group" ? { identity_id: Number(row.groupKey?.slice(1)) } : { file_id: row.id };
  const query = useQuery({
    queryKey: ["arr", "library", target], enabled: enabled && (row.kind !== "folder" || !!match),
    retry: false, staleTime: 30_000,
    queryFn: ({ signal }) => api<Library>("/arr/library", { method: "POST", body: JSON.stringify(target), signal }),
  });
  return { folder, titles, match, query };
}
