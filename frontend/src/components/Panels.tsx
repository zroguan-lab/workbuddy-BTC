import React from 'react';
import type { Alert, Dashboard, Metric, Mode, PositionState } from '../types';
import { ago, bj, num, pct, utc } from '../format';

type Open = (title: string, body: React.ReactNode) => void;

export function MarketHeader({ d, mode, onMode, onOpen }: {
  d: Dashboard; mode: Mode; onMode: (m: Mode) => void; onOpen: Open;
}) {
  const h = d.header;
  const q = h.quote;
  const st = h.status;
  return (
    <section className="header">
      <div className="header-main panel pad">
        <h1><span className="dot">恒星 </span>BTC 日线 + 4H 顶底与波段裁决台</h1>
        <div className="row wrap" style={{ gap: 6 }}>
          <span className="tag gold-tag">v1.2 · 顶底信号 · 三引擎研究版本</span>
          <span className="tag blue-tag">{h.venue}</span>
          {mode === 'demo' && <span className="tag red-tag">合成数据 · 与真实行情无关</span>}
          {mode === 'replay' && <span className="tag red-tag">回放锁定 · {d.as_of_text}</span>}
          <div className="mode-switch">
            {(['demo', 'paper', 'replay'] as Mode[]).map((m) => (
              <button key={m} className={mode === m ? 'active' : ''} onClick={() => onMode(m)}>
                {m === 'demo' ? '离线演示' : m === 'paper' ? '在线研究' : '历史回放'}
              </button>
            ))}
          </div>
        </div>
        <div className="header-sub">
          当前报价 <b className="mono gold">{num(q.live ?? q.value)}</b>{' '}
          <span className={Number(q.change_pct) >= 0 ? 'red' : 'green'}>{pct(q.change_pct)}</span>{' '}
          <span className="muted">· 报价到达 {ago(q.arrival_ts)} · 决策对应收盘 {utc(h.decision_time)} · 日频 MVRV 观测 {utc(h.mvrv.observed_at)} ({num(h.mvrv.value, 3)})</span>
        </div>
        <div className="header-sub">
          美元现货溢价 <span className="mono muted">缺测 · 需同步 BTC-USD / BTC-USDT 与汇率</span>
          {' · 资金费率 '}<span className="mono">{h.funding.bn.source === 'GATEIO' ? 'GATE' : 'BN'} {h.funding.bn.value === null || h.funding.bn.value === undefined ? '缺测' : `${(h.funding.bn.value * 100).toFixed(4)}%`}</span>
          {' · OI '}<span className="mono">{d.oi?.value === null || d.oi?.value === undefined ? '缺测' : `${num(d.oi.value, 0)} BTC${d.oi?.source === 'GATEIO' ? ' · GATE' : ''}${d.oi?.live ? ' · 实时' : ''}`}</span>
          {' / OKX '}<span className="mono muted">未接入</span>
          {' · '}<span className={h.data_source === 'DEMO' ? 'gold' : 'green'}>{h.source_hint}</span>
        </div>
        {h.market && (
          <div className={`market-note ${h.market.paused ? 'bad' : h.market.stale ? 'warn' : 'ok'}`}>
            <b>{h.market.paused ? '账本暂停' : h.market.stale ? '行情过期' : '行情正常'}</b>
            <span>{h.market.note}</span>
            {h.market.provenance?.length
              ? <span className="muted">成交来源：
                  {h.market.provenance.map((p) => `${p.label} ${p.count} 笔`).join(' · ')}</span>
              : null}
          </div>
        )}
      </div>
      <div className="status-box panel pad">
        <div className="spread">
          <strong className="small">运行状态</strong>
          <button className="status-btn" onClick={() => onOpen('数据健康详情', <HealthBody d={d} />)}>● 正常运行</button>
        </div>
        <div className="status-grid" style={{ marginTop: 6 }}>
          <div>最近接收 <span className="mono">{ago(st.last_receive_ts)}</span></div>
          <div>最近处理 <span className="mono">{ago(st.last_process_ts)}</span></div>
          <div>推送 <span className="mono">{ago(st.last_push_ts)}</span></div>
          <div>北京时间 <span className="mono">{h.beijing_time.slice(11)}</span></div>
          <div>模拟净值 <span className="mono gold">{num(st.equity)}</span></div>
          <div>持仓 <span className="mono">{st.positions}</span></div>
          <div>已平仓 <span className="mono">{st.closed_trades}</span></div>
          <div>参数 <span className="mono">{d.config_hash}</span></div>
        </div>
        <div className="status-line">{st.closed_text ?? '账本可追溯至逐笔模拟成交'} · {h.data_source} 数据源</div>
      </div>
    </section>
  );
}

function HealthBody({ d }: { d: Dashboard }) {
  return (
    <>
      <h3>来源健康</h3>
      <table className="data">
        <thead><tr><th>来源</th><th>类型</th><th>最后成功</th><th>连续失败</th><th>延迟</th><th>备注</th><th>状态</th></tr></thead>
        <tbody>
          {d.health.sources.length === 0 && <tr><td colSpan={7} className="empty">暂无采集记录（离线演示模式）</td></tr>}
          {d.health.sources.map((s) => (
            <tr key={s.source}>
              <td className="mono">{s.source}</td><td>{s.kind}</td>
              <td className="mono">{s.last_success ? bj(s.last_success) : '—'}</td>
              <td className="mono">{s.consecutive_failures}</td>
              <td className="mono">{s.latency_ms ?? '—'}</td>
              <td className="small muted" title={s.note}>{s.note ?? '—'}</td>
              <td className={s.status === 'ok' ? 'green' : 'red'}>{s.status}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <h3>行情与账本隔离</h3>
      {d.header.market ? (
        <table className="data"><tbody>
          <tr><th>4H 市场类型</th><td>{d.header.market.bar_market ?? '无（永续不可用）'}</td></tr>
          <tr><th>日线市场类型</th><td>{d.header.market.daily_market ?? '无'}</td></tr>
          <tr><th>永续最后收盘</th><td className="mono">{d.header.market.last_close_text ?? '—'}</td></tr>
          <tr><th>是否过期</th><td className={d.header.market.stale ? 'red' : 'green'}>
            {d.header.market.stale ? '已过期' : '正常'}</td></tr>
          <tr><th>新信号</th><td className={d.header.market.paused ? 'red' : 'green'}>
            {d.header.market.paused ? '已暂停（不使用现货镜像顶替）' : '正常产生'}</td></tr>
          <tr><th>成交来源</th><td>{d.header.market.provenance.length
            ? d.header.market.provenance.map((p) => `${p.label} ${p.count} 笔`).join(' · ')
            : '—'}</td></tr>
        </tbody></table>
      ) : <p className="muted">本次启动尚未重建该模式账本，无隔离信息。</p>}
      {d.header.diagnostics?.migration && Object.keys(d.header.diagnostics.migration).length > 0 && (
        <>
          <h3>库结构迁移</h3>
          <table className="data"><tbody>
            <tr><th>版本</th><td className="mono">{d.header.diagnostics.migration.from} → {d.header.diagnostics.migration.to}</td></tr>
            <tr><th>迁移前备份</th><td className="mono">{d.header.diagnostics.migration.backup ?? '无需备份（新库）'}</td></tr>
            <tr><th>标记为来源不可考</th><td className="mono">{d.header.diagnostics.migration.unknown_marked} 笔</td></tr>
            <tr><th>时间</th><td className="mono">{d.header.diagnostics.migration.at}</td></tr>
          </tbody></table>
          <p className="small muted">旧记录保留在库中并标为「来源不可考」，重建后会被带明确来源的新账本替换。</p>
        </>
      )}
      <h3>降级说明</h3>
      <p className="muted">
        行情时钟与链上日频分别判定。当前 MVRV 新鲜度 {d.header.mvrv.age_hours ?? '—'} 小时；
        GEX 未接入期权接口，可用 CSV 导入通道（DVOL / GEX / PUT_OI_WALL）补位；OKX 对照与 BTC-USD 溢价缺测。
        价格显示最后到达时间，交易所时钟未更新不影响计算。
      </p>
      <pre className="json">{JSON.stringify(d.health.rebuilds, null, 2)}</pre>
    </>
  );
}

export function VerdictBanner({ d, onOpen }: { d: Dashboard; onOpen: Open }) {
  const v = d.verdict;
  return (
    <section className="panel verdict pad" id="sec-b">
      <div className="verdict-top">
        <div>
          <div className="verdict-title">{v.title}</div>
          <div className="verdict-evidence">触发证据：{v.evidence}</div>
          <div className="verdict-meta">待满足：{v.waiting} ｜ 在途单：{v.existing}</div>
        </div>
        <div className="right nowrap">
          <div className="small muted">单笔风险上限 <b className="gold mono">{num(v.risk_cap, 0)}</b> USD</div>
          <div className="small muted">DVOL <b className="mono">{num(v.dvol)}</b> %</div>
          <button className="link" onClick={() => onOpen('冻结参数与风控细则', <VerdictDetail d={d} />)}>展开参数与预估损失 ▾</button>
        </div>
      </div>
      <div className="risk-bars">
        {v.risk_bars.map((b) => (
          <div key={b.label} className={`risk-bar ${b.tone}-top`}>{b.label}<b>{b.value}</b></div>
        ))}
      </div>
    </section>
  );
}

function VerdictDetail({ d }: { d: Dashboard }) {
  const v = d.verdict;
  return (
    <>
      <h3>冻结参数 · {d.version}</h3>
      <pre className="json">{JSON.stringify({ ...d.verdict.frozen_params, config_hash: d.config_hash }, null, 2)}</pre>
      <h3>预估单笔损失</h3>
      <table className="data">
        <tbody>
          <tr><th>预估损失</th><td className="mono">{v.loss_estimate?.usd != null ? `${num(v.loss_estimate.usd, 0)} USD` : '—'}</td></tr>
          <tr><th>占风险预算</th><td className="mono">{v.loss_estimate?.ratio_r_budget != null ? `${num(v.loss_estimate.ratio_r_budget, 2)} R_budget` : '—'}</td></tr>
          <tr><th>推算仓位</th><td className="mono">{v.loss_estimate?.qty != null ? `${num(v.loss_estimate.qty, 4)} BTC` : '—'}</td></tr>
          <tr><th>入场 / 止损</th><td className="mono">{num(v.loss_estimate?.entry)} / {num(v.loss_estimate?.stop)}</td></tr>
          <tr><th>口径</th><td>{v.loss_estimate?.basis ?? '—'}</td></tr>
        </tbody>
      </table>
      <h3>止损与预算口径</h3>
      <p className="muted">
        1R_trade 为入场至初始止损的每单位价格风险；账户预算 R_budget 单列为 {num(v.risk_cap, 0)} USD。
        仓位数量 = 单笔可亏金额 /（每 BTC 止损距离 + 预计成本），再应用最小数量、合约单位与组合上限。
        跳空越过止损使用首个可成交价格；同根触发顺序不明时按不利顺序记录。
      </p>
      <h3>判词与策略卡 decision_id</h3>
      <p className="small muted">{v.decision_scope ?? '标题对应 DB 周期环境；4H 动作由 T2/T1 卡各自 decision_id 给出'}</p>
      <table className="data">
        <tbody>
          <tr><th>DB · 判词</th><td className="mono">{v.decision_id ?? '—'}</td></tr>
          <tr><th>T2 · 4H 卡</th><td className="mono">{v.decision_ids?.T2 ?? '—'}</td></tr>
          <tr><th>T1 · 日线卡</th><td className="mono">{v.decision_ids?.T1 ?? '—'}</td></tr>
        </tbody>
      </table>
      <h3>当前在途单</h3>
      <pre className="json">{JSON.stringify({ t2: d.t2, t1: d.t1 }, null, 2)}</pre>
    </>
  );
}

function stateClass(s: string): string {
  if (s === '已触发') return 'state warn';
  if (s === '缺测') return 'state bad';
  if (s === '已解除') return 'state';
  return 'state on';
}

export function AlertStrip({ d, onOpen }: { d: Dashboard; onOpen: Open }) {
  return (
    <section className="strip alerts">
      {d.alerts.map((a: Alert) => (
        <button className="card" key={a.id} onClick={() => onOpen(a.title + ' · 触发依据', <AlertDetail a={a} d={d} />)}>
          <h3>{a.title}<span className={stateClass(a.state)}>{a.state}</span></h3>
          <div className="value">{num(a.value)}{a.unit === 'R' ? ' R' : a.unit === 'USDT' ? ' USDT' : ''}</div>
          <div className="sub">
            {a.id === 'defense' ? '横盘 24/48/72h 估值' : a.id === 'lowbreak' ? '冻结前低 · 触发口径 · 窗口状态' : '策略 · 保护位 · 理论 R'}
          </div>
          {a.values && <div className="pills">{a.values.map((p) => <span className="pill" key={p.hours}>{p.hours}h {num(p.value)}</span>)}</div>}
        </button>
      ))}
    </section>
  );
}

function AlertDetail({ a, d }: { a: Alert; d: Dashboard }) {
  const sendText: Record<string, string> = {
    accepted: '渠道已接受', not_queued: '无外发记录', queued: '已排队', failed: '发送失败',
  };
  return (
    <>
      <h3>当前证据 · 触发时间 {utc(a.trigger_ts ?? d.as_of)}</h3>
      <pre className="json">{JSON.stringify(a.detail, null, 2)}</pre>
      <h3>最近同类事件</h3>
      {a.recent_events && a.recent_events.length > 0 ? (
        <table className="data">
          <thead><tr><th>时间(UTC)</th><th>类型</th><th>标题</th><th>决策ID</th></tr></thead>
          <tbody>
            {a.recent_events.map((e) => (
              <tr key={e.event_id}>
                <td className="mono">{utc(e.ts)}</td>
                <td className="mono">{e.kind}</td>
                <td>{e.title}</td>
                <td className="mono muted">{e.decision_id ?? '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : <p className="small muted">该类型尚无历史事件记录（含本快照之前）。</p>}
      <h3>发送状态</h3>
      <p className="small muted">「渠道已接受」表示内部通知通道受理；「设备送达」表示用户设备实际可见。两者分别记录，历史补发保留原发生时刻。</p>
      <table className="data">
        <thead><tr><th>状态</th><th>渠道</th><th>重试</th><th>排队</th><th>渠道接受</th><th>设备送达</th></tr></thead>
        <tbody>
          {(a.delivery ?? []).map((v, i) => (
            <tr key={i}>
              <td>{sendText[v.send_status] ?? v.send_status}</td>
              <td className="mono">{v.channel}</td>
              <td className="mono">{v.attempts}</td>
              <td className="mono">{v.queued_at ?? '—'}</td>
              <td className="mono">{v.accepted_at ?? '—'}</td>
              <td className="mono">{v.device_status ?? '—'}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="small muted">判词：{d.verdict.title} ｜ 快照时间 {utc(d.as_of)}</p>
    </>
  );
}

export function MetricStrip({ d, onOpen }: { d: Dashboard; onOpen: Open }) {
  return (
    <section className="strip metrics">
      {d.metrics.map((m: Metric) => (
        <button className="card" key={m.id} onClick={() => onOpen(m.title + ' · 字段说明', <MetricDetail m={m} />)}>
          <h3>{m.title}<span className={stateClass(m.quality === 'ok' ? '监视中' : '缺测')}>{m.quality === 'ok' ? 'OK' : '缺测'}</span></h3>
          <div className="value sm">{num(m.value)} <span className="tiny muted">{m.unit}</span></div>
          <div className="sub">{m.quality !== 'ok'
            ? `缺测 · ${m.detail?.reason_short ?? (m.id === 'gex' ? 'GEX 模型未配置' : '原因见详情')}`
            : m.id === 'gex'
              ? gexSub(m)
              : m.id === 'oi_ratio'
                ? `${m.detail?.raw?.scope ?? '换算为 BTC'}${m.detail?.live ? ' · 实时' : ''} · 换算为 BTC`
                : '点击查看定义与原始值'}</div>
        </button>
      ))}
    </section>
  );
}

function gexSub(m: Metric) {
  const raw = m.detail?.raw ?? {};
  const walls = (raw.put_walls ?? []) as any[];
  const gexTxt = raw.gex == null ? 'GEX 未导入' : 'GEX 已接入';
  return `DVOL · ${gexTxt} · Put 集中位 ${walls.length ? `${walls.length} 档` : '缺测'}`;
}


function GexDetail({ m }: { m: Metric }) {
  const raw = m.detail?.raw ?? {};
  const imp = m.detail?.import;
  const walls = (raw.put_walls ?? []) as any[];
  return (
    <>
      <h3>GEX 与 Put 集中位</h3>
      <table className="data"><tbody>
        <tr><th>DVOL</th><td className="mono">{raw.dvol == null ? '缺测' : `${num(raw.dvol, 3)} %`}</td></tr>
        <tr><th>GEX</th><td className="mono">{raw.gex == null ? '缺测' : `${num(raw.gex, 0)} USD gamma 敞口`}</td></tr>
        <tr><th>GEX 说明</th><td>{raw.gex_reason ?? '已接入，按行权价汇总'}</td></tr>
      </tbody></table>
      <h3>Put 集中位（前 3 档）</h3>
      {walls.length ? (
        <table className="data">
          <thead><tr><th>行权价</th><th>Put OI（BTC）</th><th>来源</th><th>观测时间</th></tr></thead>
          <tbody>
            {walls.map((w: any, k: number) => (
              <tr key={k}>
                <td className="mono">{num(w.strike)}</td>
                <td className="mono">{num(w.oi_btc, 4)}</td>
                <td>{w.source ?? '—'}</td>
                <td className="mono">{w.observed_at ? bj(w.observed_at) : '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : <p className="small muted">无可见 Put OI 观测：Deribit 期权接口需授权，或按下方模板导入。</p>}
      {imp ? <>
        <h3>导入通道与口径</h3>
        <table className="data"><tbody>
          <tr><th>接口</th><td className="mono">{imp.endpoint}</td></tr>
          <tr><th>模板</th><td className="mono">{imp.template}</td></tr>
          <tr><th>可用指标</th><td className="mono">{(imp.metrics ?? []).join(' / ')}</td></tr>
          <tr><th>行权价写法</th><td>{imp.note}</td></tr>
          <tr><th>防未来函数</th><td>{imp.gating}</td></tr>
          <tr><th>作用范围</th><td>{imp.mode}（导入不覆盖实时源，仅补缺测列）</td></tr>
        </tbody></table>
        <p className="small muted">导入值一律标注来源与观测时间；GEX 为负表示 dealer 净空 gamma，正值净多 gamma。缺测时该列不参与决策。</p>
      </> : null}
    </>
  );
}

function MetricDetail({ m }: { m: Metric }) {
  const ratio = m.detail?.long_short_ratio;
  return (
    <>
      <h3>定义与口径</h3>
      <p>{m.detail.definition}</p>
      <h3>原始数据</h3>
      <pre className="json">{JSON.stringify(m.detail.raw, null, 2)}</pre>
      <h3>来源与时效</h3>
      <table className="data"><tbody>
        <tr><th>来源</th><td>{m.detail.source ?? '缺测'}</td></tr>
        <tr><th>单位</th><td>{m.unit}</td></tr>
        <tr><th>时效</th><td className="mono">{m.detail.freshness ?? '—'}</td></tr>
        <tr><th>质量</th><td>{m.quality}{m.detail?.live ? ' · 实时补位（晚于决策快照）' : ''}</td></tr>
        <tr><th>缺测原因</th><td>{m.detail?.reason ?? '—'}</td></tr>
      </tbody></table>
      {ratio && <>
        <h3>多空比</h3>
        <table className="data"><tbody>
          <tr><th>数值</th><td className="mono">{ratio.value ?? '—'}</td></tr>
          <tr><th>质量</th><td>{ratio.quality}</td></tr>
          <tr><th>原因</th><td>{ratio.reason ?? '—'}</td></tr>
        </tbody></table>
        <p className="small muted">OI 与账户多空比各有时间戳，不合并成一个数；跨所 OI 先按合约元数据换算为 BTC 再合计。</p>
      </>}
      {m.id === 'gex' && <GexDetail m={m} />}
      {m.detail.manual && m.detail.manual.length > 0 && <>
        <h3>人工观察位</h3>
        <table className="data">
          <thead><tr><th>标签</th><th>价位</th><th>作者</th><th>生效时间</th><th>原因</th></tr></thead>
          <tbody>
            {m.detail.manual.map((lv: any, k: number) => (
              <tr key={k}>
                <td>{lv.label}</td>
                <td className="mono">{num(lv.price)}</td>
                <td>{lv.author ?? '—'}</td>
                <td className="mono">{lv.effective_from ? bj(lv.effective_from) : '—'}
                  {lv.effective_to ? ` → ${bj(lv.effective_to)}` : ''}</td>
                <td className="muted">{lv.reason ?? '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="small muted">人工位不入决策信号，仅作观察参考；同一标签、价位与生效起点只保留一条。</p>
      </>}
    </>
  );
}

export function EngineCards({ d, mode, onOpen, onJump }: {
  d: Dashboard; mode: Mode; onOpen: Open; onJump: (ts: number) => void;
}) {
  const db = d.db;
  const pt = db.post_trigger;
  return (
    <section className="engines" id="sec-fgh">
      <div className="panel engine">
        <h2><span><span className="idx gold">①</span>DB-PRO · 深底反转确认</span><span className="badge">研究 v1 · 18 根窗</span></h2>
        <div className="kv">
          <div className="k">状态</div>
          <div className="v"><span className={db.state_label === '确认' ? 'green' : db.state_label === '失效' ? 'red' : 'gold'}>{db.state_label}</span>
            {' · '}计数 {db.count}/{db.required}</div>
          <div className="k">判定要点</div><div className="v muted small">{db.state_reason}</div>
          <div className="k">估值低位 MVRV</div><div className="v">{num(d.header.mvrv.value, 3)}</div>
          <div className="k">冻结失效位 L</div><div className="v">{num(db.freeze_l)}</div>
          <div className="k">确认后保护</div>
          <div className="v">{pt.stop ? `${num(pt.stop)} · L − 1×ATR(${num(pt.atr14)})` : '待确认'}</div>
        </div>
        <div className="rows4">
          {db.rows.map((r) => <div className="row4" key={r.label}>
            <span className="muted">{r.label}</span>
            <span className="bar"><i style={{ width: r.status === 'pass' ? '100%' : r.status === '缺测' ? '10%' : '38%' }} /></span>
            <span className={r.status === 'pass' ? 'green' : r.status === '缺测' ? 'muted' : 'gold'}>
              {r.status === 'pass' ? '成功' : r.status}
            </span>
          </div>)}
        </div>
        <div className="small muted" style={{ marginTop: 8 }}>
          触发后保护：初始止损 {pt.stop_formula}；风险预算 {num(d.verdict.risk_cap, 0)} USD；
          失效条件：{pt.invalidation}
        </div>
        <div className="row wrap" style={{ marginTop: 6 }}>
          <button className="link" onClick={() => onOpen('DB 逐行依据', <DbDetail d={d} />)}>展开四行原始值 ▾</button>
          {db.trigger?.has_snapshot && db.trigger.snapshot_ts &&
            <button className="link" onClick={() => onJump(db.trigger!.snapshot_ts!)}>
              复现首次触发（{bj(db.trigger.ts)}）
            </button>}
        </div>
      </div>

      <EnginePosition title="T2 · 4H 空单波段" badge="独立 4H 收盘" p={d.t2} mode={mode} onOpen={onOpen} onJump={onJump} />
      <EnginePosition title="T1 · 日线波段与周期逃顶" badge="UTC 日线收盘" p={d.t1} mode={mode} onOpen={onOpen} onJump={onJump} />
    </section>
  );
}

function DbDetail({ d }: { d: Dashboard }) {
  const b = d.db;
  const t = b.trigger;
  return (
    <>
      <h3>状态判定</h3>
      <table className="data"><tbody>
        <tr><th>状态</th><td>{b.state_label}（{b.state}）</td></tr>
        <tr><th>说明</th><td className="small">{b.state_reason}</td></tr>
        <tr><th>观察窗</th><td>{b.window.open ? `开启中，计数 ${b.window.count}/${b.window.required}` : '未开启'}</td></tr>
        <tr><th>冻结 L</th><td className="mono">{num(b.freeze_l)}</td></tr>
        <tr><th>窗口结束</th><td className="mono">{b.window.window_end ? bj(b.window.window_end) : '—'}</td></tr>
        <tr><th>确认后保护</th><td>{b.post_trigger.stop ? `${num(b.post_trigger.stop)}（${b.post_trigger.stop_formula}）` : '待确认后才给'}</td></tr>
      </tbody></table>

      <h3>四行放行检查</h3>
      <table className="data">
        <thead><tr><th>项目</th><th>当前值</th><th>阈值</th><th>状态</th><th>参与放行</th></tr></thead>
        <tbody>{b.rows.map((r) => <tr key={r.label}>
          <td>{r.label}</td><td className="mono">{num(r.value)}</td><td className="mono">{num(r.threshold)}</td>
          <td className={r.status === 'pass' ? 'green' : r.status === '缺测' ? 'muted' : 'gold'}>
            {r.status === 'pass' ? '成功' : r.status}</td>
          <td>{r.participates ? '是' : '否（辅助项）'}</td>
        </tr>)}</tbody>
      </table>
      <p className="small muted">成功＝满足阈值；观察＝条件未成立；缺测＝该输入无可用观测，不参与放行也不冒充失败。</p>

      <h3>首次触发留档</h3>
      {t ? <>
        <table className="data"><tbody>
          <tr><th>开窗时间</th><td className="mono">{bj(t.ts)}</td></tr>
          <tr><th>当时 MVRV</th><td className="mono">{num(t.mvrv, 4)}</td></tr>
          <tr><th>当时冻结 L</th><td className="mono">{num(t.freeze_l)}</td></tr>
          <tr><th>留档来源</th><td>{t.source}{t.is_current ? '（当前窗口）' : '（上次窗口，已结束）'}</td></tr>
          <tr><th>历史快照</th><td>{t.has_snapshot
            ? <span className="mono">{t.snapshot_id}</span>
            : <span className="muted">无封存快照，只能复述留档原值</span>}</td></tr>
        </tbody></table>
        {t.rows && <>
          <h3 style={{ marginTop: 10 }}>开窗当时的四行</h3>
          <table className="data">
            <thead><tr><th>项目</th><th>当时值</th><th>阈值</th><th>当时判定</th></tr></thead>
            <tbody>{t.rows.map((r) => <tr key={r.label}>
              <td>{r.label}</td><td className="mono">{num(r.value)}</td>
              <td className="mono">{num(r.threshold)}</td><td>{r.status === 'pass' ? '成功' : r.status}</td>
            </tr>)}</tbody>
          </table>
        </>}
        {t.inputs && <p className="small muted">
          开窗那根 4H：开 {num(t.inputs.open)} / 收 {num(t.inputs.close)} / EMA20 {num(t.inputs.ema20)}；
          冻结 L 取此前 {t.inputs.lookback_bars} 根已收 4H 最低价。
        </p>}
      </> : <div className="empty">{b.trigger_note}</div>}
      <pre className="json">{JSON.stringify({
        state: b.state, count: b.count, freeze_l: b.freeze_l, as_of: d.as_of,
        trigger_ts: t?.ts ?? null, trigger_mvrv: t?.mvrv ?? null,
      }, null, 2)}</pre>
    </>
  );
}

function EnginePosition({ title, badge, p, mode, onOpen, onJump }: {
  title: string; badge: string; p: PositionState; mode: Mode;
  onOpen: Open; onJump: (ts: number) => void;
}) {
  const isT2 = title.startsWith('T2');
  const ub = p.unreal_basis;
  const dirTxt = p.has_position
    ? <span className={p.side === 'short' ? 'red' : 'green'}>
        {p.side === 'short' ? '空单' : '多单'} · 持仓中{p.qty ? ` · ${p.qty} BTC` : ''}
      </span>
    : '空仓（无持仓）';
  const rows: [string, React.ReactNode][] = [
    ['方向', dirTxt],
    ['入场', p.has_position ? `${bj(p.entry_ts)} / ${num(p.entry)}` : '—'],
    ['1R 风险额', p.has_position && p.r_unit_usd ? `${num(p.r_unit_usd, 0)} USD` : '—'],
    ['初始止损', p.has_position ? num(p.initial_stop) : '—'],
    ['保护位', p.has_position ? `${num(p.protection)} · 理论 R ${num(p.protect_r, 2)}` : '—'],
    ['未实现毛 R', p.has_position
      ? <span className={(p.unreal_gross_r ?? 0) >= 0 ? 'red' : 'green'}>{num(p.unreal_gross_r, 2)}
          {p.unreal_pnl_usd != null ? ` · ${num(p.unreal_pnl_usd, 0)} USD` : ''}</span>
      : '—'],
    ['反向结构位', p.has_position
      ? `${num(p.reverse_level)}${p.reverse_gap_r != null ? ` · 余量 ${num(p.reverse_gap_r, 2)}R` : ''}`
      : '—'],
  ];
  if (isT2) {
    rows.push(['EMA20 / 50', `${num(p.ema20)} / ${num(p.ema50)}`]);
    rows.push(['风控阶段', p.has_position ? (p.stage_name ?? '—') : '—（空仓）']);
  } else {
    rows.unshift(['日线趋势', p.cycle_state ?? '—']);
    rows.push(['周期逃顶', p.top_risk ? '顶部风险确认' : p.high_observation ? '高估观察中' : (p.threshold ? `阈值 ${num(p.threshold, 3)}` : '预热不足')]);
    rows.push(['日线决策时间', p.daily_decision_ts ? `${bj(p.daily_decision_ts)} · 收 ${num(p.daily_close)}` : '—']);
    rows.push(['约束理由', '周期顶事件不隐式改写 T2 仓位']);
  }
  rows.push(['decision_id', p.decision_id ?? '—']);
  return (
    <div className="panel engine">
      <h2><span><span className="idx gold">{isT2 ? '②' : '③'}</span>{title}</span><span className="badge">{badge}</span></h2>
      <div className="kv">
        {rows.map(([k, v]) => <div key={k} style={{ display: 'contents' }}><div className="k">{k}</div><div className="v">{v}</div></div>)}
      </div>
      {p.has_position && <div className="small muted" style={{ marginTop: 6 }}>
        {ub ? <>浮盈基准 {num(ub.price)} @ {bj(ub.ts)} · {ub.source}
          {ub.age_s != null ? `（${ub.age_s}s 前）` : ''}；</> : null}
        {p.reverse_note ?? ''}毛 R 只用价格损益并随报价更新；净 R 扣双边手续费并加带符号资金费，见逐笔账本。
      </div>}
      {p.has_position && (p.protect_moves?.length ?? 0) > 0 && <div style={{ marginTop: 8 }}>
        <div className="small muted">保护位变动（点击定位到该根 K 线）</div>
        <div className="row wrap" style={{ marginTop: 4 }}>
          {p.protect_moves!.map((m) => <button key={m.ts + String(m.to)} className="link"
            onClick={() => onJump(m.ts)}>
            {bj(m.ts).slice(5, 16)} · {num(m.from)} → {num(m.to)}
          </button>)}
        </div>
      </div>}
      <div className="row wrap" style={{ marginTop: 9 }}>
        <button className="link" onClick={() => onOpen(title + ' · 逐笔账本', <LedgerDetail mode={mode} engine={isT2 ? 'T2' : 'T1'} />)}>逐笔账本 / 净 R / 费用</button>
        {p.entry_ts && <button className="link" onClick={() => onJump(p.entry_ts!)}>定位入场 K 线</button>}
      </div>
    </div>
  );
}

const PROV_LABEL: Record<string, string> = {
  LIVE: '实时观察',
  BACKFILL: '回补推演',
  DEMO: '演示合成',
  UNKNOWN: '来源不可考',
};

function LedgerDetail({ mode, engine }: { mode: Mode; engine: string }) {
  const [rows, setRows] = React.useState<any[]>([]);
  const [summary, setSummary] = React.useState<any>(null);
  const [cov, setCov] = React.useState<any>(null);
  React.useEffect(() => {
    import('../api').then(({ api }) => api.trades(mode).then((r) => {
      setRows(r.trades.filter((t: any) => t.engine === engine));
      setSummary(r.summary);
      setCov(r.funding_coverage);
    }));
  }, [mode, engine]);
  return (
    <>
      <h3>{engine} 模拟账本</h3>
      <div className="small muted">组合口径：共享资金、净敞口与仓位上限另算，不将三独立账户收益率直接相加。
        初始止损与保护位见卡片；表格可横向滚动。
        <br /><b className="gold">1R = 这笔单子入场价到初始止损的价差 × 手数</b>，即它愿意亏掉的美元数；净 R =（价格损益 − 手续费 + 资金费）÷ 1R。
        每笔按自己的 1R 归一，所以不同价位、不同手数的单子可以直接相加比较。</div>
      <p className="small">{summary
        ? `全库已平 ${summary.closed} 笔 · 毛 R ${num(summary.gross_r, 2)} · 净 R ${num(summary.net_r, 2)} · PF ${summary.profit_factor ?? `—（${summary.pf_reason ?? ''}）`} · 手续费 ${num(summary.fee_usd, 2)} USD · 资金费 ${num(summary.funding_usd, 2)} USD`
        : '加载中…'}</p>
      <div className="table-scroll">
      <table className="data">
        <thead><tr><th>开仓</th><th>来源</th><th>向</th><th>入场</th><th>止损</th><th>1R(USD)</th><th>退出</th><th>毛 R</th><th>手续费</th><th>资金费</th><th>净 R</th></tr></thead>
        <tbody>{rows.slice(0, 40).map((r) => <tr key={r.order_id}>
          <td className="mono">{bj(r.entry_ts)}</td>
          <td><span className={`prov-chip ${String(r.provenance || 'UNKNOWN').toLowerCase()}`}>
            {PROV_LABEL[r.provenance as string] ?? '来源不可考'}</span></td>
          <td>{r.side === 'short' ? '空' : '多'}</td>
          <td className="mono">{num(r.entry)}</td>
          <td className="mono muted">{num(r.initial_stop)}</td>
          <td className="mono muted">{num(r.initial_risk, 0)}</td>
          <td className="mono">{r.status === 'closed' ? num(r.exit_price) : '持仓中'}
            {r.close_reason ? <span className="muted"> · {r.close_reason}</span> : null}</td>
          <td className="mono">{num(r.gross_r, 2)}</td>
          <td className="mono">{num(r.fee, 2)}</td>
          <td className="mono">{num(r.funding, 2)}</td>
          <td className={(r.net_r ?? 0) > 0 ? 'red' : 'green'}>{num(r.net_r, 2)}</td>
        </tr>)}</tbody>
      </table>
      </div>
      {rows.length === 0 && <div className="empty">当前演示快照无该引擎成交记录。</div>}
      {cov && <>
        <h3 style={{ marginTop: 12 }}>资金费覆盖</h3>
        <table className="data"><tbody>
          <tr><th>账本</th><td>{cov.mode}</td></tr>
          <tr><th>结算点</th><td className="mono">{cov.points} 个{cov.from ? ` · ${cov.from} → ${cov.to}` : ''}</td></tr>
          <tr><th>成交区间</th><td className="mono">{cov.trade_span?.from ?? '—'} → {cov.trade_span?.to ?? '—'}</td></tr>
          <tr><th>是否完整</th><td className={cov.complete ? 'green' : 'gold'}>
            {cov.complete ? '覆盖全部成交区间' : '不完整 · 缺口区间资金费按 0 记（不代表真实成本）'}</td></tr>
        </tbody></table>
        {cov.notes?.map((n: string) => <p key={n} className="small muted">{n}</p>)}
      </>}
    </>
  );
}
