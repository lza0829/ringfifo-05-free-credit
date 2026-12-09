import { useCallback, useEffect, useMemo, useState } from 'react'

const tabs = ['队册廊', '水位牌', '入队席', '出队席', '波迹屏', '综合哨', '演阵表', '机况条']

async function api(path, opts) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...opts,
  })
  if (!res.ok) {
    const t = await res.text()
    throw new Error(t || res.statusText)
  }
  return res.json()
}

function Badge({ ok, text }) {
  return <span className={`badge ${ok ? 'ok' : 'bad'}`}>{text}</span>
}

function LevelGauge({ level, depth = 32, credit }) {
  const pct = Math.max(0, Math.min(100, ((Number(level) || 0) / depth) * 100))
  return (
    <div className="gauge-wrap">
      <div className="label">水位柱</div>
      <div className="gauge" aria-hidden="true">
        <div className="gauge-fill" style={{ height: `${pct}%` }} />
      </div>
      <div className="gauge-meta">{level ?? '-'} / {depth}</div>
      <div className="gauge-credit">信用 {credit ?? '-'}</div>
    </div>
  )
}

function TicketBar({ ticket }) {
  if (!ticket) return null
  const ok = !!ticket.通过
  return (
    <div className={`ticket ${ok ? 'ok' : 'bad'}`}>
      <span className="ticket-title">四屏同票 · 轮次 {ticket.轮次 ?? '-'}</span>
      <span>入队席信用 {ticket.入队席信用 ?? '-'}</span>
      <span>水位牌占用 {ticket.水位牌占用 ?? '-'}</span>
      <span>波迹满列 {ticket.波迹满列 ?? '-'}</span>
      <span>摘要信用 {ticket.摘要信用 ?? '-'}</span>
      <span className="ticket-time">{ticket.时间 ?? '-'}</span>
      <span className="ticket-mark">{ok ? '同票' : '反相/未过'}</span>
    </div>
  )
}

function CreditPanel({ credit, simPass }) {
  if (!credit) {
    return <p className="note">尚无信用对账；先跑仿真。</p>
  }
  const rows = [
    ['守恒', credit.信用守恒问题],
    ['满沿同拍', credit.满沿同拍问题],
    ['单步', credit.单步信用问题],
    ['满态快照', credit.满态快照问题],
    ['轮次', credit.轮次问题],
    ['切档', credit.切档问题],
  ]
  return (
    <>
      <div className="meter-row">
        {rows.map(([k, v]) => (
          <div className="meter" key={k}>
            <span className="k">{k}问题</span>
            <span className={`v ${v ? 'bad' : 'ok'}`}>{v ?? 0}</span>
          </div>
        ))}
      </div>
      {credit.问题?.length ? (
        <ul className="issue-list">
          {credit.问题.slice(0, 8).map((t, i) => (
            <li key={i}>{t}</li>
          ))}
        </ul>
      ) : (
        <p className="note">信用与水位、满空、满沿同拍一致；未满不为零，满时为零。</p>
      )}
    </>
  )
}

export default function App() {
  const [tab, setTab] = useState('队册廊')
  const [busy, setBusy] = useState(false)
  const [flash, setFlash] = useState('')
  const [status, setStatus] = useState(null)
  const [catalog, setCatalog] = useState(null)
  const [level, setLevel] = useState(null)
  const [wave, setWave] = useState(null)
  const [limits, setLimits] = useState(null)
  const [synth, setSynth] = useState(null)
  const [reconcile, setReconcile] = useState(null)
  const [drills, setDrills] = useState([])
  const [drillRows, setDrillRows] = useState([])
  const [exportText, setExportText] = useState('')
  const [evidence, setEvidence] = useState(null)

  const depthHint = useMemo(() => {
    if (level?.深度) return level.深度
    const last = (wave?.节拍 || []).slice(-1)[0]
    if (!last) return 32
    if (last.深度档 === 0) return 8
    if (last.深度档 === 1) return 16
    return 32
  }, [wave, level])

  const refreshStatus = useCallback(async () => {
    setStatus(await api('/api/status'))
  }, [])

  const loadTab = useCallback(
    async (name) => {
      setBusy(true)
      setFlash('')
      try {
        if (name === '机况条' || name === '队册廊') await refreshStatus()
        if (name === '队册廊') setCatalog(await api('/api/catalog'))
        if (name === '水位牌' || name === '入队席' || name === '出队席') {
          const [l, w, rc] = await Promise.all([
            api('/api/level'),
            api('/api/wave'),
            api('/api/reconcile'),
          ])
          setLevel(l)
          setWave(w)
          setReconcile(rc)
        }
        if (name === '波迹屏') {
          setWave(await api('/api/wave'))
          setReconcile(await api('/api/reconcile'))
        }
        if (name === '综合哨') {
          const [r, rc] = await Promise.all([api('/api/limits'), api('/api/reconcile')])
          setLimits(r.门槛)
          setReconcile(rc)
        }
        if (name === '演阵表') {
          const d = await api('/api/drills')
          setDrills(d.演阵 || [])
        }
      } catch (e) {
        setFlash(String(e.message || e))
      } finally {
        setBusy(false)
      }
    },
    [refreshStatus],
  )

  useEffect(() => {
    loadTab(tab)
  }, [tab, loadTab])

  useEffect(() => {
    refreshStatus().catch(() => {})
  }, [refreshStatus])

  function applySim(r) {
    const four = r.仿真?.四屏同票 || {}
    setLevel({
      水位: r.仿真?.末态水位,
      占用: `${four.水位牌占用 ?? '-'} / ${four.深度 ?? '-'}`,
      满: r.仿真?.末态满,
      空: r.仿真?.末态空,
      信用: r.仿真?.末态信用,
      深度: r.仿真?.末态深度,
      深度档: r.仿真?.末态深度档,
      轮次: r.仿真?.轮次,
      仿真通过: r.仿真?.通过,
      信用来源: r.仿真?.信用来源,
      说明: r.仿真?.日志摘要,
    })
    setWave({
      节拍: r.仿真?.节拍 || [],
      满态快照: r.仿真?.满态快照 || [],
      摘要: r.仿真?.日志摘要,
      通过: r.仿真?.通过,
      轮次: r.仿真?.轮次,
    })
    setReconcile({
      通过: four.通过,
      入队席信用: four.入队席信用,
      水位牌占用: four.水位牌占用,
      波迹满列: four.波迹满列,
      摘要信用: four.摘要信用,
      轮次: four.轮次,
      时间: four.时间,
      信用来源: r.仿真?.信用来源,
      信用对账: r.仿真?.信用对账,
      满态快照: r.仿真?.满态快照,
    })
    setLimits(r.门槛)
  }

  async function runSim() {
    setBusy(true)
    setFlash('')
    try {
      const r = await api('/api/sim/run', { method: 'POST' })
      applySim(r)
      setFlash(r.仿真?.通过 ? `仿真通过 · ${r.仿真?.耗时毫秒} ms · 轮次 ${r.仿真?.轮次}` : `仿真未过 · ${r.仿真?.日志摘要}`)
      await refreshStatus()
    } catch (e) {
      setFlash(String(e.message || e))
    } finally {
      setBusy(false)
    }
  }

  async function runSynth() {
    setBusy(true)
    setFlash('')
    try {
      const r = await api('/api/synth/run', { method: 'POST' })
      setSynth(r.综合)
      setLimits(r.门槛)
      setFlash(r.综合?.通过 ? `综合通过 · 锁存告警 ${r.综合?.锁存告警}` : r.综合?.说明)
      await refreshStatus()
    } catch (e) {
      setFlash(String(e.message || e))
    } finally {
      setBusy(false)
    }
  }

  async function runDrill(code) {
    setBusy(true)
    setFlash('')
    try {
      const r = await api('/api/drill/run', {
        method: 'POST',
        body: JSON.stringify({ 编号: code }),
      })
      setDrillRows((prev) => [r.结果, ...prev].slice(0, 20))
      setLimits(r.门槛)
      setFlash(`${r.结果.标题} · ${r.结果.核对通过 ? '核对通过' : '未过'}`)
      await refreshStatus()
    } catch (e) {
      setFlash(String(e.message || e))
    } finally {
      setBusy(false)
    }
  }

  async function runAllDrills() {
    setBusy(true)
    setFlash('')
    try {
      const r = await api('/api/drill/run-all', { method: 'POST' })
      setDrillRows(r.明细 || [])
      setLimits(r.门槛)
      setFlash(`整批演阵 · 未过 ${r.未过条数} · 耗时 ${r.耗时毫秒} ms`)
      await refreshStatus()
    } catch (e) {
      setFlash(String(e.message || e))
    } finally {
      setBusy(false)
    }
  }

  async function exportSummary() {
    setBusy(true)
    setFlash('')
    try {
      const r = await api('/api/export/summary')
      setExportText(r.正文 || '')
      setFlash(r.整包通过 ? '摘要已导出 · 门闩全过' : '摘要已导出 · 仍有门未过')
    } catch (e) {
      setFlash(String(e.message || e))
    } finally {
      setBusy(false)
    }
  }

  async function captureEvidence() {
    setBusy(true)
    setFlash('')
    try {
      const r = await api('/api/evidence/capture', { method: 'POST' })
      setEvidence(r)
      setLimits(r.门槛)
      setFlash(
        r.绿态导出?.门闩全过
          ? `红/绿证据已落盘 · 绿态轮次 ${r.绿态导出?.轮次} / 红态轮次 ${r.红态导出?.轮次}`
          : '证据已落盘，但绿态仍有门未过',
      )
      await refreshStatus()
    } catch (e) {
      setFlash(String(e.message || e))
    } finally {
      setBusy(false)
    }
  }

  const headCopy = {
    队册廊: '三套环深入册。信用是环内剩余可写格，满时必为零。',
    水位牌: '水位牌占用与入队席信用同轮同票；左侧水位柱按末态抬升。',
    入队席: '写口激励看信用是否下降；满时信用必须为零且不得再降。',
    出队席: '读口激励看信用是否回升；空时不得回升，读口不得下水。',
    波迹屏: '节拍时间线含满列与信用列。满态快照逐轮核信用归零。',
    综合哨: '信用对账、四屏同票、满半往返、切档隔离与锁存耗时诸门；任一门红整票未过。',
    演阵表: '演阵含信用单步、满态信用零、三档满半往返与切档隔离。',
    机况条: '服务计数与工具链就绪。进程异常保持零。',
  }

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand-mark">
          <h1>环队</h1>
          <span>同步环形队列观测台</span>
        </div>
        <div className="live-chips">
          <span className={`chip ${status?.仿真器就绪 ? 'on' : 'off'}`}>
            仿真器 {status?.仿真器就绪 ? '就绪' : '未就绪'}
          </span>
          <span className={`chip ${status?.综合器就绪 ? 'on' : 'off'}`}>
            综合器 {status?.综合器就绪 ? '就绪' : '未就绪'}
          </span>
          <span className="chip">仿真 {status?.仿真次数 ?? 0}</span>
          <span className="chip">综合 {status?.综合次数 ?? 0}</span>
          <span className="chip">末态信用 {status?.末态信用 ?? '-'}</span>
        </div>
      </header>

      <div className="workspace">
        <nav className="rail" aria-label="观测面">
          {tabs.map((name) => (
            <button
              key={name}
              type="button"
              className={tab === name ? 'on' : ''}
              onClick={() => setTab(name)}
            >
              {name}
            </button>
          ))}
        </nav>

        <main className="stage">
          <div className="stage-head">
            <div>
              <h2>{tab}</h2>
              <p>{headCopy[tab]}</p>
            </div>
            <div className="ops">
              {(tab === '水位牌' || tab === '入队席' || tab === '出队席' || tab === '波迹屏' || tab === '综合哨') && (
                <button className="btn" disabled={busy} onClick={runSim}>跑仿真</button>
              )}
              {tab === '综合哨' && (
                <button className="btn" disabled={busy} onClick={runSynth}>跑综合</button>
              )}
              {(tab === '波迹屏' || tab === '综合哨') && (
                <button className="btn ghost" disabled={busy} onClick={exportSummary}>导出队况摘要</button>
              )}
              {tab === '综合哨' && (
                <button className="btn ghost" disabled={busy} onClick={captureEvidence}>抓红/绿证据</button>
              )}
              {tab === '演阵表' && (
                <button className="btn" disabled={busy} onClick={runAllDrills}>跑全部演阵</button>
              )}
              <button className="btn ghost" disabled={busy} onClick={() => loadTab(tab)}>刷新本面</button>
            </div>
          </div>

          {tab === '队册廊' && (
            <div className="slot-grid">
              {(catalog?.实例 || []).map((p) => (
                <article className="slot" key={p.编号}>
                  <span className="code">{p.编号}</span>
                  <strong>{p.队名}</strong>
                  <dl>
                    <dt>深度</dt><dd>{p.深度}</dd>
                    <dt>位宽</dt><dd>{p.位宽}</dd>
                    <dt>几乎满线</dt><dd>{p.几乎满线}</dd>
                    <dt>几乎空线</dt><dd>{p.几乎空线}</dd>
                  </dl>
                  <p className="note">{p.说明}</p>
                </article>
              ))}
            </div>
          )}

          {(tab === '水位牌' || tab === '入队席' || tab === '出队席') && (
            <>
              <TicketBar ticket={reconcile} />
              <div className="layout-split">
                <LevelGauge level={level?.水位} depth={depthHint} credit={level?.信用} />
                <div>
                  <div className="meter-row">
                    <div className="meter">
                      <span className="k">水位牌占用</span>
                      <span className="v">{level?.占用 ?? `${level?.水位 ?? '-'} / ${depthHint}`}</span>
                    </div>
                    <div className="meter">
                      <span className="k">{tab === '入队席' ? '入队席信用' : tab === '出队席' ? '出队后信用' : '信用'}</span>
                      <span
                        className={`v ${
                          level?.信用 == null || level?.满 == null
                            ? ''
                            : (level.信用 === 0) === (level.满 === '是')
                              ? 'ok'
                              : 'bad'
                        }`}
                      >
                        {level?.信用 ?? '-'}
                      </span>
                    </div>
                    <div className="meter">
                      <span className="k">{tab === '出队席' ? '空' : '满'}</span>
                      <span className="v">{tab === '出队席' ? (level?.空 ?? '-') : (level?.满 ?? '-')}</span>
                    </div>
                    <div className="meter">
                      <span className="k">仿真</span>
                      <span className={`v ${level?.仿真通过 ? 'ok' : 'bad'}`}>
                        {level?.仿真通过 ? '通过' : '未过/未知'}
                      </span>
                    </div>
                  </div>
                  <p className="note">
                    {tab === '入队席' && '对照波迹屏里写使能=是的节拍：未满时信用逐笔降一；满时信用为零且满写不再降。'}
                    {tab === '出队席' && '对照波迹屏里读使能=是的节拍：信用逐笔升一；空读不得升。'}
                    {tab === '水位牌' && (level?.说明 || '尚未跑仿真时，打开本面会自动取水位与信用。')}
                  </p>
                </div>
              </div>
            </>
          )}

          {tab === '波迹屏' && (
            <>
              <TicketBar ticket={reconcile} />
              <p className="note">{wave?.摘要}</p>
              <div className="wave-board">
                <table>
                  <thead>
                    <tr>
                      <th>节拍</th>
                      <th>深度档</th>
                      <th>写</th>
                      <th>写数据</th>
                      <th>读</th>
                      <th>读数据</th>
                      <th>满</th>
                      <th>空</th>
                      <th>水位</th>
                      <th>信用</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(wave?.节拍 || []).slice(-80).map((r) => (
                      <tr key={`${r.节拍}-${r.深度档}-${r.写数据}-${r.读数据}`}>
                        <td>{r.节拍}</td>
                        <td>{r.深度档}</td>
                        <td>{r.写使能}</td>
                        <td>{r.写数据}</td>
                        <td>{r.读使能}</td>
                        <td>{r.读数据}</td>
                        <td className={r.满 === '是' ? 'cell-full' : ''}>{r.满}</td>
                        <td>{r.空}</td>
                        <td>{r.水位}</td>
                        <td className={r.信用 === 0 && r.满 === '否' ? 'cell-bad' : ''}>{r.信用}</td>
                      </tr>
                    ))}
                    {!(wave?.节拍 || []).length && (
                      <tr><td colSpan={10}>尚未跑仿真，或节拍为空。</td></tr>
                    )}
                  </tbody>
                </table>
              </div>
              {(wave?.满态快照 || []).length > 0 && (
                <>
                  <h3 className="subhead">满态快照（每轮信用须为零）</h3>
                  <table className="plain-table">
                    <thead>
                      <tr><th>档</th><th>轮</th><th>水位</th><th>信用</th><th>核对</th></tr>
                    </thead>
                    <tbody>
                      {wave.满态快照.map((s, i) => (
                        <tr key={i}>
                          <td>{['浅', '中', '深'][s.深度档] ?? s.深度档}</td>
                          <td>{s.轮}</td>
                          <td>{s.水位}</td>
                          <td>{s.信用}</td>
                          <td><Badge ok={s.信用 === 0} text={s.信用 === 0 ? '零' : '非零'} /></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </>
              )}
              {exportText && <div className="export-box">{exportText}</div>}
            </>
          )}

          {tab === '综合哨' && (
            <>
              <TicketBar ticket={reconcile} />
              {synth && (
                <div className="meter-row">
                  <div className="meter">
                    <span className="k">锁存告警</span>
                    <span className={`v ${synth.锁存告警 ? 'bad' : 'ok'}`}>{synth.锁存告警}</span>
                  </div>
                  <div className="meter">
                    <span className="k">综合耗时</span>
                    <span className="v">{synth.耗时毫秒} ms</span>
                  </div>
                  <div className="meter">
                    <span className="k">综合</span>
                    <span className={`v ${synth.通过 ? 'ok' : 'bad'}`}>{synth.通过 ? '通过' : '未过'}</span>
                  </div>
                </div>
              )}
              <h3 className="subhead">信用对账</h3>
              <CreditPanel credit={reconcile?.信用对账} />
              <h3 className="subhead">门闩（同轮同票）</h3>
              <table className="plain-table">
                <thead>
                  <tr>
                    <th>门闩</th>
                    <th>结果</th>
                    <th>说明</th>
                  </tr>
                </thead>
                <tbody>
                  {limits &&
                    Object.entries(limits).map(([k, g]) => (
                      <tr key={k}>
                        <td>{k}</td>
                        <td><Badge ok={!!g.通过} text={g.通过 ? '通过' : '未过'} /></td>
                        <td>{g.说明}</td>
                      </tr>
                    ))}
                </tbody>
              </table>
              {evidence && (
                <div className="evidence-box">
                  <h3 className="subhead">红/绿证据</h3>
                  <p className="note">
                    绿态轮次 {evidence.绿态导出?.轮次} · 满态信用零{' '}
                    {evidence.绿态导出?.满态信用零 ? '是' : '否'} · 门闩全过{' '}
                    {evidence.绿态导出?.门闩全过 ? '是' : '否'}
                  </p>
                  <p className="note mono">{evidence.绿态导出?.路径}</p>
                  <p className="note">
                    红态轮次 {evidence.红态导出?.轮次} · 信用对账通过{' '}
                    {evidence.红态导出?.信用对账通过 ? '是' : '否'} · 门闩全过{' '}
                    {evidence.红态导出?.门闩全过 ? '是' : '否'} · 失败条数{' '}
                    {evidence.红态导出?.失败条数}
                  </p>
                  <p className="note mono">{evidence.红态导出?.路径}</p>
                  <p className="note">
                    只改页面文案：门闩全过 {evidence.页面仅改文案?.门闩全过 ? '是' : '否'} ·{' '}
                    {evidence.页面仅改文案?.说明}
                  </p>
                  <p className="note">时间戳可分：{evidence.时间戳可分 ? '是' : '否'}</p>
                </div>
              )}
              {exportText && <div className="export-box">{exportText}</div>}
            </>
          )}

          {tab === '演阵表' && (
            <div className="twin">
              <table className="plain-table">
                <thead>
                  <tr>
                    <th>编号</th>
                    <th>标题</th>
                    <th>期望</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {drills.map((d) => (
                    <tr key={d.编号}>
                      <td>{d.编号}</td>
                      <td>
                        <div>{d.标题}</div>
                        <div className="note">{d.说明}</div>
                      </td>
                      <td>{d.期望}</td>
                      <td>
                        <button className="btn ghost" disabled={busy} onClick={() => runDrill(d.编号)}>
                          跑演阵
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <div>
                <h2 style={{ margin: '0 0 0.55rem', fontSize: '1.1rem' }}>最近结果</h2>
                {!drillRows.length && <p className="note">尚未跑演阵。</p>}
                <table className="plain-table">
                  <thead>
                    <tr>
                      <th>编号</th>
                      <th>结果</th>
                      <th>轮次</th>
                      <th>说明</th>
                    </tr>
                  </thead>
                  <tbody>
                    {drillRows.map((r, i) => (
                      <tr key={`${r.编号}-${i}`}>
                        <td>{r.编号}</td>
                        <td><Badge ok={!!r.核对通过} text={r.核对通过 ? '通过' : '未过'} /></td>
                        <td>{r.轮次 ?? '-'}</td>
                        <td>{r.说明}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {tab === '机况条' && status && (
            <div className="meter-row">
              <div className="meter"><span className="k">仿真次数</span><span className="v">{status.仿真次数}</span></div>
              <div className="meter"><span className="k">综合次数</span><span className="v">{status.综合次数}</span></div>
              <div className="meter"><span className="k">演阵次数</span><span className="v">{status.演阵次数}</span></div>
              <div className="meter">
                <span className="k">进程异常</span>
                <span className={`v ${status.进程异常 ? 'bad' : 'ok'}`}>{status.进程异常}</span>
              </div>
              <div className="meter">
                <span className="k">信用来源</span>
                <span className="v">{status.信用来源 ?? '-'}</span>
              </div>
              <div className="meter">
                <span className="k">末态信用</span>
                <span className="v">{status.末态信用 ?? '-'}</span>
              </div>
              <div className="meter">
                <span className="k">仿真器</span>
                <span className={`v ${status.仿真器就绪 ? 'ok' : 'bad'}`}>
                  {status.仿真器就绪 ? '就绪' : '未就绪'}
                </span>
              </div>
              <div className="meter">
                <span className="k">综合器</span>
                <span className={`v ${status.综合器就绪 ? 'ok' : 'bad'}`}>
                  {status.综合器就绪 ? '就绪' : '未就绪'}
                </span>
              </div>
            </div>
          )}

          {flash && <p className="flash">{flash}</p>}
        </main>
      </div>
    </div>
  )
}
