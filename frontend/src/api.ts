import type { CycleData, Dashboard, Mode, Stats, TacticalData } from './types';

async function get<T>(url: string): Promise<T> {
  const res = await fetch(url, { cache: 'no-store' });
  if (!res.ok) throw new Error(`${res.status} ${await res.text().catch(() => '')}`);
  return res.json() as Promise<T>;
}

async function post<T>(url: string): Promise<T> {
  const res = await fetch(url, { method: 'POST' });
  if (!res.ok) throw new Error(`${res.status} ${await res.text().catch(() => '')}`);
  return res.json() as Promise<T>;
}

export const api = {
  dashboard: (mode: Mode, asOf?: number | null) =>
    get<Dashboard>(`/api/dashboard?mode=${mode}${asOf ? `&as_of=${asOf}` : ''}`),
  chartCycle: (mode: Mode, asOf?: number | null) =>
    get<CycleData>(`/api/chart?view=cycle&mode=${mode}${asOf ? `&as_of=${asOf}` : ''}`),
  chart4h: (mode: Mode, asOf?: number | null) =>
    get<TacticalData>(`/api/chart?view=4h&mode=${mode}${asOf ? `&as_of=${asOf}` : ''}`),
  snapshots: (mode: Mode) => get<{ ok: boolean; times: number[] }>(`/api/snapshots?mode=${mode}&limit=400`),
  events: () => get<{ ok: boolean; events: any[] }>('/api/events'),
  trades: (mode: Mode) => get<{ ok: boolean; trades: any[]; summary: any; funding_coverage: any }>(`/api/trades?mode=${mode}`),
  config: () => get<any>('/api/config'),
  stats: (mode: Mode, source: 'ledger' | 'backtest', years = 3, refresh = false) =>
    get<Stats>(`/api/stats?mode=${mode}&source=${source}&years=${years}${refresh ? '&refresh=1' : ''}`),
  researchStatus: () => get<any>('/api/research/status'),
  researchBackfill: (years = 3) => post<any>(`/api/research/backfill?years=${years}`),
};
