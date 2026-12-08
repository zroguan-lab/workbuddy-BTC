export type Mode = 'demo' | 'paper' | 'replay';

export interface Dashboard {
  ok: boolean;
  error?: string;
  mode: Mode;
  as_of: number;
  as_of_text: string;
  snapshot_id: string;
  header: Header;
  verdict: Verdict;
  alerts: Alert[];
  metrics: Metric[];
  db: DbState;
  t2: PositionState;
  t1: PositionState;
  chart: ChartMeta;
  health: Health;
  oi: Record<string, any>;
  funding_coverage?: {
    mode: string; points: number; from: string | null; to: string | null;
    trade_span: { from: string | null; to: string | null };
    notes: string[]; complete: boolean;
  };
  config: Record<string, any>;
  version: string;
  config_hash: string;
}

export interface Header {
  name: string;
  symbol: string;
  venue: string;
  mode_label: string;
  beijing_time: string;
  decision_time: number;
  decision_close: string;
  quote: Record<string, any>;
  mvrv: Record<string, any>;
  premium: Record<string, any>;
  funding: Record<string, any>;
  status: Record<string, any>;
  data_source: string;
  source_hint: string;
  market?: {
    bar_market: string | null;
    daily_market: string | null;
    last_close_ts: number | null;
    last_close_text: string | null;
    stale: boolean;
    paused: boolean;
    note: string;
    provenance: { key: string; label: string; count: number }[];
  };
  diagnostics?: Record<string, any>;
}

export interface Verdict {
  title: string;
  evidence: string;
  waiting: string;
  existing: string;
  risk_cap: number;
  dvol: number | null;
  risk_bars: { label: string; value: string; tone: string }[];
  frozen_params: Record<string, any>;
  decision_id: string | null;
  decision_ids?: Record<string, string>;
  decision_scope?: string;
  loss_estimate?: {
    usd: number | null;
    ratio_r_budget: number | null;
    qty: number | null;
    entry: number | null;
    stop: number | null;
    basis: string;
    frozen: boolean;
  };
}

export interface AlertEvent {
  event_id: number;
  ts: number;
  engine: string;
  kind: string;
  severity: string;
  title: string;
  decision_id: string | null;
  snapshot_id: string | null;
}

export interface AlertDelivery {
  send_status: string;
  channel: string;
  attempts: number;
  queued_at: string | null;
  accepted_at: string | null;
  device_status: string | null;
  as_of: string | null;
}

export interface Alert {
  id: string;
  state: string;
  title: string;
  value: number | number[] | null;
  unit: string;
  values?: { hours: number; bars: number; value: number }[];
  detail: Record<string, any>;
  event_kinds?: string[];
  trigger_ts?: number;
  recent_events?: AlertEvent[];
  delivery?: AlertDelivery[];
}

export interface Metric {
  id: string;
  title: string;
  value: any;
  unit: string;
  quality: string;
  detail: Record<string, any>;
}

export interface DbRow {
  label: string;
  value: any;
  threshold: string | number;
  status: string;
  participates: boolean;
  raw: Record<string, any>;
}

export interface DbState {
  state: string;
  state_label: string;
  state_reason: string;
  count: number;
  required: number;
  freeze_l: number | null;
  window_end: number | null;
  atr14?: number | null;
  ema20?: number | null;
  window: {
    open: boolean; freeze_l: number | null; window_end: number | null;
    count: number; required: number;
  };
  trigger: DbTrigger | null;
  trigger_note: string;
  post_trigger: {
    stop_formula: string; atr14: number | null; freeze_l: number | null;
    stop: number | null; entry_rule: string; invalidation: string;
  };
  position: Record<string, any>;
  rows: DbRow[];
}

export interface DbTrigger {
  ts: number;
  mvrv: number | null;
  freeze_l: number | null;
  window_end: number | null;
  rows: DbRow[] | null;
  inputs: Record<string, any> | null;
  source: string | null;
  is_current: boolean;
  has_snapshot: boolean;
  snapshot_id: string | null;
  snapshot_ts: number | null;
}

export interface PositionState {
  has_position: boolean;
  side?: string;
  qty?: number;
  entry?: number;
  entry_ts?: number;
  initial_stop?: number;
  protection?: number;
  stage?: number;
  stage_name?: string;
  ema20?: number;
  ema50?: number;
  atr14?: number;
  rsi14?: number;
  cycle_state?: string;
  threshold?: number | null;
  high_observation?: number | null;
  top_risk?: number | null;
  daily_decision_ts?: number | null;
  daily_close?: number | null;
  daily_ema50?: number | null;
  decision_id?: string | null;
  cycle?: string;
  reverse_level?: number | null;
  reverse_at_entry?: number | null;
  reverse_gap_r?: number | null;
  reverse_rule?: string;
  reverse_note?: string;
  r_unit_usd?: number;
  unreal_gross_r?: number | null;
  unreal_pnl_usd?: number | null;
  unreal_basis?: {
    price: number; ts: number; source: string; note: string; age_s: number | null;
  } | null;
  protect_r?: number | null;
  protect_moves?: ProtectMove[];
  protect_moves_total?: number;
}

export interface ProtectMove {
  ts: number;
  from: number;
  to: number;
  stage: number | string;
  reason: string;
  effective_from: number;
}

export interface ChartMeta {
  ema20: number | null;
  protection_4h: number | null;
  protection_1d: number | null;
  reference_bottom: number | null;
}

export interface Health {
  sources: Record<string, any>[];
  ticker: string | null;
  rebuilds: Record<string, any>;
  server_time: string;
}

export interface CycleData {
  ok: boolean;
  market: string;
  range: { from: number; to: number };
  coverage?: { from: number; to: number; days: number; years: number };
  sample?: { from: number; to: number } | null;
  out_of_sample?: { from: number; to: number } | null;
  rows: [number, number][];
  markers: Record<string, any>[];
  years: { ts: number; label: string }[];
  current: { ts: number; price: number };
}

export interface TacticalPosition {
  engine: string; label: string; tf: string;
  side: 'long' | 'short'; qty: number; entry: number;
  entry_ts: number | null; stop: number | null; reverse_level: number | null;
}

export interface TacticalData {
  ok: boolean;
  market: string;
  bars: [number, number, number, number, number][];
  ema20: [number, number][];
  atr14: [number, number][];
  protection_4h: number | null;
  protection_1d: number | null;
  reference_bottom: number | null;
  current: { ts: number; price: number; bar_ts?: number | null };
  projection: { hours: number; bars: number; value: number }[];
  window?: { bars: number; default_bars: number; from: number | null; to: number | null; hours: number };
  stats?: { high: number | null; low: number | null; change_pct: number | null; atr14: number | null };
  positions: TacticalPosition[];
  events: { stops: Record<string, any>[]; fills: Record<string, any>[] };
}


export interface StatsGroup {
  engine: string; label: string;
  trades: number; open: number; wins: number; losses: number; flat: number;
  win_rate: number | null;
  net_r: number; gross_r: number; fee_r: number; funding_r: number; net_usd: number;
  avg_r: number | null; median_r: number | null; std_r: number | null; t_stat: number | null;
  avg_win_r: number | null; avg_loss_r: number | null;
  payoff: number | null; profit_factor: number | null;
  max_dd_r: number; max_dd_at: number | null;
  best_r: number | null; worst_r: number | null;
  avg_bars_held: number | null; avg_mae_r: number | null; avg_mfe_r: number | null;
  stop_hits: number;
  equity: { ts: number; engine?: string; r: number; cum: number; dd: number; price?: number; reason?: string }[];
  max_dd_idx: number;
}

export interface Stats {
  ok: boolean; error?: string; needs_backfill?: boolean;
  mode: string; source: string; generated_at: string;
  config_hash: string | null; risk_budget_usd: number;
  coverage: {
    bars: number | null; daily_bars?: number;
    from: number | null; to: number | null; days: number | null;
    effective_from?: number; source: string; note?: string;
    requested_years?: number; stored_bars?: number; run_elapsed_s?: number | null;
  };
  total: StatsGroup; groups: StatsGroup[];
  by_year: { year: string; trades: number; net_r: number; win_rate: number | null }[];
  r_hist: { bucket: string; count: number }[];
  notes: string[];
  matching_note?: string;
  columns: Record<string, string>;
  funding_coverage?: any;
  open_orders?: Record<string, any>[];
}
