import type { Dashboard, PositionState, TacticalData } from '../types';
import { num } from '../format';

type Go = (id: string) => void;

/** 到某价位的 ATR 倍数；缺值返回 null（宁可空着，也不编一个数出来） */
function atrMult(price?: number | null, level?: number | null, atr?: number | null) {
  if (price == null || level == null || !atr) return null;
  return Math.abs(level - price) / atr;
}

function Side({ engine, p }: { engine: string; p: PositionState }) {
  const r = p.reverse_gap_r;
  return (
    <div className="today-row">
      <span className="mono b">{engine}</span>
      <span className={p.side === 'short' ? 'green' : 'red'}>
        {p.side === 'short' ? '空' : '多'} {num(p.qty, 3)} BTC
      </span>
      <span className="mono">1R {num(p.r_unit_usd, 0)} USD</span>
      <span className="muted">{p.stage_name ?? '初始止损'}</span>
      {r != null && (
        <span className={r <= 1 ? 'gold' : 'muted'}>反向余量 {num(r, 2)}R</span>
      )}
    </div>
  );
}

export function TodayBar({ d, tactical, focus, onToggle, onGo }: {
  d: Dashboard; tactical: TacticalData | null; focus: boolean; onToggle: () => void; onGo: Go;
}) {
  const q = d.header.quote;
  const price = tactical?.current?.price ?? q.value;
  const atr = tactical?.stats?.atr14 ?? null;
  const emaNow = tactical?.ema20?.length ? tactical.ema20[tactical.ema20.length - 1][1] : null;
  const m4 = atrMult(price, tactical?.protection_4h, atr);
  const m1 = atrMult(price, tactical?.protection_1d, atr);
  const dev = emaNow && price ? ((price - emaNow) / emaNow) * 100 : null;
  const paused = !!d.header.market?.paused;

  const held: [string, PositionState][] = ([['T2', d.t2], ['T1', d.t1]] as [string, any][])
    .filter(([, p]) => p?.has_position);
  const le = d.verdict.loss_estimate;

  return (
    <section className={focus ? 'panel today focus' : 'panel today'}>
      <div className="today-head">
        <h2><span className="idx gold">今天</span>只看三件事</h2>
        <span className="tiny muted">
          其余区块是审计与复盘用，日常不用看
        </span>
        <span className="grow" />
        <button className="status-btn" onClick={onToggle}>
          {focus ? '展开全部区块' : '收起，只看三件事'}
        </button>
      </div>

      <div className="today-grid">
        <button className="today-step" onClick={() => onGo('sec-i')}>
          <div className="step-no">①</div>
          <div className="step-t">风险刻度 <span className="tiny muted">I · 4H 战术图</span></div>
          <div className="step-v mono">
            {m4 == null ? '保护线缺值' : `距 4H 保护 ${num(m4, 1)} ATR`}
            {m1 != null && <span className="tiny muted"> · 日线保护 {num(m1, 1)} ATR</span>}
          </div>
          <div className="step-s">
            {dev == null ? 'EMA20 未就绪'
              : `价格在 EMA20 ${dev >= 0 ? '上方' : '下方'} ${num(Math.abs(dev), 1)}%`}
            {atr != null && ` · ATR14 ${num(atr, 0)}`}
          </div>
          <div className="step-go">决定止损距离与仓位 →</div>
        </button>

        <button className="today-step" onClick={() => onGo('sec-fgh')}>
          <div className="step-no">②</div>
          <div className="step-t">仓位纪律 <span className="tiny muted">G/H · 波段卡</span></div>
          {paused && <div className="tiny gold">账本停摆 · 下面是停摆前快照</div>}
          {held.length === 0
            ? <div className="step-v">无持仓 <span className="tiny muted">T2 / T1 均空仓，本轮无动作</span></div>
            : held.map(([k, p]) => <Side key={k} engine={k} p={p} />)}
          <div className="step-go">决定这笔单子该不该动 →</div>
        </button>

        <button className="today-step" onClick={() => onGo('sec-b')}>
          <div className="step-no">③</div>
          <div className="step-t">风险预算 <span className="tiny muted">B · 判词</span></div>
          <div className="step-v mono">
            {le?.usd != null
              ? `预估单笔损失 ${num(le.usd, 0)} USD`
              : '无在途单 · 按当前价反推'}
            {le?.ratio_r_budget != null && (
              <span className={le.ratio_r_budget > 1 ? 'gold' : 'tiny muted'}>
                {' '}· {num(le.ratio_r_budget, 2)} R_budget
              </span>
            )}
          </div>
          <div className="step-s">
            {le?.basis ?? `预算上限 ${num(d.verdict.risk_cap, 0)} USD`}
          </div>
          <div className="step-go">超预算就减手数，不是调止损 →</div>
        </button>
      </div>

      {focus && (
        <div className="tiny muted" style={{ marginTop: 6 }}>
          D 指标 · E 周期图 · J 绩效 已折叠：它们是「周/月」才看的内容，点右上角「展开全部区块」再看。
        </div>
      )}
    </section>
  );
}
