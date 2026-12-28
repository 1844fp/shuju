'use client';

import {useState} from 'react';
import {Alert, Button, Card, Input, Space} from 'antd';

export default function SyncReconciliation() {
  const [source, setSource] = useState('SIM-ERP');
  const [ledger, setLedger] = useState('L1');
  const [manifest, setManifest] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<{status: string; release_allowed: boolean}>();

  async function check() {
    setBusy(true);
    setError('');
    setResult(undefined);
    try {
      const controls = manifest.trim() ? JSON.parse(manifest) : {};
      const response = await fetch('/api/v1/business/sync/reconcile', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({...controls, source: source.trim(), ledger: ledger.trim()}),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error?.message || '核对失败，请检查清单、账套和权限');
      setResult(payload);
    } catch (failure) {
      setError(String(failure));
    } finally {
      setBusy(false);
    }
  }

  const labels: Record<string, string> = {matched: '核对一致', difference: '存在差异', not_assessed: '缺少控制清单，未评估'};
  return <Card title="模拟增量完整性核对">
    <Space wrap>
      <label>增量来源<Input value={source} onChange={e => setSource(e.target.value)}/></label>
      <label>增量账套<Input value={ledger} onChange={e => setLedger(e.target.value)}/></label>
    </Space>
    <p>填入从源端独立取得的水位、有效记录数和各币种金额。</p>
    <Input.TextArea aria-label="源端控制清单" rows={3} value={manifest} onChange={e => setManifest(e.target.value)}
      placeholder={'{"expected_watermark":1,"active_count":1,"totals":{"CNY":"100.00"},"source_reference":"SIM-ERP:export-1"}'}/>
    <Button loading={busy} disabled={!source.trim() || !ledger.trim()} onClick={check}>核对源端控制清单</Button>
    {error && <Alert type="error" role="alert" message={error}/>}
    {result && <>
      <Alert type={result.release_allowed ? 'success' : 'warning'} message={labels[result.status] || result.status}/>
      <details><summary>查看数量和金额核对证据</summary><pre style={{whiteSpace: 'pre-wrap'}}>{JSON.stringify(result, null, 2)}</pre></details>
    </>}
  </Card>;
}
