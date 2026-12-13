"use client";

import { useCallback, useEffect, useReducer, useRef } from "react";

import {
  type AccusationResult,
  type ClaimView,
  type EvidenceView,
  type Hint,
  type Opening,
  type SessionResponse,
  type TranscriptTurn,
  ApiError,
  WS_URL,
  api,
} from "./api";

export interface GameState {
  loading: boolean;
  opening: Opening | null;
  status: "live" | "closed";
  actionsLeft: number;
  found: EvidenceView[];
  searched: Record<string, number>;
  pinned: ClaimView[];
  hints: Hint[];
  moods: Record<string, string>;
  transcripts: Record<string, TranscriptTurn[]>;
  thinking: { suspectId: string; mood: string } | null;
  busy: boolean;
  lastSearch: { locationId: string; found: number; thorough: boolean } | null;
  result: AccusationResult | null;
  error: string | null;
  connected: boolean;
}

const initial: GameState = {
  loading: true,
  opening: null,
  status: "live",
  actionsLeft: 0,
  found: [],
  searched: {},
  pinned: [],
  hints: [],
  moods: {},
  transcripts: {},
  thinking: null,
  busy: false,
  lastSearch: null,
  result: null,
  error: null,
  connected: false,
};

type Msg = Record<string, unknown> & { type: string };

type Action =
  | { type: "loaded"; data: SessionResponse }
  | { type: "error"; message: string }
  | { type: "clear_error" }
  | { type: "connected"; value: boolean }
  | { type: "asking"; suspectId: string; question: string; evidenceId: string | null }
  | { type: "busy" }
  | { type: "accused"; result: AccusationResult }
  | { type: "server"; msg: Msg };

function updateLastTurn(
  transcripts: Record<string, TranscriptTurn[]>,
  suspectId: string,
  update: (t: TranscriptTurn) => TranscriptTurn,
) {
  const turns = transcripts[suspectId] ?? [];
  if (!turns.length) return transcripts;
  return {
    ...transcripts,
    [suspectId]: [...turns.slice(0, -1), update(turns[turns.length - 1])],
  };
}

function reducer(state: GameState, action: Action): GameState {
  switch (action.type) {
    case "loaded": {
      const { state: s, board } = action.data;
      return {
        ...state,
        loading: false,
        opening: action.data,
        status: s.status,
        actionsLeft: s.actions_left,
        found: s.found_evidence,
        searched: s.searched,
        pinned: board.pinned,
        hints: s.hints,
        moods: s.moods,
        transcripts: board.transcripts,
        result: s.result,
      };
    }
    case "error":
      return { ...state, loading: false, busy: false, thinking: null, error: action.message };
    case "clear_error":
      return { ...state, error: null };
    case "connected":
      return { ...state, connected: action.value };
    case "busy":
      return { ...state, busy: true, error: null };
    case "asking": {
      const turns = state.transcripts[action.suspectId] ?? [];
      const turn: TranscriptTurn = {
        question: action.question,
        evidence_id: action.evidenceId,
        reply: "",
        claims: [],
        streaming: true,
      };
      return {
        ...state,
        busy: true,
        error: null,
        transcripts: { ...state.transcripts, [action.suspectId]: [...turns, turn] },
      };
    }
    case "accused":
      return { ...state, status: "closed", result: action.result };
    case "server":
      return onServer(state, action.msg);
  }
}

function onServer(state: GameState, msg: Msg): GameState {
  switch (msg.type) {
    case "reply.thinking":
      return {
        ...state,
        thinking: { suspectId: msg.suspect_id as string, mood: msg.mood as string },
      };
    case "reply.delta": {
      const sid = msg.suspect_id as string;
      return {
        ...state,
        thinking: null,
        transcripts: updateLastTurn(state.transcripts, sid, (t) => ({
          ...t,
          reply: t.reply + (msg.text as string),
        })),
      };
    }
    case "reply.done": {
      const sid = msg.suspect_id as string;
      return {
        ...state,
        thinking: null,
        busy: false,
        moods: { ...state.moods, [sid]: msg.mood as string },
        transcripts: updateLastTurn(state.transcripts, sid, (t) => ({
          ...t,
          reply: msg.reply as string,
          claims: msg.claims as ClaimView[],
          streaming: false,
        })),
      };
    }
    case "contradiction.hint": {
      const hint = msg as unknown as Hint;
      const seen = state.hints.some(
        (h) => h.claim_id === hint.claim_id && h.conflicts_with === hint.conflicts_with,
      );
      return seen ? state : { ...state, hints: [...state.hints, hint] };
    }
    case "evidence.found": {
      const found = msg.evidence as EvidenceView[];
      const loc = msg.location_id as string;
      return {
        ...state,
        busy: false,
        found: [...state.found, ...found],
        searched: { ...state.searched, [loc]: (state.searched[loc] ?? 0) + 1 },
        lastSearch: { locationId: loc, found: found.length, thorough: Boolean(msg.thorough) },
      };
    }
    case "evidence.examined": {
      const ev = msg.evidence as EvidenceView;
      return {
        ...state,
        busy: false,
        found: state.found.map((e) => (e.id === ev.id ? ev : e)),
      };
    }
    case "pin.done":
      return { ...state, busy: false, pinned: msg.pinned as ClaimView[] };
    case "world.tick":
      return { ...state, actionsLeft: msg.actions_left as number };
    case "error": {
      // Drop the placeholder turn if the question never got an answer.
      const transcripts = Object.fromEntries(
        Object.entries(state.transcripts).map(([sid, turns]) => [
          sid,
          turns.filter((t) => !(t.streaming && !t.reply)),
        ]),
      );
      return {
        ...state,
        busy: false,
        thinking: null,
        transcripts,
        error: msg.message as string,
      };
    }
    default:
      return state;
  }
}

export function useGame(sessionId: string) {
  const [state, dispatch] = useReducer(reducer, initial);
  const ws = useRef<WebSocket | null>(null);

  useEffect(() => {
    let cancelled = false;
    api<SessionResponse>(`/sessions/${sessionId}`)
      .then((data) => !cancelled && dispatch({ type: "loaded", data }))
      .catch((e: ApiError) => !cancelled && dispatch({ type: "error", message: e.message }));

    const socket = new WebSocket(`${WS_URL}/sessions/${sessionId}/ws`);
    ws.current = socket;
    socket.onopen = () => dispatch({ type: "connected", value: true });
    socket.onclose = () => dispatch({ type: "connected", value: false });
    socket.onmessage = (event) => dispatch({ type: "server", msg: JSON.parse(event.data) });
    return () => {
      cancelled = true;
      socket.close();
    };
  }, [sessionId]);

  const send = useCallback((msg: Msg) => {
    if (ws.current?.readyState === WebSocket.OPEN) {
      ws.current.send(JSON.stringify(msg));
      return true;
    }
    dispatch({ type: "error", message: "Lost connection to the game server. Reload the page." });
    return false;
  }, []);

  const interrogate = useCallback(
    (suspectId: string, text: string) => {
      dispatch({ type: "asking", suspectId, question: text, evidenceId: null });
      send({ type: "interrogate", suspect_id: suspectId, text });
    },
    [send],
  );

  const confront = useCallback(
    (suspectId: string, evidenceId: string, text: string) => {
      dispatch({ type: "asking", suspectId, question: text, evidenceId });
      send({ type: "confront", suspect_id: suspectId, evidence_id: evidenceId, text });
    },
    [send],
  );

  const search = useCallback(
    (locationId: string) => {
      dispatch({ type: "busy" });
      send({ type: "search", location_id: locationId });
    },
    [send],
  );

  const examine = useCallback(
    (evidenceId: string) => {
      dispatch({ type: "busy" });
      send({ type: "examine", evidence_id: evidenceId });
    },
    [send],
  );

  const pin = useCallback(
    (claimId: string) => {
      dispatch({ type: "busy" });
      send({ type: "pin", claim_id: claimId });
    },
    [send],
  );

  const accuse = useCallback(
    async (killerId: string, method: string, motive: string) => {
      try {
        const result = await api<AccusationResult>(`/sessions/${sessionId}/accuse`, {
          method: "POST",
          body: JSON.stringify({ killer_id: killerId, method, motive }),
        });
        dispatch({ type: "accused", result });
      } catch (e) {
        dispatch({ type: "error", message: (e as Error).message });
      }
    },
    [sessionId],
  );

  const clearError = useCallback(() => dispatch({ type: "clear_error" }), []);

  return { state, interrogate, confront, search, examine, pin, accuse, clearError };
}
