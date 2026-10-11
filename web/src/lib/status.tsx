import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { api, type Status } from "../api";

interface StatusCtx {
  status: Status | null;
  online: boolean;
  lastPoll: number;
  refresh: () => void;
}

const Ctx = createContext<StatusCtx>({
  status: null,
  online: false,
  lastPoll: 0,
  refresh: () => {},
});

const POLL_MS = 15_000;

export function StatusProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<Status | null>(null);
  const [online, setOnline] = useState(false);
  const [lastPoll, setLastPoll] = useState(0);
  const timer = useRef<number | undefined>(undefined);

  const poll = () => {
    window.clearTimeout(timer.current);
    api
      .status()
      .then((s) => {
        setStatus(s);
        setOnline(true);
      })
      .catch(() => setOnline(false))
      .finally(() => {
        setLastPoll(Date.now());
        timer.current = window.setTimeout(poll, POLL_MS);
      });
  };

  useEffect(() => {
    poll();
    const onVis = () => {
      if (document.visibilityState === "visible") poll();
    };
    document.addEventListener("visibilitychange", onVis);
    return () => {
      window.clearTimeout(timer.current);
      document.removeEventListener("visibilitychange", onVis);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <Ctx.Provider value={{ status, online, lastPoll, refresh: poll }}>
      {children}
    </Ctx.Provider>
  );
}

export const useStatus = () => useContext(Ctx);
