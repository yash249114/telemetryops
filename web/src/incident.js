// Opening rules from plan.md section 8: 5 errors with one fingerprint in 5 minutes, or 1 fatal.
export const RULES = { threshold: 5, windowMs: 5 * 60_000 };

export function ingest(state, event) {
  if (state.incident) {
    return { ...state, incident: { ...state.incident, count: state.incident.count + 1, lastSeen: event.ts } };
  }
  const recent = [...state.recent, event].filter((e) => event.ts - e.ts < RULES.windowMs);
  const same = recent.filter((e) => e.fingerprint === event.fingerprint);
  if (event.severity !== 'fatal' && same.length < RULES.threshold) return { recent, incident: null };
  return {
    recent,
    incident: {
      fingerprint: event.fingerprint,
      severity: event.severity,
      count: same.length,
      firstSeen: same[0].ts,
      lastSeen: event.ts,
    },
  };
}

export const empty = () => ({ recent: [], incident: null });
