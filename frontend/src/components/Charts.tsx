import React, { useEffect, useMemo, useRef, useState } from 'react';
import * as echarts from 'echarts';
import type { CycleData, Dashboard, TacticalData } from '../types';
import { bj, num } from '../format';

const COLORS = {
  gold: '#f3c46d', green: '#77d4a5', red: '#f5938a', blue: '#84c7e3',
  purple: '#b692e8', text: '#e5edf7', muted: '#8fa3b8', line: '#283a4e',
};
const TF_COLOR: Record<string, string> = { T2: COLORS.blue, T1: COLORS.purple };

export function useChart(option: any, deps: any[], onClick?: (p: any) => void,
                  bind?: (chart: echarts.ECharts) => void) {
  const ref = useRef<HTMLDivElement>(null);
  const chartRef = useRef<echarts.ECharts | null>(null);
  useEffect(() => {
    if (!ref.current) return;
    // 条件渲染会让占位 div 被换掉：旧实例仍绑在已移除的节点上，
    // 直接复用会 setOption 到一个看不见的 canvas（图表一片空白）。
    let chart = chartRef.current;
    if (chart && chart.getDom() !== ref.current) {
      chart.dispose();
      chart = null;
    }
    chart = chart ?? echarts.init(ref.current, undefined, { renderer: 'canvas' });
    chartRef.current = chart;
    // 暴露实例便于本地验收脚本用 convertToPixel 精确定位标记（不参与业务逻辑）
    (ref.current as any).__chart = chart;
    (window as any).__lastChart = chart;
    chart.setOption(option, true);
    const handler = (p: any) => onClick?.(p);
    chart.off('click', handler);
    chart.on('click', handler);
    bind?.(chart);
    const resize = () => chart.resize();
    window.addEventListener('resize', resize);
    return () => window.removeEventListener('resize', resize);
  }, deps);
  useEffect(() => () => { chartRef.current?.dispose(); chartRef.current = null; }, []);
  return ref;
}

export function CycleMap({ data, onOpen, onJump }: {
  data: CycleData;
  onOpen: (t: string, n: React.ReactNode) => void;
  onJump: (ts: number) => void;
}) {
  const [log, setLog] = useState(true);
  const priceAt = (ts: number) => {
    let best = data.rows[0];
    for (const r of data.rows) {
      if (r[0] <= ts) best = r;
      else break;
    }
    return best?.[1] ?? null;
  };
  const marks = data.markers.filter((m) => m.kind === 'bottom' || m.kind === 'top');
  // 独立 scatter 系列承载标记：命中区域稳定，点击能直接拿到 dataIndex（markPoint 的点击不可靠）
  const markPoints = marks.map((m) => {
    const isSignal = m.category === 'signal';
    const isPost = m.category === 'posthoc';
    const color = m.kind === 'bottom' ? COLORS.green : COLORS.red;
    return {
      value: [m.ts * 1000, m.price ?? priceAt(m.ts)],
      symbol: isSignal ? 'triangle' : isPost ? 'diamond' : 'rect',
      symbolRotate: m.kind === 'bottom' ? 0 : 180,
      symbolSize: isSignal ? 14 : 10,
      itemStyle: isSignal
        ? { color }
        : { color: 'rgba(0,0,0,0)', borderColor: color, borderWidth: 1, borderType: 'dashed' },
      label: { show: isSignal, position: m.kind === 'bottom' ? 'bottom' : 'top', formatter: m.kind === 'bottom' ? '底' : '顶', fontSize: 9, color: COLORS.text },
    };
  });
  const option = {
    backgroundColor: 'transparent',
    animation: false,
    grid: { left: 54, right: 22, top: 28, bottom: 30 },
    tooltip: {
      trigger: 'axis', backgroundColor: '#101e30', borderColor: COLORS.line,
      textStyle: { color: COLORS.text, fontSize: 11 },
      formatter: (ps: any[]) => {
        const p = ps[0];
        if (!p) return '';
        return `${bj(Math.floor(p.value[0] / 1000))}<br/>收盘 <b class="mono">${num(p.value[1])}</b> USD`;
      },
    },
    xAxis: {
      type: 'time', axisLine: { lineStyle: { color: COLORS.line } },
      axisLabel: { color: COLORS.muted, fontSize: 10, formatter: (v: number) => new Date(v).getUTCFullYear().toString() },
      splitLine: { show: false },
    },
    yAxis: {
      type: log ? 'log' : 'value', scale: true,
      axisLine: { lineStyle: { color: COLORS.line } },
      axisLabel: { color: COLORS.muted, fontSize: 10, formatter: (v: number) => (v >= 1000 ? `${Math.round(v / 1000)}k` : String(v)) },
      splitLine: { lineStyle: { color: '#1d2d40' } },
    },
    dataZoom: [{ type: 'inside', throttle: 60 }],
    series: [{
      name: 'BTC 日线收盘', type: 'line', data: data.rows.map(([t, c]) => [t * 1000, c]),
      showSymbol: false, lineStyle: { color: COLORS.text, width: 1.2 },
      areaStyle: { color: 'rgba(132,199,227,0.06)' },
      markLine: {
        silent: true, symbol: 'none',
        data: [{
          xAxis: data.current.ts * 1000,
          lineStyle: { color: COLORS.gold, type: 'dashed', width: 1 },
          label: { show: false },
        }],
      },
    }, {
      name: '当前快照', type: 'scatter', z: 5,
      data: [{ value: [data.current.ts * 1000, data.current.price] }],
      symbolSize: 9, itemStyle: { color: COLORS.gold, borderColor: '#0b1420', borderWidth: 1 },
      label: { show: true, position: 'left', formatter: '当前', color: COLORS.gold, fontSize: 10 },
      tooltip: { formatter: () => `当前快照 ${num(data.current.price)}` },
    }, {
      name: '周期事件', type: 'scatter', data: markPoints, z: 6,
      cursor: 'pointer',
      tooltip: {
        formatter: (pp: any) => {
          const m = marks[pp.dataIndex];
          if (!m) return '';
          const cat = m.category === 'signal' ? '当时信号' : m.category === 'posthoc' ? '事后极值' : '人工注释';
          return `周期事件 · ${m.label}<br/><span style="color:${COLORS.muted}">${cat} · 点击看依据</span>`;
        },
      },
    }],
  };
  const onClick = (p: any) => {
    if (p?.seriesType !== 'scatter' || p.dataIndex === undefined) return;
    const m = marks[p.dataIndex];
    if (m) onOpen(`周期事件 · ${m.label}`, <CycleEventBody m={m} onJump={onJump} />);
  };
  const ref = useChart(option, [data, log], onClick);
  const cov = data.coverage;
  const fmt = (t?: number | null) => (t ? new Date(t * 1000).toISOString().slice(0, 10) : '—');
  return (
    <section className="panel chart-panel">
      <div className="chart-head">
        <h2><span className="idx gold">E</span>七年全景 · 周期顶底图 <span className="small muted">{data.market}</span></h2>
        <div className="row wrap">
          <span className="small muted">
            覆盖 {fmt(data.range.from)} → {fmt(data.range.to)}
            {cov ? ` · ${cov.years} 年 / ${cov.days} 根` : ''}
            {data.sample ? ` · 样本内 ${fmt(data.sample.from)} → ${fmt(data.sample.to)}` : ''}
            {data.out_of_sample ? ` · 样本外 ${fmt(data.out_of_sample.from)} → ${fmt(data.out_of_sample.to)}` : ''}
          </span>
          <button className="mode-switch" style={{ padding: 1 }}>
            <button className={log ? 'active' : ''} onClick={() => setLog(true)}>对数</button>
            <button className={!log ? 'active' : ''} onClick={() => setLog(false)}>线性</button>
          </button>
        </div>
      </div>
      <div className="chart-box" id="cycle-chart" ref={ref} />
      <div className="tiny muted">
        实心三角 = 当时信号（收盘即确认，可进绩效）· 空心菱形 = 事后极值（注明此后第 N 根才确认，不进绩效）· 金点 + 金虚线 = 当前快照 · 缩放与轴切换不触发重算
        {data.markers.filter((m) => m.category === 'manual').length ? ' · 方块 = 人工注释' : ''}
      </div>
    </section>
  );
}

function CycleEventBody({ m, onJump }: { m: any; onJump: (ts: number) => void }) {
  const category = m.category === 'signal' ? '当时信号' : m.category === 'posthoc' ? '事后极值' : '人工注释';
  const kindText = m.kind === 'bottom' ? '底部' : m.kind === 'top' ? '顶部' : '注释';
  return (
    <>
      <h3>事件详情</h3>
      <table className="data"><tbody>
        <tr><th>类型</th><td>{kindText} · {category}</td></tr>
        <tr><th>标注</th><td>{m.label}</td></tr>
        <tr><th>时间</th><td className="mono">{bj(m.ts)}</td></tr>
        <tr><th>首次可见</th><td className="mono">{m.first_visible ? bj(m.first_visible) : '尚未确认'}</td></tr>
        <tr><th>口径 / 版本</th><td>{m.rule} <span className="mono muted">（{m.version}）</span></td></tr>
        <tr><th>说明</th><td>{m.reason}</td></tr>
        <tr><th>历史快照</th><td>
          {m.has_snapshot
            ? <>有 · <span className="mono">{bj(m.snapshot_ts)}</span></>
            : '无历史快照（该时点早于已封存快照范围，只能看首次可见时间）'}
        </td></tr>
      </tbody></table>
      {m.has_snapshot
        ? <button className="link" onClick={() => onJump(m.snapshot_ts)}>回到当时 ▾</button>
        : <p className="small muted">样本外事件不提供「回到当时」，避免用今天的视角回看当时并不存在的信息。</p>}
      <p className="muted">当时信号只用到当日及之前的数据，收盘后才可见；事后极值与人工注释不进入策略绩效，也不作为放行依据。</p>
    </>
  );
}

export function TacticalChart({ data, d, onOpen, onJump, showProjection, isLatest, onLatest }: {
  data: TacticalData; d: Dashboard;
  onOpen: (t: string, n: React.ReactNode) => void;
  onJump: (ts: number) => void;
  showProjection: boolean;
  isLatest: boolean;
  onLatest: () => void;
}) {
  const zoomRef = useRef<{ start: number; end: number } | null>(null);
  const [zoomed, setZoomed] = useState(false);

  const bars = data.bars;
  const n = bars.length;
  const futureCount = showProjection ? 18 : 0;
  const total = n + futureCount;
  const times = useMemo(() => bars.map((b) => b[0]), [data]);
  const idxOf = useMemo(() => {
    const m = new Map<number, number>();
    times.forEach((t, i) => m.set(t, i));
    return m;
  }, [times]);
  const labels = useMemo(() => {
    const arr = times.map((t) => bj(Math.floor(t / 1000)));
    const lastMs = times[n - 1] ?? Date.now();
    for (let i = 1; i <= futureCount; i++) arr.push(bj(Math.floor((lastMs + i * 4 * 3600 * 1000) / 1000)));
    return arr;
  }, [times, futureCount]);

  const candle: any[] = bars.map((b) => [b[1], b[2], b[3], b[4]]);
  while (candle.length < total) candle.push(['-', '-', '-', '-']);
  const emaArr: any[] = new Array(total).fill('-');
  data.ema20.forEach(([t, v]) => { const i = idxOf.get(t); if (i !== undefined) emaArr[i] = v; });
  const atrArr: any[] = new Array(total).fill('-');
  data.atr14.forEach(([t, v]) => { const i = idxOf.get(t); if (i !== undefined) atrArr[i] = v; });

  const projLine: any[] = new Array(total).fill('-');
  const projPts: any[] = [];
  if (showProjection && n) {
    const emaStart = emaArr[n - 1];
    projLine[n - 1] = typeof emaStart === 'number' ? emaStart : bars[n - 1][2];
    data.projection.forEach((p) => {
      const i = n - 1 + p.bars;
      if (i < total) {
        projLine[i] = p.value;
        projPts.push({ value: [labels[i], p.value], hours: p.hours });
      }
    });
  }

  const emaNow = data.ema20.length ? data.ema20[data.ema20.length - 1][1] : null;
  const atrNow = data.stats?.atr14 ?? (data.atr14.length ? data.atr14[data.atr14.length - 1][1] : null);
  const closeNow = n ? bars[n - 1][2] : data.current.price;

  // 只在可视价格区间内画线：远在画面外的保护线会把 y 轴压扁，改成标题里的提示
  const highs = bars.map((b) => b[4]);
  const lows = bars.map((b) => b[3]);
  const yMin = highs.length ? Math.min(...lows) : 0;
  const yMax = highs.length ? Math.max(...highs) : 1;
  // 允许 10% 的上下浮动带：参考底常常略微低于区间最低价，仍值得画出来；
  // 另外要求离现价不超过 35%，否则一条远在天边的保护线会把 y 轴拉到把 K 线压成一条缝
  const bandLo = yMin * 0.9, bandHi = yMax * 1.1;
  const inView = (v: number | null | undefined) =>
    v != null && Number.isFinite(v) && v >= bandLo && v <= bandHi
    && Math.abs(v / closeNow - 1) <= 0.35;

  // 价格线用「常量线系列」而不是 markLine：系列数据会参与 y 轴自适应，
  // 缩放历史时轴会跟着重算，而 markLine 的值在轴外会被裁掉。
  const lines: any[] = [];
  const offChart: { label: string; value: number; color: string }[] = [];
  const levelSeries = (label: string, value: number | null | undefined,
                       color: string, type: 'dashed' | 'dotted') => {
    if (value == null) return;
    if (!inView(value)) { offChart.push({ label, value, color }); return; }
    lines.push({
      name: label, type: 'line', silent: true, z: 2, showSymbol: false,
      // category 轴用标量值按索引对齐；写成 [类目名, 值] 会被当成无效点，轴也不会为它扩边
      data: labels.slice(0, n).map(() => value),
      // 末端标签画在「当前」左侧的推演区里，不会撞到右侧价格轴
      endLabel: {
        show: true, distance: 6, align: 'left',
        // 线在底部时把标签抬到线上方，否则会压到 x 轴日期
        verticalAlign: value < closeNow ? 'bottom' : 'top',
        formatter: () => `${label} ${num(value)}`,
        color, fontSize: 9, backgroundColor: 'rgba(11,20,32,.85)', padding: [1, 3],
      },
      lineStyle: { color, type, width: 1 },
      itemStyle: { color },
      tooltip: { show: false },
    });
  };
  levelSeries('4H 保护', data.protection_4h, COLORS.red, 'dashed');
  levelSeries('1D 保护', data.protection_1d, COLORS.purple, 'dashed');
  levelSeries('参考底', data.reference_bottom, COLORS.green, 'dotted');
  const markLines: any[] = n ? [{
    xAxis: labels[n - 1], lineStyle: { color: 'rgba(243,196,109,.55)', type: 'dashed', width: 1 }, label: { show: false },
  }] : [];

  const entries: any[] = [];
  const entryNotes: { text: string; engine: string }[] = [];
  data.positions.forEach((p) => {
    if (p.entry == null) return;
    let i = -1;
    if (p.entry_ts) {
      const tsMs = p.entry_ts * 1000;
      for (let k = 0; k < times.length; k++) if (times[k] <= tsMs) i = k;
    }
    if (i < 0 || !inView(p.entry)) {
      entryNotes.push({ engine: p.engine, text: `${p.engine} ${p.side === 'short' ? '空' : '多'} ${p.qty ?? ''} @ ${num(p.entry)}` });
      return;
    }
    entries.push({
      value: [labels[i], p.entry],
      symbolRotate: p.side === 'short' ? 180 : 0,
      itemStyle: { color: TF_COLOR[p.engine] ?? COLORS.gold },
      label: {
        show: true, position: p.side === 'short' ? 'top' : 'bottom',
        color: TF_COLOR[p.engine] ?? COLORS.gold, fontSize: 9,
        formatter: `${p.engine} ${p.side === 'short' ? '空' : '多'} @${num(p.entry, 0)}`,
      },
    });
  });

  const option = {
    backgroundColor: 'transparent', animation: false,
    grid: { left: 56, right: 52, top: 26, bottom: 46 },
    axisPointer: { link: [{ xAxisIndex: 'all' }], label: { backgroundColor: '#1d2d40', fontSize: 9 } },
    tooltip: {
      trigger: 'axis', axisPointer: { type: 'cross' },
      backgroundColor: '#101e30', borderColor: COLORS.line,
      textStyle: { color: COLORS.text, fontSize: 11 },
      formatter: (ps: any[]) => {
        const k = ps.find((p) => p.seriesType === 'candlestick');
        if (!k) return '';
        const i = k.dataIndex;
        if (i >= n) {
          const p = data.projection.find((x) => x.bars === i - (n - 1));
          return `${k.axisValue}<br/><span style="color:${COLORS.blue}">横盘推演 · EMA20</span> <b class="mono">${p ? num(p.value) : '—'}</b>`
            + `<br/><span style="color:${COLORS.muted};font-size:10px">非价格预测：假设收盘原地不动，EMA20 按 (19/21)^k 收敛到现价</span>`;
        }
        const [t, o, c, l, h] = bars[i];
        const prev = i > 0 ? bars[i - 1][2] : null;
        const chg = prev ? ((c / prev - 1) * 100) : null;
        const amp = o ? ((h - l) / o) * 100 : null;
        const ema = emaArr[i], atr = atrArr[i];
        const out = [`<div style="color:${COLORS.muted};font-size:10px">${bj(Math.floor(t / 1000))} 北京 · 4H 已收盘</div>`];
        out.push(`<div>开 <b class="mono">${num(o)}</b>　收 <b class="mono" style="color:${c >= o ? COLORS.red : COLORS.green}">${num(c)}</b></div>`);
        out.push(`<div>高 <span class="mono">${num(h)}</span>　低 <span class="mono">${num(l)}</span></div>`);
        out.push(`<div>涨跌 <span class="mono">${chg == null ? '—' : `${chg > 0 ? '+' : ''}${chg.toFixed(2)}%`}</span>　振幅 <span class="mono">${amp == null ? '—' : `${amp.toFixed(2)}%`}</span></div>`);
        if (ema != null) {
          const g = ((c - ema) / ema) * 100;
          out.push(`<div>EMA20 <span class="mono">${num(ema)}</span>（价 ${g > 0 ? '上方' : '下方'} ${Math.abs(g).toFixed(2)}%）</div>`);
        }
        if (atr != null) out.push(`<div>ATR14 <span class="mono">${num(atr, 0)}</span></div>`);
        ([['4H 保护', data.protection_4h], ['1D 保护', data.protection_1d], ['参考底', data.reference_bottom]] as [string, number | null][])
          .forEach(([label, v]) => {
            if (v == null) return;
            const gap = ((v - c) / c) * 100;
            const far = Math.abs(gap) > 15;
            const atrGap = atr ? Math.abs(v - c) / atr : null;
            out.push(`<div style="color:${COLORS.muted};font-size:10px">${label} <span class="mono">${num(v)}</span> · ${far ? `距 ${Math.abs(gap).toFixed(1)}%（当前区间外）` : `${gap > 0 ? '上方' : '下方'} ${Math.abs(gap).toFixed(2)}%`}${atrGap != null && atrGap < 20 ? ` · ${Math.round(atrGap)} ATR` : ''}</div>`);
          });
        return out.join('');
      },
    },
    xAxis: {
      type: 'category', data: labels, boundaryGap: true,
      axisLine: { lineStyle: { color: COLORS.line } },
      axisLabel: { color: COLORS.muted, fontSize: 9, formatter: (v: string) => v.slice(5) },
      axisTick: { show: false },
      splitLine: { show: false },
    },
    yAxis: {
      scale: true, position: 'right',
      axisLine: { lineStyle: { color: COLORS.line } },
      axisLabel: { color: COLORS.muted, fontSize: 10, formatter: (v: number) => num(v, 0) },
      splitLine: { lineStyle: { color: '#1d2d40' } },
    },
    dataZoom: [
      {
        type: 'inside', start: zoomRef.current?.start ?? Math.max(0, ((n - (data.window?.default_bars ?? 90)) / total) * 100),
        end: zoomRef.current?.end ?? 100, throttle: 60, minValueSpan: 20,
      },
      {
        type: 'slider', height: 14, bottom: 6, borderColor: COLORS.line,
        fillerColor: 'rgba(243,196,109,.12)', handleStyle: { color: COLORS.gold },
        textStyle: { color: COLORS.muted, fontSize: 9 }, dataBackground: { lineStyle: { color: '#3a4f66' }, areaStyle: { color: '#223347' } },
        start: zoomRef.current?.start ?? Math.max(0, ((n - (data.window?.default_bars ?? 90)) / total) * 100),
        end: zoomRef.current?.end ?? 100, minValueSpan: 20,
      },
    ],
    series: [
      {
        name: '4H K 线', type: 'candlestick', data: candle, z: 3,
        itemStyle: { color: COLORS.red, color0: COLORS.green, borderColor: COLORS.red, borderColor0: COLORS.green },
        markArea: futureCount ? {
          silent: true,
          itemStyle: { color: 'rgba(132,199,227,.07)' },
          label: { show: true, position: 'insideTop', offset: [0, 16], color: COLORS.blue, fontSize: 9, formatter: '横盘推演 18 根 / 72h' },
          data: [[{ xAxis: labels[n - 1] }, { xAxis: labels[total - 1] }]],
        } : undefined,
        markLine: { silent: true, symbol: 'none', data: markLines, emphasis: { disabled: true } },
      },
      {
        name: 'EMA20', type: 'line', data: emaArr, z: 4,
        showSymbol: false, smooth: true, connectNulls: false, lineStyle: { color: COLORS.gold, width: 1.4 },
      },
      {
        name: '横盘推演', type: 'line', data: projLine, z: 5,
        showSymbol: false, connectNulls: true,
        lineStyle: { color: COLORS.blue, type: 'dashed', width: 1.1 },
      },
      {
        name: '推演点', type: 'scatter', data: projPts, z: 6,
        symbolSize: 4, itemStyle: { color: COLORS.blue },
        tooltip: { formatter: (p: any) => `横盘推演 <b class="mono">${num(p.value[1])}</b>` },
      },
      {
        name: '当前', type: 'scatter', z: 8,
        data: n ? [{ value: [labels[n - 1], closeNow] }] : [],
        symbolSize: 8, itemStyle: { color: COLORS.gold, borderColor: '#0b1420', borderWidth: 1 },
        label: { show: true, position: 'left', formatter: `当前 ${num(closeNow)}`, color: COLORS.gold, fontSize: 9 },
        tooltip: { formatter: () => `当前 <span class="mono">${num(closeNow)}</span>` },
      },
      ...lines,
      {
        name: '持仓入场', type: 'scatter', data: entries, z: 7, cursor: 'pointer',
        symbol: 'arrow', symbolSize: 9,
        tooltip: {
          formatter: (pp: any) => {
            const e = entries[pp.dataIndex];
            if (!e) return '';
            return `${e.label.formatter}<br/><span style="color:${COLORS.muted}">点击回到入场那根</span>`;
          },
        },
      },
    ],
  };

  const defStart = total > 0 ? Math.max(0, ((n - (data.window?.default_bars ?? 90)) / total) * 100) : 0;
  const ref = useChart(option, [data, showProjection], (p: any) => {
    if (p.seriesName === '持仓入场') {
      const e = entries[p.dataIndex];
      const i = labels.indexOf(e?.value?.[0]);
      if (i >= 0 && times[i]) onJump(Math.floor(times[i] / 1000));
      return;
    }
    if (p.seriesName === '当前') return;
    const i = p.dataIndex;
    if (i === undefined || i >= n) return;
    onJump(Math.floor(times[i] / 1000));
  }, (chart) => {
    chart.off('datazoom');
    chart.on('datazoom', () => {
      const dz: any = (chart.getOption() as any)?.dataZoom?.[0];
      if (!dz) return;
      const start = typeof dz.start === 'number' ? dz.start : defStart;
      const end = typeof dz.end === 'number' ? dz.end : 100;
      zoomRef.current = { start, end };
      setZoomed(start > defStart + 0.6 || end < 99.4);
    });
  });

  const resetZoom = () => {
    zoomRef.current = null;
    setZoomed(false);
    const chart: any = (ref.current as any)?.__chart;
    if (chart) chart.dispatchAction({ type: 'dataZoom', start: defStart, end: 100 });
  };

  const win = data.window;
  const fmt = (t?: number | null) => (t ? new Date(t * 1000).toISOString().slice(0, 10) : '—');
  return (
    <section className="panel chart-panel" id="sec-i">
      <div className="chart-head">
        <h2><span className="idx gold">I</span>战术图 · 4H <span className="small muted">{data.market}</span></h2>
        <div className="row wrap">
          <span className="pill">视窗 {data.window?.default_bars ?? 90} 根 · 可回看 {n} 根</span>
          <span className="pill" style={{ color: COLORS.gold }}>EMA20 {num(emaNow)}</span>
          <span className="pill">ATR14 {num(atrNow, 0)}</span>
          <span className="pill" style={{ color: COLORS.gold }}>现价 {num(closeNow)}</span>
          <span className="pill" style={{ color: COLORS.red }}>4H 保护 {data.protection_4h == null ? "未启用" : num(data.protection_4h)}</span>
          <span className="pill" style={{ color: COLORS.purple }}>1D 保护 {data.protection_1d == null ? "未启用" : num(data.protection_1d)}</span>
          {data.reference_bottom != null && <span className="pill" style={{ color: COLORS.green }}>参考底 {num(data.reference_bottom)}</span>}
          <button className="link" onClick={() => onOpen('4H 战术图说明', <TacticalDetail d={d} data={data} />)}>说明 ▾</button>
          <button className="status-btn" disabled={isLatest && !zoomed}
            onClick={() => { resetZoom(); if (!isLatest) onLatest(); }}>
            {isLatest && !zoomed ? '已在最新' : '回到最新'}
          </button>
        </div>
      </div>
      <div className="chart-box tall" id="tactical-chart" ref={ref} />
      <div className="tiny muted">
        {n} 根 4H（{fmt(win?.from)} → {fmt(win?.to)}，共 {win ? ((win.bars * 4) / 24).toFixed(1) : '—'} 天）
        · 默认视窗最近 {data.window?.default_bars ?? 90} 根（约 15 天），滑块可往回拖历史
        {zoomed ? ' · 当前为历史视窗' : ''} · 十字线读 OHLC / EMA20 / ATR 与到保护线的距离
      </div>
      <div className="tiny muted">
        {showProjection ? `虚线区 = 横盘推演（18 根，非预测）：${data.projection.map((p) => `${p.hours}h ${num(p.value, 0)}`).join(' / ')}。` : ''}
        {offChart.length ? `${offChart.map((o) => `${o.label} ${num(o.value)}`).join('、')} 在当前价格区间外，未画线。` : ''}
        {entryNotes.length ? `入场 ${entryNotes.map((e) => e.text).join('、')} 已在回看区间之外。` : ''}
      </div>
      <div className="row wrap" style={{ marginTop: 4 }}>
        {data.positions.map((p) => (
          <span key={p.engine} className="pill" style={{ color: TF_COLOR[p.engine] ?? COLORS.gold }}>
            {p.engine} {p.tf} {p.side === 'short' ? '空' : '多'} {p.qty} @ {num(p.entry)}
            {p.stop != null ? ` · 保护 ${num(p.stop)}` : ' · 无保护位'}
          </span>
        ))}
        {!data.positions.length && <span className="tiny muted">当前无持仓：画面只有均线、参考底与推演</span>}
      </div>
    </section>
  );
}

function TacticalDetail({ d, data }: { d: Dashboard; data: TacticalData }) {
  return (
    <>
      <h3>这张图读什么</h3>
      <table className="data"><tbody>
        <tr><th>K 线</th><td>4H 已收盘 K 线，默认视窗最近 90 根（约 15 天）；滑块可往回拖 {data.window?.bars ?? 0} 根历史</td></tr>
        <tr><th>EMA20</th><td>动态防底均线，跨全部历史计算后截取视窗，不是从视窗第一根重新起算</td></tr>
        <tr><th>保护线</th><td>T2 为 4H 保护、T1 为日线保护；只画在当前价格附近，远在画面外的写在图下方提示里，避免压扁 y 轴</td></tr>
        <tr><th>参考底</th><td>人工登记的平衡底价位，只作参照，不触发任何交易</td></tr>
        <tr><th>箭头</th><td>当前持仓的入场点，点击回到那根 K 线所在的快照</td></tr>
      </tbody></table>
      <h3>横盘投影公式</h3>
      <p>E(k) = C + (E − C) × (19/21)^k；24/48/72 小时对应 6/12/18 根 4H，只表示缺口收敛，不是价格预测。</p>
      <table className="data"><thead><tr><th>小时</th><th>根数</th><th>投影价</th></tr></thead><tbody>
        <tr><td>0</td><td>0</td><td className="mono">{num(data.current.price)}</td></tr>
        {data.projection.map((p) => <tr key={p.hours}><td>{p.hours}h</td><td>{p.bars}</td><td className="mono">{num(p.value)}</td></tr>)}
      </tbody></table>
      <p className="small muted">当前 C = {num(data.current.price)}，E（EMA20）= {num(d.chart.ema20)}。</p>
      <h3>持仓与保护位</h3>
      <table className="data"><thead><tr><th>引擎</th><th>方向</th><th>数量</th><th>入场</th><th>保护</th></tr></thead><tbody>
        {data.positions.map((p) => (
          <tr key={p.engine}>
            <td>{p.engine}（{p.tf}）</td>
            <td>{p.side === 'short' ? '空' : '多'}</td>
            <td className="mono">{p.qty}</td>
            <td className="mono">{num(p.entry)}</td>
            <td className="mono">{num(p.stop)}</td>
          </tr>
        ))}
        {!data.positions.length && <tr><td colSpan={5}>无持仓</td></tr>}
      </tbody></table>
      <h3>保护位变动（按实际时间）</h3>
      <pre className="json">{JSON.stringify(data.events.stops, null, 2)}</pre>
      <h3>成交事件</h3>
      <pre className="json">{JSON.stringify(data.events.fills, null, 2)}</pre>
    </>
  );
}
