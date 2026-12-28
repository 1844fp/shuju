import unittest

import test_erp_imports as fixtures


class BusinessSyncTests(unittest.TestCase):
    setUp = fixtures.ERPTests.setUp
    tearDown = fixtures.ERPTests.tearDown

    def test_pull_restarts_after_delivered_page_and_checks_control(self):
        from infrastructure.simulated_erp_pull import pull
        def post(path, payload):
            response = self.client.post('/api/v1/business/sync' + path, json=payload)
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()

        rows = [dict(offset=i, business_key=f'R{i}', revision=1, operation='upsert',
                     effective_date='2026-01-31', currency='CNY', amount='100.01',
                     source_reference=f'simulated:r{i}') for i in range(1, 6)]
        export = dict(source='SIM', ledger='L1', data_kind='simulated', events=rows,
                      control=dict(expected_watermark=5, active_count=5, totals={'CNY':'500.05'},
                                   source_reference='simulated:independent-control'))
        partial = pull(export, post, page_size=2, max_pages=1)
        self.assertEqual((partial['accepted'], partial['complete']), (2, False))
        resumed = pull(export, post, page_size=2)
        self.assertEqual((resumed['accepted'], resumed['replayed'], resumed['confirmed_offset']), (3, 2, 5))
        self.assertTrue(resumed['reconciliation']['release_allowed'])
        replay = pull(export, post, page_size=3)
        self.assertEqual((replay['accepted'], replay['replayed']), (0, 5))
        export['control']['totals']['CNY'] = '500.04'
        self.assertFalse(pull(export, post)['reconciliation']['release_allowed'])

    def test_transactional_resume_late_revision_and_delete(self):
        base = '/api/v1/business/sync'
        params = {'source': 'SIM-ERP', 'ledger': 'L1'}

        def event(offset, rev, amount='19.20', operation='upsert'):
            return dict(offset=offset, business_key='DOC-1', revision=rev, amount=amount,
                        operation=operation, effective_date='2026-01-31', currency='CNY',
                        source_reference='SIM-ERP:journal')

        def write(*events):
            return self.client.post(base + '/pages', json=dict(**params, data_kind='simulated', events=events))

        def read():
            return self.client.get(base + '/snapshot', params=params).json()

        first = event(1, 2)
        self.assertEqual(write(first).json()['watermark'], 1)
        self.assertEqual(write(first).json()['accepted'], 0)
        self.assertEqual(write(event(3, 5)).status_code, 409)
        self.assertEqual(write(event(2, 3), event(3, 2, '20.00')).status_code, 409)
        self.assertEqual(read()['watermark'], 1)
        self.assertEqual(write(event(2, 1, '12.30')).json()['watermark'], 2)
        self.assertEqual(read()['rows'][0]['amount'], '19.20')
        self.assertEqual(write(event(3, 3, None, 'delete')).json()['watermark'], 3)
        final = read()['rows'][0]
        self.assertEqual(final['operation'], 'delete')
        self.assertEqual(final['revision'], 3)
        self.assertEqual(len(final['source_hash']), 64)
        other = self.client.get(base + '/snapshot', params=dict(params, ledger='L2')).json()
        self.assertEqual(other['rows'], [])

    def test_source_control_gates_release_and_currency(self):
        base = '/api/v1/business/sync'
        origin = dict(source='SIM-ERP', ledger='SME')
        events = [
            dict(offset=1, business_key='A', revision=1, operation='upsert',
                 effective_date='2026-01-31', currency='CNY', amount='12.30', source_reference='demo:A'),
            dict(offset=2, business_key='B', revision=1, operation='upsert',
                 effective_date='2026-01-31', currency='USD', amount='19.20', source_reference='demo:B'),
            dict(offset=3, business_key='B', revision=2, operation='delete',
                 effective_date='2026-02-01', currency='USD', source_reference='demo:delete-B'),
        ]
        written = self.client.post(base + '/pages', json=dict(**origin, data_kind='simulated', events=events))
        self.assertEqual(written.status_code, 200, written.text)

        def reconcile(**fields):
            response = self.client.post(base + '/reconcile', json={**origin, **fields})
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()

        missing = reconcile()
        self.assertEqual(missing['status'], 'not_assessed')
        self.assertFalse(missing['release_allowed'])
        manifest = dict(expected_watermark=3, active_count=1, totals={'CNY': '12.3'}, source_reference='demo:manifest')
        matched = reconcile(**manifest)
        self.assertTrue(matched['release_allowed'])
        self.assertEqual(matched['actual']['totals'], {'CNY': '12.30'})
        self.assertEqual(len(matched['source_control_hash']), 64)
        for field, value, mismatch in [('active_count', 2, 'active_count'), ('expected_watermark', 2, 'watermark'),
                                       ('totals', {'USD': '12.30'}, 'totals'), ('totals', {'CNY': '12.31'}, 'totals')]:
            with self.subTest(field=field, value=value):
                difference = reconcile(**dict(manifest, **{field: value}))
                self.assertFalse(difference['release_allowed'])
                self.assertEqual(difference['mismatches'], [mismatch])
