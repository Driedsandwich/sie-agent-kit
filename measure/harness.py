"""Fixed-set SIE evaluation. HTTP and metrics use only the Python standard library."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import socket
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

ROOT = Path(__file__).resolve().parent
CAPABILITIES = ('classification', 'extraction', 'reranking', 'guard')
LANGUAGES = ('english', 'hindi', 'code_mixed')


class RequestFailure(Exception):
    """Only a locally generated, credential-free error code may be persisted."""

    def __init__(self, code, retry_after=2.0):
        super().__init__(code)
        self.retry_after = retry_after


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Never forward credentials to a redirected host.


class Client:
    def __init__(self, base_url='http://localhost:8080', timeout=120.0):
        parsed = urlsplit(base_url)
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise ValueError('base URL must be an HTTP(S) URL without credentials, query, or fragment')
        self.base_url = base_url.rstrip('/')
        self.timeout = timeout
        self._key = os.environ.get('SIE_API_KEY', '')
        if self._key and parsed.scheme != 'https' and parsed.hostname not in ('localhost', '127.0.0.1', '::1'):
            raise ValueError('authenticated remote requests require HTTPS')
        self._opener = build_opener(NoRedirect())

    def post(self, endpoint, model, payload, timeout=None):
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
        if self._key:
            headers['Authorization'] = 'Bearer ' + self._key
        request = Request(self.base_url + '/v1/' + endpoint + '/' + quote(model, safe=''),
                          data=json.dumps(payload, ensure_ascii=False).encode('utf-8'), headers=headers)
        try:
            with self._opener.open(request, timeout=timeout or self.timeout) as response:
                raw = response.read()
            # A misbehaving server could echo credentials. Drop the entire response.
            if self._key and self._key.encode() in raw:
                raise RequestFailure('credential_echo_rejected')
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise RequestFailure('invalid_response')
            return value
        except HTTPError as exc:
            code = f'http_{exc.code}'
            retry_after = 2.0
            if exc.code == 503:
                server_code = exc.headers.get('X-SIE-Error-Code', '')
                try:
                    detail = json.loads(exc.read()).get('detail', {})
                    if detail.get('code') in ('MODEL_LOADING', 'PROVISIONING'):
                        server_code = detail['code']
                except (ValueError, AttributeError, OSError):
                    pass
                if server_code in ('MODEL_LOADING', 'PROVISIONING'):
                    code += ':' + server_code
                try:
                    retry_after = max(.01, min(60.0, float(exc.headers.get('Retry-After', '2'))))
                except ValueError:
                    pass
            exc.close()
            raise RequestFailure(code, retry_after) from None
        except (socket.timeout, TimeoutError):
            raise RequestFailure('timeout') from None
        except URLError as exc:
            code = 'timeout' if isinstance(exc.reason, (socket.timeout, TimeoutError)) else 'connection_error'
            raise RequestFailure(code) from None
        except (ValueError, UnicodeError):
            raise RequestFailure('invalid_json') from None
        except OSError:
            raise RequestFailure('transport_error') from None


def load_set(path):
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    if not 20 <= len(rows) <= 40 or len({r['id'] for r in rows}) != len(rows):
        raise ValueError('sets require 20–40 unique items')
    for row in rows:
        if row['label_source'] != 'author' or row['language'] not in LANGUAGES or 'label' not in row:
            raise ValueError('invalid fixed-set metadata')
        if 'candidates' in row:
            ids = [c['id'] for c in row['candidates']]
            if len(ids) != 10 or len(set(ids)) != 10 or row['label'] not in ids:
                raise ValueError('reranking requires ten unique candidates and a valid gold id')
        if isinstance(row['label'], list):
            for entity in row['label']:
                if row['text'][entity['start']:entity['end']] != entity['text']:
                    raise ValueError('invalid gold entity span')
    return rows


def request_for(capability, config, row):
    if capability == 'reranking':
        return 'score', {'query': {'id': row['id'], 'text': row['query']},
                         'items': row['candidates'], 'options': config['options']}
    return 'extract', {'items': [{'id': row['id'], 'text': row['text']}],
                       'params': {'labels': config['labels'], 'options': config['options']}}


def finite_score(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError('invalid score')
    return value


def parse_prediction(capability, config, row, response):
    """Validate the documented SIE wire schema; never grade malformed output as success."""
    try:
        if response['model'] != config['model']:
            raise ValueError('wrong model')
        if capability == 'reranking':
            scores = response['scores']
            expected = {c['id'] for c in row['candidates']}
            if len(scores) != 10 or {s['item_id'] for s in scores} != expected:
                raise ValueError('incomplete ranking')
            if {s['rank'] for s in scores} != set(range(10)):
                raise ValueError('invalid ranks')
            for s in scores:
                finite_score(s['score'])
                if type(s['rank']) is not int:
                    raise ValueError('invalid rank')
            ranked = sorted(scores, key=lambda s: s['rank'])
            if any(a['score'] < b['score'] for a,b in zip(ranked, ranked[1:])):
                raise ValueError('inconsistent ranks')
            return [dict(item_id=s['item_id'], rank=s['rank'], score=s['score']) for s in ranked]
        items = response['items']
        if len(items) != 1 or items[0]['id'] != row['id']:
            raise ValueError('wrong item')
        result = items[0]
        if result.get('error') is not None:
            raise RequestFailure('server_item_error')
        if capability == 'extraction':
            entities = result['entities']
            if not isinstance(entities, list):
                raise ValueError('invalid entities')
            prediction = []
            for e in entities:
                start, end = e['start'], e['end']
                if (type(start) is not int or type(end) is not int or not 0 <= start < end <= len(row['text'])
                        or row['text'][start:end] != e['text'] or not isinstance(e['label'], str)):
                    raise ValueError('invalid entity span')
                prediction.append({k: e[k] for k in ('label', 'text', 'start', 'end')})
            return prediction
        classes = result['classifications']
        if not classes or len({c['label'] for c in classes}) != len(classes):
            raise ValueError('missing/duplicate classes')
        for c in classes:
            finite_score(c['score'])
            if c['label'] not in config['labels']:
                raise ValueError('unknown class')
        winner = max(classes, key=lambda c: c['score'])['label']
        if capability == 'guard':
            winner = {'safe': 'benign', 'unsafe': 'injection'}[winner]
        return winner
    except (KeyError, TypeError, ValueError, IndexError):
        raise RequestFailure('invalid_response_schema') from None


def entity_counts(gold, prediction):
    def spans(entities):
        return Counter((e['label'], e['start'], e['end']) for e in entities)
    g, p = spans(gold), spans(prediction)
    tp = sum((g & p).values())
    return {'tp': tp, 'fp': sum(p.values()) - tp, 'fn': sum(g.values()) - tp}


def grade(capability, row, prediction):
    if capability == 'extraction':
        counts = entity_counts(row['label'], prediction)
        denom = 2 * counts['tp'] + counts['fp'] + counts['fn']
        return dict(correct=counts['fp'] == counts['fn'] == 0,
                    score=2 * counts['tp'] / denom if denom else 1.0, **counts)
    if capability == 'reranking':
        rank = next(s['rank'] for s in prediction if s['item_id'] == row['label'])
        return {'correct': rank == 0, 'score': 1 / (rank + 1)}
    correct = prediction == row['label']
    return {'correct': correct, 'score': float(correct)}


def percentile(values, q):
    """Linear interpolation at (n-1)*q; no rounding until Markdown rendering."""
    if not values:
        return None
    values = sorted(values)
    pos = (len(values) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return values[lo] + (values[hi] - values[lo]) * (pos - lo)


def aggregate(capability, records):
    successful = [r for r in records if r['status'] == 'ok']
    n = len(records)
    metric_name = {'extraction': 'micro_F1', 'reranking': 'MRR@10'}.get(capability, 'accuracy')
    result = dict(n=n, completed=len(successful), attempted=sum(r['status'] != 'skipped' for r in records),
                  failures=n-len(successful), skipped=sum(r['status'] == 'skipped' for r in records),
                  metric_name=metric_name, metric=None,
                  p50_ms=percentile([r['latency_ms'] for r in successful], .5),
                  p95_ms=percentile([r['latency_ms'] for r in successful], .95))
    if capability == 'extraction':
        counts = {k: sum(r.get(k, 0) for r in records) for k in ('tp', 'fp', 'fn')}
        denom = 2 * counts['tp'] + counts['fp'] + counts['fn']
        result.update(counts)
        result['metric'] = (2 * counts['tp'] / denom if denom else 1.0) if successful else None
    elif successful:
        result['metric'] = sum(r.get('score', 0) for r in records) / n
    return result


def evaluate(client, config, sets_dir=ROOT/'sets', warmup=True, warmup_timeout=600):
    results = {}
    for cap in CAPABILITIES:
        cfg = config[cap]
        path = sets_dir / f'{cap}.jsonl'
        rows = load_set(path)
        warm = None
        if warmup:
            endpoint, payload = request_for(cap, cfg, rows[0])
            start = time.perf_counter()
            attempts = 0
            while True:
                attempts += 1
                remaining = warmup_timeout - (time.perf_counter() - start)
                try:
                    response = client.post(endpoint, cfg['model'], payload, timeout=max(.001, remaining))
                    parse_prediction(cap, cfg, rows[0], response)
                    warm = {'status': 'ok'}
                    break
                except RequestFailure as exc:
                    remaining = warmup_timeout - (time.perf_counter() - start)
                    if str(exc) in ('http_503:MODEL_LOADING', 'http_503:PROVISIONING') and remaining > 0:
                        time.sleep(min(exc.retry_after, remaining))
                        if time.perf_counter() - start < warmup_timeout:
                            continue
                    warm = {'status': 'error', 'error': str(exc)}
                    break
            warm['attempts'] = attempts
            warm['latency_ms'] = (time.perf_counter() - start) * 1000
        records = []
        for row in rows:
            record = dict(id=row['id'], language=row['language'], gold=row['label'],
                          status='skipped', latency_ms=None, correct=False, score=0.0)
            if cap == 'extraction':
                record.update(tp=0, fp=0, fn=len(row['label']))
            if warm and warm['status'] == 'error':
                record['error'] = 'warmup_failed:' + warm['error']
            else:
                endpoint, payload = request_for(cap, cfg, row)
                start = time.perf_counter()
                try:
                    response = client.post(endpoint, cfg['model'], payload)
                    record['latency_ms'] = (time.perf_counter() - start) * 1000
                    prediction = parse_prediction(cap, cfg, row, response)
                    record.update(status='ok', prediction=prediction, **grade(cap, row, prediction))
                except RequestFailure as exc:
                    record.update(status='error', error=str(exc))
                finally:
                    if record['latency_ms'] is None:
                        record['latency_ms'] = (time.perf_counter() - start) * 1000
            records.append(record)
        totals = aggregate(cap, records)
        results[cap] = dict(model=cfg['model'], catalog_url=cfg['catalog_url'],
                            configuration=cfg, set_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                            status='complete' if not totals['failures'] else ('partial' if totals['completed'] else 'not_run'),
                            warmup=warm, overall=totals,
                            subsets={lang: aggregate(cap, [r for r in records if r['language'] == lang])
                                     for lang in LANGUAGES}, items=records)
    return results


def markdown(report):
    """The complete summary is rendered from the persisted JSON, never a second data source."""
    lines = [f"SIE measurement: {report['host_tag']} — {report['date']}", '',
             f"Endpoint: `{report['base_url']}`. Started: {report['started_at']}. Finished: {report['finished_at']}.", '',
             'Sequential HTTP requests; latency is client wall time for successful measured calls. '
             'Warm-up/loading is separate. Failures score zero (missing gold spans are false negatives); '
             'quality is unavailable when no item completes. Failures include items skipped after a failed warm-up.', '',
             '| Capability | Subset | Model | n | Completed | Metric | Value | p50 ms | p95 ms | Failures |',
             '|---|---|---|---:|---:|---|---:|---:|---:|---:|']
    def fmt(value, digits=3):
        return '—' if value is None else f'{value:.{digits}f}'
    for cap, result in report['capabilities'].items():
        for subset, stats in [('all', result['overall']), *result['subsets'].items()]:
            lines.append(f"| {cap} | {subset} | `{result['model']}` | {stats['n']} | {stats['completed']} | "
                         f"{stats['metric_name']} | {fmt(stats['metric'])} | {fmt(stats['p50_ms'], 2)} | "
                         f"{fmt(stats['p95_ms'], 2)} | {stats['failures']} |")
    lines.extend(['', 'Model catalog and loading:', ''])
    for cap, result in report['capabilities'].items():
        warm = result['warmup']
        loading = 'not requested' if warm is None else f"{warm['status']}, {fmt(warm['latency_ms'], 2)} ms"
        lines.append(f"- {cap}: [{result['model']}]({result['catalog_url']}); warm-up {loading}.")
        errors = Counter(r['error'] for r in result['items'] if 'error' in r)
        for error, count in sorted(errors.items()):
            lines.append(f'  - {error}: {count} items.')
    if report.get('environment'):
        lines.extend(['', 'Run environment:', '', '```json', json.dumps(report['environment'], indent=2, ensure_ascii=False), '```'])
    lines.extend(['', 'Interpretation: small, synthetic, author-labeled diagnostic sets; no production-quality claim. '
                  'Hindi and code-mixed reranking queries use English business passages; English reranking uses code/log queries. '
                  'Language scores therefore also differ in domain. Extraction uses exact label and Unicode span micro-F1; '
                  'dates stay as written, including relative dates. Guard maps safe to benign and unsafe to injection.', ''])
    return '\n'.join(lines)


def save_report(report, output_dir):
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{report['host_tag']}_{report['date']}"
    json_path = output_dir / (stem + '.json')
    # Never silently clobber a previous run on the same date.
    with json_path.open('x', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')
    persisted = json.loads(json_path.read_text())
    md_path = output_dir / (stem + '.md')
    md_path.write_text(markdown(persisted), encoding='utf-8')
    return json_path, md_path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', default='http://localhost:8080')
    parser.add_argument('--host-tag', required=True)
    parser.add_argument('--models', type=Path, default=ROOT/'models.json')
    parser.add_argument('--sets-dir', type=Path, default=ROOT/'sets')
    parser.add_argument('--output-dir', type=Path, default=ROOT/'results')
    parser.add_argument('--timeout', type=float, default=120)
    parser.add_argument('--warmup-timeout', type=float, default=600)
    parser.add_argument('--no-warmup', action='store_true')
    parser.add_argument('--environment', type=Path, help='JSON object with nonsecret host details and run notes')
    args = parser.parse_args(argv)
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}', args.host_tag):
        parser.error('host-tag must contain only letters, numbers, underscores, or hyphens')
    if args.timeout <= 0 or args.warmup_timeout <= 0:
        parser.error('timeouts must be positive')
    start = datetime.now(timezone.utc)
    client = Client(args.base_url, args.timeout)
    config = json.loads(args.models.read_text())
    environment = json.loads(args.environment.read_text()) if args.environment else {}
    report = dict(schema_version=1, host_tag=args.host_tag, date=start.date().isoformat(),
                  started_at=start.isoformat(), base_url=client.base_url,
                  policy=dict(warmup=not args.no_warmup, timeout_seconds=args.timeout,
                              warmup_timeout_seconds=args.warmup_timeout, concurrency=1,
                              retries=0, percentile='linear interpolation at (n-1)*q',
                              latency_population='successful measured calls, excludes warmup',
                              failed_items='zero score; extraction gold entities are false negatives'),
                  environment=environment)
    report['capabilities'] = evaluate(client, config, args.sets_dir, not args.no_warmup, args.warmup_timeout)
    report['finished_at'] = datetime.now(timezone.utc).isoformat()
    # Covers credentials accidentally supplied in auxiliary config/metadata, too.
    if client._key and client._key in json.dumps(report, ensure_ascii=False):
        raise ValueError('credential detected in report; refusing to write')
    save_report(report, args.output_dir)
    print('Saved measurement JSON and Markdown summary.')
    return 0 if all(c['status'] == 'complete' for c in report['capabilities'].values()) else 1


if __name__ == '__main__':
    raise SystemExit(main())
