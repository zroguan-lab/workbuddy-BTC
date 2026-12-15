import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api } from './api';
import type { CycleData, Dashboard, Mode, TacticalData } from './types';
import { bj } from './format';
import { AlertStrip, EngineCards, MarketHeader, MetricStrip, VerdictBanner } from './components/Panels';
import { TodayBar } from './components/TodayBar';
import { CycleMap, TacticalChart } from './components/Charts';
import { DetailDrawer, type DrawerState } from './components/Drawer';
import { Performance } from './components/Performance';

export default function App() {
  // 默认落在真实行情；演示数据只在手动切换时进入，避免把合成序列当行情看
  const [mode, setMode] = useState<Mode>('paper');
  const [asOf, setAsOf] = useState<number | null>(null);
  const [times, setTimes] = useState<number[]>([]);
  const [data, setData] = useState<Dashboard | null>(null);
  const [cycle, setCycle] = useState<CycleData | null>(null);
  const [tactical, setTactical] = useState<TacticalData | null>(null);
  const [drawer, setDrawer] = useState<DrawerState | null>(null);
  const [projection, setProjection] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  // 默认进入「只看三件事」：日常只需要 I 图 / G·H 卡 / B 判词，其余折叠
  const [focus, setFocus] = useState(() => localStorage.getItem('wb.focus') !== '0');
  // 记住进入回放前用的模式，退出回放时回到它，而不是硬切到 demo
  const prevMode = useRef<Mode>('demo');

  useEffect(() => { localStorage.setItem('wb.focus', focus ? '1' : '0'); }, [focus]);

  const open = useCallback((title: string, body: React.ReactNode) => setDrawer({ title, body }), []);

  useEffect(() => {
    api.snapshots(mode).then((r) => {
      setTimes(r.times ?? []);
      if (mode === 'replay') setAsOf((prev) => prev ?? r.times?.[0] ?? null);
    }).catch(() => setTimes([]));
  }, [mode]);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    Promise.all([
      api.dashboard(mode, mode === 'replay' ? asOf : null),
      api.chartCycle(mode, mode === 'replay' ? asOf : null),
      api.chart4h(mode, mode === 'replay' ? asOf : null),
    ]).then(([dash, cyc, tac]) => {
      if (!alive) return;
      setData(dash); setCycle(cyc.ok ? cyc : null); setTactical(tac.ok ? tac : null);
      setError(dash.ok ? null : (dash.error ?? '无数据'));
      setLoading(false);
    }).catch((e) => { if (alive) { setError(String(e)); setLoading(false); } });
    return () => { alive = false; };
  }, [mode, asOf]);

  useEffect(() => {
    const es = new EventSource('/api/stream');
    const handler = () => {
      if (mode === 'replay') return;
      api.dashboard(mode).then((d) => { if (d.ok && !document.querySelector('.overlay')) setData(d); }).catch(() => {});
    };
    es.addEventListener('snapshot', handler);
    return () => es.close();
  }, [mode]);

  const changeMode = useCallback((m: Mode) => {
    if (m !== 'replay') prevMode.current = m;
    setMode(m);
    setAsOf(null);
  }, []);

  // 真实行情不可用时（空库断网、永续源未回补）自动回落到演示，避免白屏；
  // 只回落一次，用户手动切回 paper 不再打扰。
  const fellBack = useRef(false);
  useEffect(() => {
    if (!data || data.ok) return;
    if (mode !== 'paper' || fellBack.current) return;
    fellBack.current = true;
    setMode('demo');
  }, [data, mode]);

  const backToLatest = useCallback(() => {
    setMode(prevMode.current === 'replay' ? 'demo' : prevMode.current);
    setAsOf(null);
  }, []);

  const jump = useCallback((ts: number) => {
    setMode('replay');
    setAsOf(ts);
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }, []);

  const goTo = useCallback((id: string) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }, []);

  const sliderIndex = useMemo(() => {
    if (!asOf || times.length === 0) return 0;
    const nearest = times.reduce((best, t, i) => Math.abs(t - asOf) < Math.abs(times[best] - asOf) ? i : best, 0);
    return nearest;
  }, [asOf, times]);

  if (loading && !data) return <div className="app panel pad">正在加载工作台…</div>;
  if (!data || !data.ok) {
    return (
      <div className="app panel pad">
        <h2 className="gold">暂无可用快照</h2>
        <p>{error ?? '后端尚未完成数据初始化。'}</p>
        <p className="muted">可用范围：{JSON.stringify((data as any)?.available ?? {})}</p>
        <button className="status-btn" onClick={() => { setMode('demo'); setAsOf(null); }}>回到演示模式</button>
      </div>
    );
  }

  const replayBar = (
    <section className="panel replay-bar">
      <span className="small"><b className="gold">回放</b> 北京时间 {bj(asOf ?? data.as_of)}</span>
      <input
        type="range" min={0} max={Math.max(0, times.length - 1)} value={sliderIndex}
        onChange={(e) => { const t = times[Number(e.target.value)]; if (t) { setMode('replay'); setAsOf(t); } }}
      />
      <button className="status-btn" onClick={backToLatest}>回到最新</button>
      <label className="chk"><input type="checkbox" checked={projection} onChange={(e) => setProjection(e.target.checked)} />横盘推演</label>
      <span className="tiny muted">回放模式整页锁定同一 as_of，暂停最新推送覆盖</span>
    </section>
  );

  const chartEl = tactical && (
    <TacticalChart
      data={tactical} d={data} onOpen={open} onJump={jump} showProjection={projection}
      isLatest={mode !== 'replay'}
      onLatest={backToLatest}
    />
  );

  return (
    <div className="app">
      <MarketHeader d={data} mode={mode} onMode={changeMode} onOpen={open} />

      <TodayBar
        d={data} tactical={tactical} focus={focus}
        onToggle={() => setFocus((v) => !v)} onGo={goTo}
      />

      {focus ? (
        <>
          {replayBar}
          {chartEl}
          <EngineCards d={data} mode={mode} onOpen={open} onJump={jump} />
          <VerdictBanner d={data} onOpen={open} />
          <AlertStrip d={data} onOpen={open} />
        </>
      ) : (
        <>
          <VerdictBanner d={data} onOpen={open} />
          <AlertStrip d={data} onOpen={open} />
          <MetricStrip d={data} onOpen={open} />
          {cycle && <CycleMap data={cycle} onOpen={open} onJump={jump} />}
          <EngineCards d={data} mode={mode} onOpen={open} onJump={jump} />
          {replayBar}
          {chartEl}
          <Performance mode={mode} onOpen={open} />
        </>
      )}

      <div className="footer">
        <span>恒星 · 研究 v1 · 快照 {data.snapshot_id.slice(-28)}</span>
        <button className="link" onClick={() => open('明细与事件', <div className="empty">使用上方各卡片与图表点击事件查看依据；全部内容重启后仍可查询。</div>)}>明细与事件</button>
        <button className="link" onClick={() => open('参数版本', <pre className="json">{JSON.stringify(data.config, null, 2)}</pre>)}>参数版本</button>
        <button className="link" onClick={() => open('数据健康', <div className="empty">见页面右上角运行状态。</div>)}>数据健康</button>
        <span className="grow" />
        <span>交易执行范围：模拟撮合 · 非投资建议</span>
      </div>

      <DetailDrawer state={drawer} onClose={() => setDrawer(null)} d={data} mode={mode} />
    </div>
  );
}
