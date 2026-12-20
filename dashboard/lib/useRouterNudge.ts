'use client';

import { useEffect, useRef, useState } from 'react';

const ROUTER_COMMIT_NUDGE_MS = 250;
const ROUTER_COMMIT_NUDGE_LIMIT = 20;

export function useRouterNudge(serverDeps: readonly unknown[] = [], keepNudging = false) {
  const routerCommitNudgesLeft = useRef(0);
  const [routerCommitNudge, setRouterCommitNudge] = useState(0);

  useEffect(() => {
    routerCommitNudgesLeft.current = 0;
  }, serverDeps);

  useEffect(() => {
    if (!keepNudging && routerCommitNudgesLeft.current <= 0) return;
    const timer = window.setTimeout(() => {
      if (!keepNudging) routerCommitNudgesLeft.current -= 1;
      setRouterCommitNudge((tick) => tick + 1);
    }, ROUTER_COMMIT_NUDGE_MS);
    return () => window.clearTimeout(timer);
  }, [keepNudging, routerCommitNudge]);

  const nudgeUntilServerDataArrives = () => {
    routerCommitNudgesLeft.current = ROUTER_COMMIT_NUDGE_LIMIT;
    setRouterCommitNudge((tick) => tick + 1);
  };

  return nudgeUntilServerDataArrives;
}
