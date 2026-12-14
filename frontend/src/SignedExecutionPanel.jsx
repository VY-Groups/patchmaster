import React, { useRef, useState } from 'react';

// A lost acknowledgement is not permission to create another execution.
export default function SignedExecutionPanel({ host, API, apiFetch, useInterval, mode, patchOptions, patchBlocked }) {
  const storageKey = 'pm.signed-execution.v1:' + host;
  const [executionId, setExecutionId] = useState(() => {
    try { return localStorage.getItem(storageKey) || ''; } catch { return ''; }
  });
  const [receipt, setReceipt] = useState(null);
  const [message, setMessage] = useState('');
  const [manifest, setManifest] = useState('');
  const [attestation, setAttestation] = useState('');
  const [busy, setBusy] = useState(false);
  const submitting = useRef(false);
  const endpoint = API + '/api/agent/' + encodeURIComponent(host);
  const terminal = receipt && receipt.host_fenced === false &&
    (receipt.state === 'success' || (receipt.state === 'failed' && receipt.execution_performed === false));

  const readResult = async () => {
    if (!executionId) return;
    try {
      const response = await apiFetch(endpoint + '/patch/executions/' + executionId);
      const result = await response.json();
      if (!response.ok || result.execution_id !== executionId) {
        setReceipt(null);
        setMessage('Execution evidence unavailable. Keep this ID and reconcile; do not redispatch.');
        return;
      }
      setReceipt(result);
      setMessage('');
    } catch {
      setReceipt(null);
      setMessage('Status unavailable. The operation may already have executed.');
    }
  };
  useInterval(readResult, executionId && !terminal ? 3000 : null);

  const submit = async () => {
    if (executionId || busy || submitting.current) return;
    let payload;
    try {
      if (mode === 'offline') {
        payload = JSON.parse(manifest);
        if (!Array.isArray(payload.artifacts) || !payload.artifacts.length || !payload.authorization ||
            !/^[0-9a-f]{32}$/.test(payload.execution_id)) throw new Error('A complete signed manifest is required.');
      } else {
        if (patchBlocked) return;
        const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16));
        const id = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
        payload = { ...patchOptions, execution_id: id };
      }
      if (!window.confirm('Authorize this signed operation on ' + host + '?')) return;
      // Save before submitting; abort if browser storage is unavailable.
      const previous = localStorage.getItem(storageKey);
      if (previous) {
        setExecutionId(previous);
        setMessage('An existing operation must be reconciled before dispatch.');
        return;
      }
      localStorage.setItem(storageKey, payload.execution_id);
      setExecutionId(payload.execution_id);
      setReceipt(null);
    } catch (error) {
      setMessage(error.message || 'Cannot persist execution identity.');
      return;
    }
    submitting.current = true;
    setBusy(true);
    try {
      const response = await apiFetch(endpoint + (mode === 'offline' ? '/offline/install' : '/patch/execute'),
        { method: 'POST', body: JSON.stringify(payload) });
      const result = await response.json();
      setMessage(response.ok && result.execution_id === payload.execution_id
        ? 'Admission acknowledged. Await verified completion.'
        : 'Admission refused or uncertain. Retain the execution ID and reconcile.');
    } catch {
      setMessage('Acknowledgement lost. Retain the execution ID; do not retry as a new operation.');
    } finally {
      setBusy(false);
      submitting.current = false;
    }
  };

  const distribute = async () => {
    if (executionId || busy || submitting.current) return;
    submitting.current = true;
    setBusy(true);
    try {
      const payload = JSON.parse(manifest);
      if (!Array.isArray(payload.artifacts) || !payload.artifacts.length ||
          !payload.authorization || !/^[0-9a-f]{32}$/.test(payload.execution_id)) {
        throw new Error('A complete signed manifest is required.');
      }
      if (!window.confirm('Transfer the approved artifacts to ' + host + ' without installing?')) return;
      for (const item of payload.artifacts) {
        const response = await apiFetch(endpoint + '/offline/distribute/' + encodeURIComponent(item.name),
          { method: 'POST', body: JSON.stringify(payload) });
        const result = await response.json();
        if (!response.ok || result.verified !== true || result.name !== item.name ||
            result.sha256 !== item.sha256 || result.size !== item.size) {
          throw new Error('Transfer not verified for ' + item.name);
        }
      }
      setMessage('All approved artifact transfer receipts verified. Installation requires separate submission.');
    } catch (error) {
      setMessage(error.message || 'Transfer uncertain. Verify before installation.');
    } finally {
      setBusy(false);
      submitting.current = false;
    }
  };

  const reconcile = async () => {
    if (!executionId || !receipt?.reconciliation_challenge || busy || submitting.current) return;
    submitting.current = true;
    setBusy(true);
    try {
      const payload = JSON.parse(attestation);
      if (!window.confirm('Submit independent recovery attestation for execution ' + executionId + '?')) return;
      const response = await apiFetch(endpoint + '/patch/executions/' + executionId + '/reconcile',
        { method: 'POST', body: JSON.stringify(payload) });
      const result = await response.json();
      if (!response.ok || result.reconciled !== true || result.execution_id !== executionId) {
        throw new Error('Reconciliation refused or uncertain.');
      }
      setMessage('Original fence reconciled. Historical execution outcome is unchanged.');
      await readResult();
    } catch (error) {
      setMessage(error.message || 'Reconciliation evidence unavailable. Do not redispatch.');
    } finally {
      setBusy(false);
      submitting.current = false;
    }
  };

  const clearCompleted = () => {
    if (!terminal) return;
    try {
      if (localStorage.getItem(storageKey) !== executionId) return;
      localStorage.removeItem(storageKey);
      setExecutionId('');
      setReceipt(null);
      setMessage('');
    } catch {
      setMessage('Cannot clear the completed local execution reference.');
    }
  };

  return (
    <div className="card">
      <h3>{mode === 'offline' ? 'Signed offline artifact execution' : 'Signed direct patch execution'}</h3>
      <p className="text-muted">Administrator authorization, configured agent TLS and trusted keys are required.
        A started response is not completion. This panel never automatically resubmits an operation.</p>
      {mode === 'offline' && !executionId && (
        <textarea className="input" rows={5} value={manifest} onChange={event => setManifest(event.target.value)}
          placeholder="Paste independent authority-signed artifact authorization JSON" />
      )}
      {mode === 'patch' && patchBlocked && !executionId &&
        <p className="text-muted">Choose explicit packages, latest policy and a snapshot; disable scripts, extra flags, holds and simulation/download-only options.</p>}
      <div className="form-row">
        {mode === 'offline' && !executionId &&
          <button className="btn btn-secondary" disabled={busy || !manifest.trim()} onClick={distribute}>
            Transfer approved artifacts
          </button>}
        <button className="btn btn-primary" disabled={!!executionId || busy || (mode === 'patch' ? patchBlocked : !manifest.trim())}
          onClick={submit}>{busy ? 'Submitting…' : 'Submit signed operation'}</button>
        <button className="btn btn-secondary" disabled={!executionId} onClick={readResult}>Check execution result</button>
        {terminal && <button className="btn btn-secondary" onClick={clearCompleted}>Clear completed reference</button>}
      </div>
      {executionId && <p>Execution ID: <code>{executionId}</code></p>}
      {receipt?.reconciliation_challenge && (
        <div>
          <p>Independent post-reboot verification is required. Paste an attestation signed for the displayed challenge.</p>
          <textarea className="input" rows={5} value={attestation} onChange={event => setAttestation(event.target.value)}
            placeholder="Independent signed reconciliation attestation JSON" />
          <button className="btn btn-secondary" disabled={busy || !attestation.trim()} onClick={reconcile}>
            Submit recovery attestation
          </button>
        </div>
      )}
      {message && <p role="status">{message}</p>}
      {receipt && <pre className="code-block" style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(receipt, null, 2)}</pre>}
    </div>
  );
}
