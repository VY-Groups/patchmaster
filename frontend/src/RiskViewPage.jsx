import React, { useEffect, useState } from 'react';

export default function RiskViewPage({ API, apiFetch }) {
  const [result, setResult] = useState(null);
  const [error, setError] = useState('');
  const [offset, setOffset] = useState(0);
  const [hostId, setHostId] = useState('');
  const [filter, setFilter] = useState('');
  const limit = 50;
  useEffect(() => {
    let current = true;
    setResult(null);
    setError('');
    const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
    if (filter) params.set('host_id', filter);
    (async () => {
      try {
        const res = await apiFetch(`${API}/api/cve/intel/risk?${params}`);
        if (!res.ok) throw new Error(`Risk query failed (HTTP ${res.status})`);
        const data = await res.json();
        if (!Array.isArray(data.items)) throw new Error('Invalid risk response');
        if (current) setResult(data);
      } catch (e) {
        if (current) setError(e.message || 'Risk data unavailable');
      }
    })();
    return () => { current = false; };
  }, [API, apiFetch, offset, filter]);
  return (
    <div style={{ padding: 16 }}>
      <h2>Host vulnerability risk (PMRS)</h2>
      <p>Active recorded host/CVE mappings. Ranking is within the current page. Missing intelligence remains unknown; reported fixes are not compatibility approvals.</p>
      <form onSubmit={e => { e.preventDefault(); setOffset(0); setFilter(hostId.trim()); }}>
        <label>Host ID <input className="input" type="number" min="1" value={hostId} onChange={e => setHostId(e.target.value)} placeholder="All permitted hosts" /></label>
        <button className="btn" type="submit">Apply</button>
      </form>
      {error && <p role="alert">{error}</p>}
      {!result && !error && <p>Loading risk data…</p>}
      {result && <>
        <p>{result.total} active mappings in scope</p>
        {result.items.map(v => (
          <div key={`${v.host_id}:${v.cve_id}`} style={{ border: '1px solid var(--border-color)', padding: 12, marginBottom: 8 }}>
            <strong>{v.cve_id} · {v.hostname}</strong>
            <div>PMRS {v.pmrs.score} / 100 · {v.pmrs.priority}</div>
            <div>KEV: {v.kev} · EPSS: {v.epss == null ? 'unknown' : `${(100 * v.epss).toFixed(2)}%`}</div>
            <div>{v.title}</div>
            <div>{v.package_name || 'Package unknown'} · installed {v.current_version || 'unknown'} · reported fix {v.reported_fixed_version || 'unknown'}</div>
            <div>Compatibility: {v.compatibility}</div>
            <details><summary>Risk factors and data gaps</summary><pre>{JSON.stringify({ breakdown: v.pmrs.breakdown, missing_factors: v.pmrs.missing_factors }, null, 2)}</pre></details>
          </div>
        ))}
        {result.items.length === 0 && <p>No active recorded mappings in this scope. This does not establish that the hosts are vulnerability-free.</p>}
        <button className="btn" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - limit))}>Previous</button>
        <button className="btn" disabled={offset + limit >= result.total} onClick={() => setOffset(offset + limit)}>Next</button>
      </>}
    </div>
  );
}
