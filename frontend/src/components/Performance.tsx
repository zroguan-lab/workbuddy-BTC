import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { api } from '../api';
import type { Mode, Stats } from '../types';
import { bj, num } from '../format';
import { useChart } from './Charts';

type Open = (title: string, body: React.ReactNode) => void;
type Source = 'ledger' | 'backtest';

const C = {
  gold: '#f3c46d', green: '#77d4a5', red: '#f5938a', blue: '#84c7e3',
  muted: '#8fa3b8', line: '#283a4e', purple: '#b692e8',
};

const ENGINE_COLOR: Record<string, string> = { DB: C.green, T2: C.blue, T1: C.purple, ALL: C.gold };

function sign(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return 'muted';
  return v > 0 ? 'red' : v < 0 ? 'green' : 'muted';
}

function wr(v: number | null | undefined, digits = 0): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—';
  return `${(v * 100).toFixed(digits)}%`;
}

function rText(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—';
  return `${v > 0 ? '+' : ''}${v.toFixed(2)}R`;
}

export function Performance({ mode, onOpen }: { mode: Mode; onOpen: Open }) {
  const [source, setSource] = useState<Source>('ledger');
  const [years, setYears] = useState(3);
  const [stats, setStats] = useState<Stats | null>(null);
  const [busy, setBusy] = useState(false);
  const [polling, setPolling] = useState(false);
  const [backfill, setBackfill] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);

  const load = useCallback((refresh = false) => {
    setBusy(true);
    api.stats(mode, source, years, refresh)
      .then((s) => { setStats(s); setErr(null); })
      .catch((e) => { setStats(null); setErr(String(e)); })
      .finally(() => setBusy(false));
  }, [mode, source, years]);

  useEffect(() => { load(); }, [load]);

  // 回补任务在后台跑：只有点了回补才轮询，避免每 2.5s 打一次接口
  useEffect(() => {
    if (!polling) return;
    let alive = true;
    const tick = () => api.researchStatus().then((st) => {
      if (!alive) return;
      setBackfill(st);
      if (st?.backfill?.running) {
        setTimeout(tick, 2500);
      } else {
        setPolling(false);
        load(true);
      }
    }).catch(() => { if (alive) setTimeout(tick, 4000); });
    tick();
    return () => { alive = false; };
  }, [polling, load]);

  const startBackfill = () => {
    setPolling(true);
    api.researchBackfill(years).then(() => api.researchStatus().then(setBackfill)).catch(() => {});
  };

  // 切来源/模式后旧数据不能配新口径一起显示：口径行与 KPI 必须来自同一次查询
  const expectedMode = mode === 'demo' ? 'demo' : 'paper';
  const stale = !!stats && (stats.source !== source
    || (source === 'ledger' && stats.mode !== expectedMode));
  const total = stale ? undefined : stats?.total;
  const coverage = stale ? undefined : stats?.coverage;

  const eqOption = useMemo(() => {
    const pts = stats?.total.equity ?? [];
    if (!pts.length) return null;
    return {
      animation: false,
      backgroundColor: 'transparent',
      grid: { left: 44, right: 46, top: 16, bottom: 22 },
      tooltip: {
        trigger: 'axis',
        backgroundColor: 'rgba(13,26,42,.95)', borderColor: C.line,
        textStyle: { color: '#e5edf7', fontSize: 11 },
        formatter: (ps: any[]) => {
          const p = ps.find((x) => x.seriesName === '累计净 R') ?? ps[0];
          const d = p.data as any;
          const src = d?.src ?? {};
          return `${bj(p.value?.[0] ? Math.floor(p.value[0] / 1000) : 0)}<br/>`
            + `<b class="mono" style="color:${C.gold}">${rText(d?.value?.[1] ?? p.value?.[1])}</b> 累计<br/>`
            + `<span style="color:${C.muted};font-size:10px">本笔 ${rText(src.r)} · ${src.engine ?? ''}`
            + `${src.reason ? ' · ' + src.reason : ''}</span>`;
        },
      },
      xAxis: {
        type: 'time',
        axisLabel: {
          color: C.muted, fontSize: 9, hideOverlap: true,
          // 时间轴默认会冒出孤零零的「17」（日号），改成 M/D 更好读
          formatter: (v: number) => {
            const d = new Date(v);
            return `${d.getUTCMonth() + 1}/${d.getUTCDate()}`;
          },
        },
        axisLine: { lineStyle: { color: C.line } },
        splitLine: { show: false },
      },
      yAxis: [
        {
          type: 'value', name: 'R', nameTextStyle: { color: C.muted, fontSize: 9 },
          axisLabel: { color: C.muted, fontSize: 9 },
          splitLine: { lineStyle: { color: 'rgba(40,58,78,.5)' } },
        },
        {
          type: 'value', name: 'DD', nameTextStyle: { color: C.muted, fontSize: 9 },
          axisLabel: { color: C.muted, fontSize: 9, formatter: (v: number) => v.toFixed(0) },
          splitLine: { show: false }, max: 0,
        },
      ],
      series: [
        {
          name: '回撤', type: 'line', yAxisIndex: 1, showSymbol: false, silent: true,
          // 只留线：面积填充会把净值线压在色块顶端，读起来像两块叠在一起
          lineStyle: { color: 'rgba(245,147,138,.42)', width: 1, type: 'dotted' },
          data: pts.map((p) => [p.ts * 1000, p.dd]),
        },
        {
          name: '累计净 R', type: 'line', showSymbol: false, z: 5,
          lineStyle: { color: C.gold, width: 1.8 },
          data: pts.map((p) => ({ value: [p.ts * 1000, p.cum], src: p })),
          markLine: {
            silent: true, symbol: 'none',
            data: [{ yAxis: 0, lineStyle: { color: C.line, type: 'solid', width: 1 } }],
            label: { show: false },
          },
          markPoint: (() => {
            const worst = stats?.total.equity[stats.total.max_dd_idx];
            return worst ? {
              symbol: 'pin', symbolSize: 30, itemStyle: { color: C.red },
              label: { color: '#0b1420', fontSize: 9, formatter: 'DD' },
              data: [{ coord: [worst.ts * 1000, worst.cum] }],
            } : { data: [] };
          })(),
        },
      ],
    };
  }, [stats]);
  const eqRef = useChart(eqOption ?? { animation: false, series: [] }, [eqOption]);

  const histOption = useMemo(() => {
    const hist = stats?.r_hist ?? [];
    if (!hist.length || hist.every((h) => h.count === 0)) return null;
    return {
      animation: false,
      backgroundColor: 'transparent',
      grid: { left: 30, right: 12, top: 14, bottom: 34 },
      tooltip: {
        trigger: 'axis', backgroundColor: 'rgba(13,26,42,.95)', borderColor: C.line,
        textStyle: { color: '#e5edf7', fontSize: 11 },
        formatter: (ps: any[]) => `${ps[0].axisValue}<br/><b class="mono">${ps[0].value} 笔</b>`,
      },
      xAxis: {
        type: 'category', data: hist.map((h) => h.bucket),
        axisLabel: { color: C.muted, fontSize: 8, interval: 0, rotate: 38 },
        axisLine: { lineStyle: { color: C.line } },
      },
      yAxis: {
        type: 'value', axisLabel: { color: C.muted, fontSize: 9 },
        splitLine: { lineStyle: { color: 'rgba(40,58,78,.5)' } },
      },
      series: [{
        type: 'bar', barWidth: '62%',
        data: hist.map((h) => ({
          value: h.count,
          itemStyle: { color: h.bucket.startsWith('-') || h.bucket.startsWith('≤') ? C.green : C.gold },
        })),
        label: { show: true, position: 'top', color: C.muted, fontSize: 8, formatter: '{c}' },
      }],
    };
  }, [stats]);
  const histRef = useChart(histOption ?? { animation: false, series: [] }, [histOption]);

  const scopeNote = source === 'ledger'
    ? '样本 = 已封存 4H 快照重放出的模拟账本，长度受封存范围限制'
    : `样本 = 研究库 4H 长历史（${coverage?.bars ?? 0} 根 / ${coverage?.days ?? 0} 天），内存撮合、不写快照`;

  return (
    <section className="panel perf" id="perf-panel">
      <div className="section-title">
        <span className="perf-title">
          <span className="idx">09</span><b>绩效复盘</b>
          <span className="tiny muted perf-sub"> · 这套规则到底赚不赚</span>
        </span>
        <span className="row wrap" style={{ gap: 6 }}>
          <div className="mode-switch">
            <button className={source === 'ledger' ? 'active' : ''} onClick={() => setSource('ledger')}>在线账本</button>
            <button className={source === 'backtest' ? 'active' : ''} onClick={() => setSource('backtest')}>长样本回测</button>
          </div>
          {source === 'backtest' && (
            <>
              <select
                className="mini-select" value={years}
                onChange={(e) => setYears(Number(e.target.value))}
              >
                {[1, 2, 3, 5, 8].map((y) => <option key={y} value={y}>{y} 年</option>)}
              </select>
              <button className="status-btn" onClick={startBackfill} disabled={polling}>
                {polling ? '回补中…' : '回补 4H 历史'}
              </button>
            </>
          )}
          <button className="link" onClick={() => load(true)}>{busy ? '刷新中…' : '刷新'}</button>
        </span>
      </div>

      <div className="tiny muted" style={{ marginBottom: 8 }}>
        {scopeNote}
        {coverage?.from ? ` · ${bj(coverage.from)} → ${bj(coverage.to)}` : ''}
        {stats?.config_hash ? ` · 参数 ${stats.config_hash}` : ''}
        {source === 'backtest' && coverage?.run_elapsed_s
          ? ` · 本次回测耗时 ${coverage.run_elapsed_s}s（缓存命中则不重跑）` : ''}
        {coverage?.note ? <span className="gold"> · {coverage.note}</span> : null}
      </div>

      {stats?.matching_note && !stale && (
        <div className="market-note warn" style={{ marginBottom: 10 }}>
          <b>待重算</b>
          <span>{stats.matching_note}</span>
        </div>
      )}

      {polling && (
        <div className="tiny muted" style={{ marginBottom: 8 }}>
          后台回补中：{backfill?.backfill?.running ? '运行中' : '已完成'}
          {backfill?.coverage?.bars ? ` · 已存 ${backfill.coverage.bars} 根 4H` : ''}
          {backfill?.backfill?.error ? ` · 失败：${backfill.backfill.error}` : ''}
        </div>
      )}

      {(!stats || stale) && (
        <div className="empty">
          {busy || stale ? (source === 'backtest'
            ? '正在内存回测（首次约 8–15 秒，之后走缓存）…'
            : '正在读取账本…') : (err ?? '暂无绩效数据')}
        </div>
      )}

      {stats && stats.ok === false && !stale && (
        <div className="perf-empty">
          <div><b className="gold">还差数据</b>：{stats.error ?? '未知原因'}</div>
          <div className="tiny muted" style={{ marginTop: 6 }}>
            长样本回测需要先回补 4H 长历史（约 3 年 6570 根，分页拉取，通常 1–2 分钟）。
          </div>
          <button className="status-btn" style={{ marginTop: 8 }} onClick={startBackfill} disabled={polling}>
            {polling ? '回补中…' : '回补 4H 历史'}
          </button>
        </div>
      )}

      {stats && stats.ok && total && (
        <>
          <div className="stat-grid">
            <div className="stat">
              <span>交易笔数</span>
              <b className="mono">{total.trades}</b>
              <i>{total.open ? `另有 ${total.open} 笔持仓中` : '全部已平仓'}</i>
            </div>
            <div className="stat">
              <span>胜率</span>
              <b className="mono">{wr(total.win_rate, 1)}</b>
              <i>{total.wins} 胜 / {total.losses} 负{total.flat ? ` / ${total.flat} 平` : ''}</i>
            </div>
            <div className="stat">
              <span>期望 R</span>
              <b className={`mono ${sign(total.avg_r)}`}>{rText(total.avg_r)}</b>
              <i>{total.t_stat === null ? '样本不足，t 值不可算'
                : `t=${total.t_stat}${Math.abs(total.t_stat) >= 2 ? ' · 达 2' : ' · 未达 2'}`}</i>
            </div>
            <div className="stat">
              <span>累计净 R</span>
              <b className={`mono ${sign(total.net_r)}`}>{rText(total.net_r)}</b>
              <i>≈ {num(total.net_usd, 0)} USD（按 {num(stats.risk_budget_usd, 0)} 预算/笔）</i>
            </div>
            <div className="stat">
              <span>最大回撤</span>
              <b className="mono green">−{num(total.max_dd_r, 2)}R</b>
              <i>{total.max_dd_at ? `谷底 ${bj(total.max_dd_at)}` : '—'}</i>
            </div>
            <div className="stat">
              <span>盈亏比 / PF</span>
              <b className="mono">{total.payoff === null ? '—' : total.payoff.toFixed(2)}</b>
              <i>PF {total.profit_factor === null ? '—' : total.profit_factor}</i>
            </div>
          </div>

          <div className="perf-charts">
            <div className="perf-chart">
              <div className="tiny muted">累计净 R 曲线（右轴为回撤，标 pin 为最大回撤点）</div>
              <div className="chart-box" id="perf-equity" ref={eqRef} />
            </div>
            <div className="perf-chart">
              <div className="tiny muted">单笔净 R 分布（6 笔以上才值得看形状）</div>
              <div className="chart-box" id="perf-hist" ref={histRef} />
            </div>
          </div>

          <div className="table-scroll" style={{ marginTop: 8 }}>
            <table className="data perf-table">
              <thead>
                <tr>
                  <th>引擎</th><th className="right">笔数</th><th className="right">胜率</th>
                  <th className="right">净 R</th><th className="right">期望 R</th>
                  <th className="right">均盈</th><th className="right">均亏</th>
                  <th className="right">PF</th><th className="right">回撤</th>
                  <th className="right">持仓(4H)</th><th className="right">MAE</th><th className="right">MFE</th>
                  <th className="right">止损出场</th>
                </tr>
              </thead>
              <tbody>
                {stats.groups.map((g) => {
                  const blank = g.trades === 0 && g.open === 0;
                  return (
                    <tr key={g.engine}>
                      <td><span style={{ color: ENGINE_COLOR[g.engine] }}>{g.label}</span></td>
                      <td className="right mono">{blank ? '0' : `${g.trades}${g.open ? `(+${g.open})` : ''}`}</td>
                      <td className="right mono">{blank ? '—' : wr(g.win_rate)}</td>
                      <td className={`right mono ${blank ? 'muted' : sign(g.net_r)}`}>{blank ? '未开闸' : rText(g.net_r)}</td>
                      <td className={`right mono ${sign(g.avg_r)}`}>{rText(g.avg_r)}</td>
                      <td className="right mono">{rText(g.avg_win_r)}</td>
                      <td className="right mono">{rText(g.avg_loss_r)}</td>
                      <td className="right mono">{g.profit_factor === null ? '—' : g.profit_factor}</td>
                      <td className="right mono green">{blank ? '—' : `−${num(g.max_dd_r, 2)}`}</td>
                      <td className="right mono">{g.avg_bars_held === null ? '—' : num(g.avg_bars_held, 1)}</td>
                      <td className="right mono">{g.avg_mae_r === null ? '—' : `${g.avg_mae_r.toFixed(2)}R`}</td>
                      <td className="right mono">{g.avg_mfe_r === null ? '—' : `+${g.avg_mfe_r.toFixed(2)}R`}</td>
                      <td className="right mono">{g.stop_hits}</td>
                    </tr>
                  );
                })}
                <tr className="sum-row">
                  <td>合计</td>
                  <td className="right mono">{total.trades}{total.open ? `(+${total.open})` : ''}</td>
                  <td className="right mono">{wr(total.win_rate)}</td>
                  <td className={`right mono ${sign(total.net_r)}`}>{rText(total.net_r)}</td>
                  <td className={`right mono ${sign(total.avg_r)}`}>{rText(total.avg_r)}</td>
                  <td className="right mono">{rText(total.avg_win_r)}</td>
                  <td className="right mono">{rText(total.avg_loss_r)}</td>
                  <td className="right mono">{total.profit_factor === null ? '—' : total.profit_factor}</td>
                  <td className="right mono green">−{num(total.max_dd_r, 2)}</td>
                  <td className="right mono">{total.avg_bars_held === null ? '—' : num(total.avg_bars_held, 1)}</td>
                  <td className="right mono">{total.avg_mae_r === null ? '—' : `${total.avg_mae_r.toFixed(2)}R`}</td>
                  <td className="right mono">{total.avg_mfe_r === null ? '—' : `+${total.avg_mfe_r.toFixed(2)}R`}</td>
                  <td className="right mono">{total.stop_hits}</td>
                </tr>
              </tbody>
            </table>
          </div>

          <div className="perf-foot">
            <div className="perf-col">
              <div className="tiny muted" style={{ marginBottom: 4 }}>分年</div>
              <table className="data tiny-table">
                <thead><tr><th>年</th><th className="right">笔数</th><th className="right">胜率</th><th className="right">净 R</th></tr></thead>
                <tbody>
                  {stats.by_year.map((y) => (
                    <tr key={y.year}>
                      <td className="mono">{y.year}</td>
                      <td className="right mono">{y.trades}</td>
                      <td className="right mono">{wr(y.win_rate)}</td>
                      <td className={`right mono ${sign(y.net_r)}`}>{rText(y.net_r)}</td>
                    </tr>
                  ))}
                  {!stats.by_year.length && <tr><td colSpan={4} className="muted">无平仓记录</td></tr>}
                </tbody>
              </table>
            </div>
            <div className="perf-col grow">
              <div className="tiny muted" style={{ marginBottom: 4 }}>口径与提醒</div>
              <ul className="perf-notes">
                {stats.notes.map((n, i) => <li key={i}>{n}</li>)}
                <li className="muted">
                  净 R =（价格损益 − 双边手续费 + 带符号资金费）/ 入场冻结风险；
                  MAE/MFE 为价格口径、不含费用。点「刷新」会带 refresh 重新回测。
                </li>
              </ul>
              <button
                className="link" style={{ marginTop: 4 }}
                onClick={() => onOpen('绩效口径', (
                  <div>
                    <ul className="perf-notes">
                      {Object.entries(stats.columns).map(([k, v]) => <li key={k}><b>{k}</b>：{v}</li>)}
                      <li><b>样本边界</b>：{coverage?.source}{coverage?.note ? ` · ${coverage.note}` : ''}</li>
                      <li><b>可交易起点</b>：{coverage?.effective_from ? bj(coverage.effective_from) + '（EMA50 预热后）' : '—'}</li>
                    </ul>
                  </div>
                ))}
              >
                看完整口径
              </button>
            </div>
          </div>
        </>
      )}
    </section>
  );
}
