import { useQuery } from "@tanstack/react-query";
import { api } from "./api";
import type { Row } from "../components/files/model";

export const managerNames = { sonarr: "Sonarr", radarr: "Radarr" };
export type Service = keyof typeof managerNames;
export type ArrMode = "missing" | "upgrade";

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
