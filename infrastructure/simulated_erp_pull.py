"""Replay a fixed simulated ERP export through the local HTTP API."""
import argparse
import hashlib
import json
import os
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler


class LocalOnly(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def pull(export, post, page_size=100, max_pages=None):
    if not 1 <= page_size <= 500 or (max_pages is not None and max_pages < 1):
        raise ValueError('分页参数超出范围')
    if export['data_kind'] != 'simulated':
        raise ValueError('仅接收模拟导出')
    events = export['events']
    if not events or any(type(row.get('offset')) is not int or row['offset'] != index
                         for index, row in enumerate(events, 1)):
        raise ValueError('导出偏移必须从1开始连续排列')
    identity = {key: export[key] for key in ('source', 'ledger')}
    accepted = sent = replayed = confirmed = 0
    for start in range(0, len(events), page_size):
        page = events[start:start + page_size]
        result = post('/pages', dict(identity, data_kind='simulated', events=page))
        accepted += result['accepted']
        sent += 1
        confirmed = page[-1]['offset']
        replayed += len(page) - result['accepted']
        if max_pages is not None and sent >= max_pages:
            break
    complete = confirmed == len(events)
    control = export.get('control') or {}
    result = post('/reconcile', {
        **{k: control[k] for k in ('expected_watermark', 'active_count', 'totals', 'source_reference') if k in control},
        **identity,
    }) if complete else None
    return dict(identity, data_kind='simulated', complete=complete, confirmed_offset=confirmed,
                accepted=accepted, replayed=replayed, pages=sent, reconciliation=result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('export', type=Path)
    parser.add_argument('--port', type=int, default=8000)
    parser.add_argument('--page-size', type=int, default=100)
    parser.add_argument('--max-pages', type=int)
    args = parser.parse_args()
    raw = args.export.read_bytes()
    base = f'http://127.0.0.1:{args.port}/api/v1/business/sync'
    opener = build_opener(ProxyHandler({}), LocalOnly())
    headers = {'Content-Type': 'application/json'}
    if token := os.getenv('FINAGENT_TOKEN'):
        headers['Authorization'] = 'Bearer ' + token

    def post(path, payload):
        try:
            with opener.open(Request(base + path, json.dumps(payload).encode(), headers, method='POST'),
                             timeout=15) as response:
                return json.load(response)
        except HTTPError as error:
            raise SystemExit(f'同步接口返回 HTTP {error.code}，修正后可重跑同一导出') from None

    result = pull(json.loads(raw), post, args.page_size, args.max_pages)
    result['export_sha256'] = hashlib.sha256(raw).hexdigest()
    print(json.dumps(result, ensure_ascii=False))
    if result['complete'] and not result['reconciliation']['release_allowed']:
        raise SystemExit(2)


if __name__ == '__main__':
    main()
