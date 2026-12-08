export const num = (v: any, digits = 2): string => {
  if (v === null || v === undefined || v === '' || (typeof v === 'number' && !Number.isFinite(v))) return '—';
  if (typeof v === 'string') return v;
  if (Array.isArray(v)) return v.map((x) => num(x, digits)).join(' / ');
  return v.toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits });
};

export const pct = (v: any, digits = 2): string => {
  if (v === null || v === undefined || !Number.isFinite(Number(v))) return '—';
  const x = Number(v);
  return `${x > 0 ? '+' : ''}${x.toFixed(digits)}%`;
};

export const bj = (ts: number | null | undefined): string => {
  if (!ts) return '—';
  const d = new Date(ts * 1000 + 8 * 3600 * 1000);
  return d.toISOString().slice(0, 16).replace('T', ' ');
};

export const utc = (ts: number | null | undefined): string => {
  if (!ts) return '—';
  return new Date(ts * 1000).toISOString().slice(0, 16).replace('T', ' ') + 'Z';
};

export const ago = (ts: number | null | undefined): string => {
  if (!ts) return '—';
  const d = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (d < 60) return `${d}秒前`;
  if (d < 3600) return `${Math.floor(d / 60)}分钟前`;
  return `${Math.floor(d / 3600)}小时前`;
};
