import React, { useEffect, useState } from 'react';
import type { Dashboard, Mode } from '../types';
import { api } from '../api';
import { bj, num } from '../format';

export interface DrawerState { title: string; body: React.ReactNode }

export function DetailDrawer({ state, onClose, d, mode }: {
  state: DrawerState | null; onClose: () => void; d: Dashboard; mode: Mode;
}) {
  const [tab, setTab] = useState<'detail' | 'events' | 'trades' | 'config' | 'backtest'>('detail');
  const [events, setEvents] = useState<any[]>([]);
  const [trades, setTrades] = useState<any[]>([]);
  const [config, setConfig] = useState<any>(null);
  const [verify, setVerify] = useState<any>(null);
  useEffect(() => { if (state) setTab('detail'); }, [state]);
  useEffect(() => {
    if (!state) return;
    if (tab === 'events') api.events().then((r) => setEvents(r.events.slice(0, 80)));
    if (tab === 'trades') api.trades(mode).then((r) => setTrades(r.trades.slice(0, 80)));
    if (tab === 'config') api.config().then(setConfig);
    if (tab === 'backtest') fetch('/api/replay/verify').then((r) => r.json()).then(setVerify);
  }, [tab, state, mode]);
  if (!state) return null;
  return (
    <div className="overlay" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="drawer">
        <button className="close" onClick={onClose}>关闭 ✕</button>
        <h2>{state.title}</h2>
        <div className="tabs">
          {([['detail', '当前依据'], ['events', '事件记录'], ['trades', '逐笔账本'], ['config', '参数版本'], ['backtest', '回测 / 一致性']] as const).map(([k, label]) => (
            <button key={k} className={tab === k ? 'active' : ''} onClick={() => setTab(k)}>{label}</button>
          ))}
        </div>
        {tab === 'detail' && state.body}
        {tab === 'events' && <EventsTable events={events} />}
        {tab === 'trades' && <TradesTable trades={trades} />}
        {tab === 'config' && <pre className="json">{JSON.stringify(config ?? d.config, null, 2)}</pre>}
        {tab === 'backtest' && <BacktestBody verify={verify} d={d} />}
      </div>
    </div>
  );
}

function EventsTable({ events }: { events: any[] }) {
  return (
    <>
      <h3>站内事件记录</h3>
      <div className="small muted">渠道接受与设备送达分别记录；恢复后的旧消息带“历史补发”和原发生时刻。</div>
      <table className="data">
        <thead><tr><th>时间</th><th>引擎</th><th>类型</th><th>标题</th><th>级别</th></tr></thead>
        <tbody>{events.map((e) => <tr key={e.event_id}>
          <td className="mono">{bj(e.ts)}</td><td>{e.engine}</td><td className="mono">{e.kind}</td>
          <td>{e.title}</td><td className={e.severity === 'alert' ? 'red' : ''}>{e.severity}</td>
        </tr>)}</tbody>
      </table>
      {events.length === 0 && <div className="empty">暂无事件。首次信号、计数重置、失效、成交与保护位变动都会记录。</div>}
    </>
  );
}

function TradesTable({ trades }: { trades: any[] }) {
  return (
    <>
      <h3>模拟成交（本模式）</h3>
      <table className="data">
        <thead><tr><th>订单</th><th>开仓</th><th>方向</th><th>入场</th><th>止损</th><th>退出</th><th>费用</th><th>资金费</th><th>净 R</th></tr></thead>
        <tbody>{trades.map((t) => <tr key={t.order_id}>
          <td className="mono tiny">{t.order_id.slice(-14)}</td>
          <td className="mono">{bj(t.entry_ts)}</td><td>{t.side === 'short' ? '空' : '多'}</td>
          <td className="mono">{num(t.entry)}</td><td className="mono">{num(t.initial_stop)}</td>
          <td>{t.close_reason ?? '持仓中'}</td><td className="mono">{num(t.fee)}</td>
          <td className="mono">{num(t.funding, 4)}</td>
          <td className={t.net_r > 0 ? 'red' : 'green'}>{num(t.net_r, 2)}</td>
        </tr>)}</tbody>
      </table>
      {trades.length === 0 && <div className="empty">尚无已平仓交易。保护位与 R 显示“—”。</div>}
    </>
  );
}

function BacktestBody({ verify, d }: { verify: any; d: Dashboard }) {
  const src = d.health.rebuilds[d.mode === 'demo' ? 'demo' : 'paper'];
  return (
    <>
      <h3>确定性校验</h3>
      <p className="muted">相同输入与版本重建两次，比对末快照、成交与保护位规范哈希。</p>
      <pre className="json">{JSON.stringify(verify ?? { status: '加载中…' }, null, 2)}</pre>
      <h3>本次运行的样本区间</h3>
      <table className="data"><tbody>
        <tr><th>版本</th><td className="mono">{d.version}</td></tr>
        <tr><th>配置哈希</th><td className="mono">{d.config_hash}</td></tr>
        <tr><th>快照运行</th><td className="mono">{src ? `${src.bars} 根 / ${src.snapshots} 快照 / ${src.trades} 笔已平 / ${src.elapsed_s}s` : '—'}</td></tr>
        <tr><th>样本区间</th><td className="mono">实际数据起止由 candles 表决定，未凑满七年时以实际日期为准</td></tr>
      </tbody></table>
      <p className="small muted">胜率、净 R、PF 与回撤均从指定版本的逐笔成交与费用重算；不照抄参考图收益。</p>
    </>
  );
}
