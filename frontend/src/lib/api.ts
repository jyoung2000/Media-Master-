export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body !== undefined) headers.set("Content-Type", "application/json");
  const res = await fetch(`/api/v1${path}`, { ...init, headers, credentials: "same-origin" });
  if (!res.ok) {
    let message = res.statusText;
    try {
      const body = await res.json();
      if (typeof body.detail === "string") message = body.detail;
      else if (Array.isArray(body.detail)) message = body.detail.map((d: { msg: string }) => d.msg).join("; ");
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, message);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export interface Summary {
  total: number;
  sorted: number;
  waiting: number;
  ready: number;
  needs_you: number;
  problems: number;
  skipped: number;
}

export interface PublicSettings {
  dry_run: boolean;
}

export interface Me {
  username: string;
  via: string;
}

export const keys = {
  setup: ["setup"] as const,
  me: ["me"] as const,
  summary: ["summary"] as const,
  settings: ["settings"] as const,
};
