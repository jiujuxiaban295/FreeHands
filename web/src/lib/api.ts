import type { Detail, FolderInfo, ListResponse, Project } from "./types"

// Everything goes to the local Python server this page came from. Every request carries the header the
// server asks for, so that no other page can write on the person's behalf, and nothing that merely
// fetches URLs on this machine (a researcher's web fetch) can read through the API.

async function read<T>(response: Response): Promise<T> {
  const data = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error((data as { error?: string }).error || response.statusText)
  return data as T
}

function get<T>(path: string): Promise<T> {
  return fetch(path, { cache: "no-store", headers: { "X-FreeHands": "1" } }).then((r) => read<T>(r))
}

function post<T>(path: string, body: unknown): Promise<T> {
  return fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-FreeHands": "1" },
    body: JSON.stringify(body),
  }).then((r) => read<T>(r))
}

const of = (pid: string) => `/api/p/${pid}`

export const api = {
  projects: () => get<{ projects: Project[] }>("/api/projects").then((d) => d.projects),
  folder: (path?: string) => get<FolderInfo>("/api/fs" + (path ? "?path=" + encodeURIComponent(path) : "")),
  openFolder: (path: string) => post<{ project: Project }>("/api/projects", { path }).then((d) => d.project),

  list: (pid: string) => get<ListResponse>(`${of(pid)}/requirements`),
  detail: (pid: string, rid: string, withLog: boolean) =>
    get<Detail>(`${of(pid)}/requirements/${rid}${withLog ? "?log=1" : ""}`),

  submit: (pid: string, text: string, research = false) =>
    post<{ result: { requirement_id: string } }>(`${of(pid)}/requirements`, { text, research }).then(
      (d) => d.result.requirement_id
    ),
  say: (pid: string, rid: string, text: string) => post(`${of(pid)}/requirements/${rid}/say`, { text }),
  start: (pid: string, rid: string) => post(`${of(pid)}/requirements/${rid}/start`, {}),
  approve: (pid: string, rid: string) => post(`${of(pid)}/requirements/${rid}/approve`, {}),
  answer: (pid: string, decision: string, choice: number, note: string, check: string) =>
    post(`${of(pid)}/decisions/${decision}/answer`, { choice, note, check }),
  accept: (pid: string, rid: string, note: string) => post(`${of(pid)}/requirements/${rid}/accept`, { note }),
  rework: (pid: string, rid: string, note: string) => post(`${of(pid)}/requirements/${rid}/rework`, { note }),
  run: (pid: string) => post(`${of(pid)}/run`, {}),
}
