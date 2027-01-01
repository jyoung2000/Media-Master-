import { useQuery } from "@tanstack/react-query";
import { api } from "./api";
import type { Row } from "../components/files/model";

export const managerNames = { sonarr: "Sonarr", radarr: "Radarr" };
export type Service = keyof typeof managerNames;
export type ArrMode = "missing" | "upgrade";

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

export function useConnections() {
  return useQuery({ queryKey: ["arr", "settings"], staleTime: 60_000,
    queryFn: () => api<Record<Service, string>>("/arr/settings") });
}

export function useLibrary(row: Row, enabled = true) {
  const target = row.kind === "folder" ? { folder: row.path }
    : row.kind === "group" ? { identity_id: Number(row.groupKey?.slice(1)) } : { file_id: row.id };
  return useQuery({
    queryKey: ["arr", "library", target], enabled, retry: false, staleTime: 30_000,
    queryFn: ({ signal }) => api<Library>("/arr/library", { method: "POST", body: JSON.stringify(target), signal }),
  });
}
