'use client';

import {useState} from 'react';
import {Alert, Button, Card, Input, Select, Space, Table} from 'antd';

type Rule = {id: string; code: string; version: number; data_kind: string};
type Issue = {id: string; title: string; status: string; source_reference: string};
type Result = {status: string; evaluated_rows: number; issues: Issue[]; source_sha256: string; periods: string[]; run_id?: string};
type RunRecord = {run_id: string; batch_id: string; status: string; evaluated_rows: number; recheck_of?: string | null};
const endpoint = '/api/v1/business/quality-rules';

async function request<T>(path: string, payload?: object): Promise<T> {
  const response = await fetch(endpoint + path, payload ? {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload),
  } : undefined);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error?.message || '请求失败，请检查输入和权限');
  return result;
}

export default function QualityRules() {
  const [rules, setRules] = useState<Rule[]>([]);
  const [selected, setSelected] = useState('');
  const [batch, setBatch] = useState('');
  const [code, setCode] = useState('SIM-QUALITY-01');
  const [version, setVersion] = useState('1');
  const [currency, setCurrency] = useState('CNY');
  const [kind, setKind] = useState('missing_department');
  const [threshold, setThreshold] = useState('100.00');
  const [result, setResult] = useState<Result>();
  const [history, setHistory] = useState<RunRecord[]>();
  const [recheck, setRecheck] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function perform(action: () => Promise<void>) {
    setBusy(true);
    setError('');
    try { await action(); }
    catch (failure) { setError(String(failure)); }
    finally { setBusy(false); }
  }

  return <Card title="批次质量规则">
    <Space wrap>
      <label>规则编号<Input value={code} onChange={e => setCode(e.target.value)}/></label>
      <label>规则版本<Input type="number" min={1} value={version} onChange={e => setVersion(e.target.value)}/></label>
      <Select aria-label="质量规则类型" value={kind} onChange={setKind} options={[
        {value: 'missing_department', label: '缺少部门'},
        {value: 'voucher_amount', label: '凭证金额超过阈值'},
      ]}/>
      <label>规则币种<Input maxLength={3} value={currency} onChange={e => setCurrency(e.target.value.toUpperCase())}/></label>
      {kind === 'voucher_amount' && <label>金额阈值<Input value={threshold} onChange={e => setThreshold(e.target.value)}/></label>}
      <Button disabled={busy || !code.trim() || !/^[1-9][0-9]*$/.test(version) || !/^[A-Z]{3}$/.test(currency)}
        onClick={() => perform(async () => {
          const rule = await request<Rule>('', {code: code.trim(), version: Number(version), kind, currency,
            threshold: kind === 'voucher_amount' ? threshold : '0.00', data_kind: 'simulated',
            source_reference: 'simulated:business-quality-workbench', approved: true});
          setRules(previous => [...previous.filter(item => item.id !== rule.id), rule]);
          setSelected(rule.id);
          setResult(undefined);
          setHistory(undefined);
          setRecheck('');
        })}>登记并核准模拟规则</Button>
    </Space>
    <Space wrap style={{marginTop: 12}}>
      <Button disabled={busy} onClick={() => perform(async () => setRules(await request<Rule[]>('')))}>加载规则版本</Button>
      <Select aria-label="选择质量规则版本" placeholder="选择规则版本" style={{minWidth: 230}} value={selected || undefined}
        options={rules.filter(rule => rule.data_kind === 'simulated').map(rule => ({value: rule.id, label: rule.code + ' / v' + rule.version}))}
        onChange={value => {setSelected(value); setResult(undefined); setHistory(undefined); setRecheck('');}}/>
      <label>待扫描批次编号<Input value={batch} onChange={e => {setBatch(e.target.value); setResult(undefined);}}/></label>
      <label>原运行编号（复验时填写）<Input value={recheck} onChange={e => setRecheck(e.target.value)}/></label>
      <Button disabled={busy || !selected || !batch.trim()} onClick={() => perform(async () => {
        setResult(undefined);
        setHistory(undefined);
        setResult(await request<Result>('/' + encodeURIComponent(selected) + '/run', {
          batch_id: batch.trim(), ...(recheck.trim() ? {recheck_of: recheck.trim()} : {}),
        }));
      })}>扫描批次并生成工单</Button>
      <Button disabled={busy || !selected} onClick={() => perform(async () => {
        setHistory(await request<RunRecord[]>('/' + encodeURIComponent(selected) + '/runs'));
      })}>查看规则运行历史</Button>
    </Space>
    {error && <Alert role="alert" type="error" message={error}/>}
    {history && <Table size="small" rowKey="run_id" scroll={{x: true}} dataSource={history} columns={[
      {title: '运行编号', dataIndex: 'run_id'}, {title: '批次', dataIndex: 'batch_id'},
      {title: '扫描行数', dataIndex: 'evaluated_rows'}, {title: '原运行编号', dataIndex: 'recheck_of'},
    ]}/>}
    {result && <>
      {result.run_id && <p>运行编号 <code>{result.run_id}</code></p>}
      <p>{result.status === 'not_assessed' ? '该币种没有可评估记录' : '已扫描 ' + result.evaluated_rows + ' 行，命中 ' + result.issues.length + ' 项'}。期间 {result.periods.join('、') || '无'}。</p>
      <Table size="small" rowKey="id" scroll={{x: true}} dataSource={result.issues} columns={[
        {title: '工单编号', dataIndex: 'id'}, {title: '问题', dataIndex: 'title'},
        {title: '来源', dataIndex: 'source_reference'},
      ]}/>
      <details><summary>批次来源哈希</summary><code style={{overflowWrap: 'anywhere'}}>{result.source_sha256}</code></details>
    </>}
  </Card>;
}
