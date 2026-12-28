"""Mounted business routes with actual local identity middleware, no enterprise IdP."""
import os
from pathlib import Path
from unittest.mock import patch
import unittest
import app as core
import identity
import test_erp_imports as fixtures


class BusinessIntegration(unittest.TestCase):
    def setUp(self):
        self.old_db = getattr(core.app.state, 'db', None)
        self.old_tenants = getattr(core.app.state, 'tenant_root', None)
        fixtures.ERPTests.setUp(self)
        core.app.state.tenant_root = Path(self.tmp.name) / 'tenants'

    def tearDown(self):
        for path, db in list(identity.engines.items()):
            if self.tmp.name in path:
                db.dispose()
                del identity.engines[path]
        fixtures.ERPTests.tearDown(self)
        core.app.state.db = self.old_db
        if self.old_tenants is None:
            del core.app.state.tenant_root
        else:
            core.app.state.tenant_root = self.old_tenants

    def test_mounted_routes_authentication_organization_and_review(self):
        org = identity.create_org('SIM BUSINESS A')
        other = identity.create_org('SIM BUSINESS B')
        password = 'simulated-business-local-test-123'
        for name, organization, role in [('maker', org, 'org_admin'), ('reviewer', org, 'org_admin'),
                                         ('foreign', other, 'org_admin'), ('reader', org, 'reader')]:
            identity.create_user(name, password, organization['id'], role)
        base = '/api/v1/business/governance'
        with patch.dict(os.environ, {'FINAGENT_AUTH_MODE': 'users'}):
            self.assertEqual(self.client.get(base + '/issues').status_code, 401)
            def login(name):
                self.client.cookies.clear()
                response = self.client.post('/api/v1/auth/login', json=dict(username=name, password=password))
                self.assertEqual(response.status_code, 200, response.text)
            login('maker')
            r = self.client.post(base + '/issues', json=dict(external_id='SIM-ISSUE', title='模拟异常',
                period='2026-01', rule_code='test', source_reference='simulated:row1', data_kind='simulated'))
            self.assertEqual(r.status_code, 201, r.text)
            rid = r.json()['id']
            path = base + '/issues/' + rid + '/transition'
            for v, action in [(1, 'assign'), (2, 'resolve')]:
                r = self.client.post(path, json=dict(expected_version=v, action=action, reason='模拟处理',
                                                     assignee='maker', evidence_reference='simulated:rerun'))
                self.assertEqual(r.status_code, 200, r.text)
            verify = dict(expected_version=3, action='verify', reason='模拟复验', evidence_reference='simulated:review')
            self.assertEqual(self.client.post(path, json=verify).status_code, 403)
            login('reader')
            self.assertEqual(self.client.post(path, json=verify).status_code, 403)
            login('foreign')
            self.assertEqual(self.client.get(base + '/issues').json(), [])
            self.assertEqual(self.client.post(path, json=verify).status_code, 404)
            login('reviewer')
            r = self.client.post(path, json=verify)
            self.assertEqual(r.status_code, 200, r.text)
            self.assertTrue(r.json()['independent_review'])
            self.assertTrue(self.client.get('/api/v1/enterprise/audit/verify').json()['valid'])

    def test_demo_quarantine_to_workflow(self):
        rows = fixtures.ERPTests.rows(self) + fixtures.ERPTests.rows(self, '002')
        rows[-1]['credit'] = '100.00'
        import hashlib
        batch = core.ingest(core.app.state.db, rows, hashlib.sha256(b'simulated-business-qa').hexdigest(),
                            'simulated-business.csv', kind='simulated')
        self.assertEqual(batch['accepted_rows'], 2)
        self.assertEqual(batch['rejected_rows'], 2)
        r = self.client.post('/api/v1/business/governance/issues/from-batch/' + batch['batch_id'])
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(r.json()['issues']), 2)
        r = self.client.post('/api/v1/business/reconciliation/batches/' + batch['batch_id'] + '/check',
            json=dict(currency='CNY', source_reference='simulated:source-manifest', source_count=4,
                      expected_accepted_debit='100.30', expected_accepted_credit='100.30'))
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['status'], 'matched')
        self.assertEqual(r.json()['quarantined_count'], 2)
        endpoint = '/api/v1/business/reconciliation/batches/' + batch['batch_id'] + '/check'
        payload = dict(currency='CNY', source_reference='simulated:source-manifest', source_count=4,
                       expected_accepted_debit='100.31', expected_accepted_credit='100.30')
        self.assertEqual(self.client.post(endpoint, json=payload).json()['status'], 'difference')
        payload.update(currency='USD', expected_accepted_debit='0', expected_accepted_credit='0')
        absent = self.client.post(endpoint, json=payload).json()
        self.assertEqual(absent['status'], 'not_assessed')
        self.assertTrue(absent['missing_currency'])


if __name__ == '__main__':
    unittest.main()
