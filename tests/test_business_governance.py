import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
import app as core
import business_governance as g


class GovernanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir='work')
        self.db = core.engine('sqlite:///' + str(Path(self.tmp.name).resolve() / 'business.sqlite'))
        a = FastAPI()
        g.install(a)
        @a.middleware('http')
        async def context(request, call):
            x = core.request_database.set(self.db)
            o = core.request_organization.set(request.headers.get('org', 'A'))
            who = None if request.headers.get('demo') else dict(id=request.headers.get('actor', 'maker'), role=request.headers.get('role', 'org_admin'))
            u = core.request_actor.set(who)
            try:
                return await call(request)
            finally:
                core.request_database.reset(x)
                core.request_organization.reset(o)
                core.request_actor.reset(u)
        self.client = TestClient(a)
        self.base = '/api/v1/business/governance'

    def tearDown(self):
        self.client.close()
        self.db.dispose()
        self.tmp.cleanup()

    def post(self, suffix, payload, **kwargs):
        return self.client.post(self.base + suffix, json=payload, **kwargs)

    def test_master_history_cas_and_isolation(self):
        p = dict(entity='department', code='SIM-D', name='旧部门', effective_from='2026-01-01',
                 expected_version=0, source_reference='SIM master v1', data_kind='simulated')
        r = self.post('/masters', p)
        self.assertEqual(r.status_code, 201, r.text)
        rid = r.json()['id']
        self.assertEqual(self.post('/masters', p).status_code, 409)
        self.assertEqual(self.post('/masters', dict(p, expected_version=1)).status_code, 409)
        r = self.post('/masters', dict(p, name='新部门', effective_from='2026-06-01', expected_version=1))
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(len(r.json()['history']), 2)
        for day, expected in [('2026-05-31', '旧部门'), ('2026-06-01', '新部门')]:
            result = self.client.get(self.base + '/masters', params={'as_of': day}).json()
            self.assertEqual(result['rows'][0]['name'], expected)
        self.assertEqual(self.client.get(self.base + '/masters?as_of=2025-01-01').json()['rows'], [])
        self.assertEqual(self.client.get(self.base + '/masters/' + rid, headers={'org': 'B'}).status_code, 404)
        self.assertEqual(self.post('/masters', dict(p, code='x'), headers={'role': 'reader'}).status_code, 403)

    def issue(self):
        p = dict(external_id='SIM-Q1', title='科目缺失', rule_code='unknown-account', period='2026-01',
                 source_reference='SIM source row 7', data_kind='simulated')
        r = self.post('/issues', p)
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(self.post('/issues', p).json()['id'], r.json()['id'])
        self.assertEqual(self.post('/issues', dict(p, title='changed')).status_code, 409)
        return r.json()

    def test_issue_lifecycle_evidence_and_independent_review(self):
        r = self.issue()
        route = '/issues/' + r['id'] + '/transition'
        def move(action, version, **kw):
            headers = kw.pop('headers', {})
            return self.post(route, dict(action=action, expected_version=version, reason='模拟问题处理', **kw), headers=headers)
        self.assertEqual(move('verify', 1, evidence_reference='SIM').status_code, 409)
        self.assertEqual(move('assign', 1, assignee='accounting').json()['status'], 'assigned')
        self.assertEqual(move('resolve', 1, evidence_reference='SIM rerun').status_code, 409)
        self.assertEqual(move('resolve', 2).status_code, 409)
        self.assertEqual(move('resolve', 2, evidence_reference='SIM rerun').json()['status'], 'resolved')
        self.assertEqual(move('verify', 3, evidence_reference='SIM reviewed').status_code, 403)
        result = move('verify', 3, evidence_reference='SIM reviewed', headers={'actor': 'reviewer'})
        self.assertEqual(result.json()['status'], 'closed')
        self.assertTrue(result.json()['independent_review'])
        reopened = move('reopen', 4).json()
        self.assertEqual(reopened['status'], 'open')
        self.assertNotIn('independent_review', reopened)
        self.assertNotIn('verification_evidence', reopened)
        self.assertNotIn('resolution_evidence', reopened)
        history = self.client.get(self.base + '/issues/' + r['id'] + '/history').json()
        self.assertEqual(len(history), 5)
        self.assertEqual(move('assign', 5, assignee='x', headers={'org': 'B'}).status_code, 404)
        self.assertEqual(self.client.get(self.base + '/issues', headers={'org': 'B'}).json(), [])

    def test_demo_restrictions_and_invalid_input(self):
        p = dict(external_id='SIM-Q', title='x', rule_code='x', period='2026-01', source_reference='SIM', data_kind='uploaded')
        with patch.dict(os.environ, {'FINAGENT_AUTH_MODE': 'demo'}):
            self.assertEqual(self.post('/issues', p, headers={'demo': 'yes'}).status_code, 403)
            r = self.post('/issues', dict(p, data_kind='simulated'), headers={'demo': 'yes'})
            self.assertEqual(r.status_code, 201, r.text)
            self.assertFalse(r.json()['batch_linked'])
        self.assertEqual(self.post('/issues', dict(p, unexpected='x')).status_code, 422)
        self.assertEqual(self.post('/issues', dict(p, external_id='missing-batch', batch_id='missing')).status_code, 404)

    def test_quarantine_to_idempotent_issues(self):
        rows = [dict(posting_date='2026-01-01', voucher_no='SIM-BAD', currency='CNY',
                     account_code='6001', department_code='SIM-D', line_no='1', debit='0', credit='10')]
        batch = core.ingest(self.db, rows, 'simulated-hash', 'simulated.csv', kind='simulated')
        self.assertEqual(batch['rejected_rows'], 1)
        route = '/issues/from-batch/' + batch['batch_id']
        result = self.post(route, {})
        self.assertEqual(result.status_code, 200, result.text)
        issue = result.json()['issues'][0]
        self.assertTrue(issue['batch_linked'])
        self.assertIn('/row:2/', issue['source_reference'])
        self.assertEqual(self.post(route, {}).json()['issues'][0]['id'], issue['id'])
        self.assertEqual(self.post(route, {}, headers={'role': 'reader'}).status_code, 403)


if __name__ == '__main__':
    unittest.main()
