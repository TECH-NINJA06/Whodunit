// Types and REST helpers for the Whodunit game server (backend/src/whodunit/server/app.py).

// The game server address. Set NEXT_PUBLIC_API_URL to pin it; otherwise use the host the
// page was loaded from, so a friend opening http://<your-ip>:3000 on the LAN talks to
// http://<your-ip>:8000 without rebuilding.
export function apiUrl(): string {
  if (process.env.NEXT_PUBLIC_API_URL) return process.env.NEXT_PUBLIC_API_URL;
  if (typeof window !== "undefined") {
    return `${window.location.protocol}//${window.location.hostname}:8000`;
  }
  return "http://127.0.0.1:8000";
}

export function wsUrl(): string {
  return apiUrl().replace(/^http/, "ws");
}

export type Difficulty = "easy" | "normal" | "hard";

export interface Person {
  id: string;
  name: string;
  role: string;
}

export interface Place {
  id: string;
  name: string;
  description?: string;
}

export interface CaseSummary {
  case_id: string;
  theme: string;
  victim: string;
  suspects: number;
  status: "draft" | "verified" | "live" | "closed";
  difficulties: Difficulty[];
}

export interface Job {
  job_id: string;
  status: "queued" | "running" | "done" | "failed";
  progress: string[];
  result?: {
    ok: boolean;
    case_id?: string;
    error?: string;
    elapsed_s?: number;
    /** Verification jobs: why the case was verified or rejected. */
    reason?: string;
  };
}

export interface ArenaRow {
  detective_model: string;
  profile: string;
  suspect_model: string;
  runs: number;
  solve_rate: number;
  full_solve_rate: number;
  mean_score: number;
  mean_actions: number;
  mean_calls: number;
}

export interface ArenaRun {
  run_id: string;
  created: string;
  case_id: string;
  difficulty: Difficulty;
  profile: string;
  detective_model: string;
  suspect_model: string;
  solved: boolean;
  full_solve: boolean;
  score: number;
  actions_used: number;
  budget: number;
  reasoning: string;
  session_id: string;
}

export interface CaseFile {
  case_id: string;
  theme: string;
  victim: Person;
  scene_location_id: string;
  scene_name: string;
  discovered_at: string;
  discovered_by: Person[];
  suspects: Person[];
}

export interface AccusationOptions {
  suspects: string[];
  methods: string[];
  motives: string[];
}

export interface Opening {
  session_id: string;
  difficulty: Difficulty;
  budget: number;
  case_file: CaseFile;
  suspects: Person[];
  locations: Place[];
  accusation_options: AccusationOptions;
}

export interface ClaimView {
  claim_id: string;
  speaker_id: string;
  turn: number;
  text: string;
}

export interface EvidenceView {
  id: string;
  kind: string;
  location_id: string;
  location_name: string;
  description: string | null;
}

export interface Hint {
  claim_id: string;
  conflicts_with: string;
  reason: string;
}

export interface Score {
  killer_correct: boolean;
  method_correct: boolean;
  motive_correct: boolean;
  killer_points: number;
  method_points: number;
  motive_points: number;
  efficiency_bonus: number;
  total: number;
}

export interface AccusationResult {
  killer_id: string;
  method: string;
  motive: string;
  score: Score;
  truth: { killer_id: string; method: string; motive: string };
}

export interface SessionState {
  status: "live" | "closed";
  actions_left: number;
  budget: number;
  found_evidence: EvidenceView[];
  searched: Record<string, number>;
  pinned: string[];
  hints: Hint[];
  moods: Record<string, string>;
  result: AccusationResult | null;
}

export interface TranscriptTurn {
  question: string;
  evidence_id: string | null;
  reply: string;
  claims: ClaimView[];
  streaming?: boolean;
}

export interface Board {
  transcripts: Record<string, TranscriptTurn[]>;
  pinned: ClaimView[];
}

export interface SessionResponse extends Opening {
  state: SessionState;
  board: Board;
}

export class ApiError extends Error {
  constructor(
    public code: string,
    message: string,
  ) {
    super(message);
  }
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${apiUrl()}${path}`, {
      ...init,
      headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    });
  } catch {
    throw new ApiError(
      "offline",
      `Cannot reach the game server at ${apiUrl()}. Start it with: uv run whodunit serve`,
    );
  }
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new ApiError(body.code ?? String(res.status), body.message ?? res.statusText);
  }
  return body as T;
}
