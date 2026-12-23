import { useEffect, useState } from "react";
import { API, ApiError, chatPath, request } from "./api";
import type { Live, Snapshot } from "./api";

type Session = {
  id: string;
  snapshot: Snapshot | null;
  live: Live | null;
  connected: boolean;
};

export function useChatStream(id: string | null, onDeleted: (id: string) => void) {
  const [session, setSession] = useState<Session | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!id) return;
    const controller = new AbortController();
    const { signal } = controller;
    const stream = new EventSource(API + chatPath(id) + "/events");
    let received = false;
    let checking = false;
    let retry: number | undefined;
    const empty = { id, snapshot: null, live: null, connected: false };
    setSession((current) => current?.id === id ? { ...current, connected: false } : empty);

    stream.addEventListener("snapshot", (event) => {
      if (signal.aborted) return;
      const snapshot: Snapshot = JSON.parse((event as MessageEvent<string>).data);
      if (snapshot.chat.id !== id) return;
      received = true;
      setSession({ id, snapshot, live: null, connected: true });
    });
    stream.addEventListener("live", (event) => {
      if (signal.aborted) return;
      const live: Live = JSON.parse((event as MessageEvent<string>).data);
      setSession((current) =>
        current?.id === id && current.snapshot?.active_run_id === live.run_id
          ? { ...current, live, connected: true }
          : current,
      );
    });
    const deleted = () => {
      if (signal.aborted) return;
      controller.abort();
      stream.close();
      window.clearTimeout(retry);
      setSession((current) => current?.id === id ? null : current);
      onDeleted(id);
    };
    stream.addEventListener("deleted", deleted);
    stream.onerror = () => {
      if (signal.aborted) return;
      setSession((current) => current?.id === id ? { ...current, connected: false } : current);
      // A network failure reconnects automatically. An HTTP failure can close
      // EventSource permanently, including while Docker is restarting.
      if (stream.readyState === EventSource.CLOSED && retry === undefined) {
        retry = window.setTimeout(() => setAttempt((value) => value + 1), 1500);
      }
      if (checking) return;
      checking = true;
      // EventSource conceals HTTP status. Probe only on connection failure so
      // a removed chat can be cleared while a network outage keeps its view.
      void request<Snapshot>(chatPath(id), { signal })
        .then((snapshot) => {
          if (!signal.aborted && !received && snapshot.chat.id === id) {
            setSession({ id, snapshot, live: null, connected: false });
          }
        })
        .catch((error: unknown) => {
          if (error instanceof ApiError && error.status === 404) deleted();
        })
        .finally(() => { checking = false; });
    };
    return () => {
      controller.abort();
      stream.close();
      window.clearTimeout(retry);
    };
  }, [id, onDeleted, attempt]);

  return session?.id === id ? session : null;
}
