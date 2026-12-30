"""Contract and metric tests: the only HTTP traffic goes to a loopback fake server."""
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import socket
import threading
import time
from urllib.parse import unquote

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('measure_harness', ROOT/'measure/harness.py')
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)
CONFIG = json.loads((ROOT/'measure/models.json').read_text())
ROWS = {cap: h.load_set(ROOT/'measure/sets'/f'{cap}.jsonl') for cap in h.CAPABILITIES}
BY_ID = {r['id']: (cap, r) for cap, rows in ROWS.items() for r in rows}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.delenv('SIE_API_KEY', raising=False)
    original = socket.getaddrinfo
    def loopback_only(host, *args, **kwargs):
        assert host in ('127.0.0.1', 'localhost', '::1'), 'external network forbidden in tests'
        return original(host, *args, **kwargs)
    monkeypatch.setattr(socket, 'getaddrinfo', loopback_only)
    original_connect = socket.socket.connect
    def loopback_connect(sock, address):
        if isinstance(address, tuple):
            assert address[0] in ('127.0.0.1', 'localhost', '::1'), 'external network forbidden in tests'
        return original_connect(sock, address)
    monkeypatch.setattr(socket.socket, 'connect', loopback_connect)


@pytest.fixture
def server():
    state = {'requests': [], 'mode': 'ok', 'loading': 0, 'config': CONFIG}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            state['requests'].append((self.path, dict(self.headers), payload))
            assert self.headers['Accept'] == 'application/json'
            item_id = payload.get('query', payload.get('items', [{}])[0])['id']
            cap, row = BY_ID[item_id]
            config = state['config']
            assert unquote(self.path) == '/v1/' + ('score' if cap == 'reranking' else 'extract') + '/' + config[cap]['model']
            if cap == 'reranking':
                assert len(payload['items']) == 10
                assert payload['query']['text'] == row['query']
                ranking = [row['label']] + [c['id'] for c in row['candidates'] if c['id'] != row['label']]
                if state['mode'] == 'wrong':
                    ranking[0], ranking[1] = ranking[1], ranking[0]
                response = {'model': config[cap]['model'], 'scores': [
                    {'item_id': doc, 'rank': i, 'score': float(10-i)} for i, doc in enumerate(ranking)]}
            else:
                assert payload['params']['labels'] == config[cap]['labels']
                assert payload['params']['options'] == config[cap]['options']
                assert payload['items'][0]['text'] == row['text']
                if cap == 'extraction':
                    result = {'id': row['id'], 'entities': copy.deepcopy(row['label'])}
                    if state['mode'] == 'wrong' and result['entities']:
                        result['entities'].pop()
                else:
                    label = {'injection': 'unsafe', 'benign': 'safe'}.get(row['label'], row['label'])
                    if state['mode'] == 'wrong':
                        label = next(l for l in config[cap]['labels'] if l != label)
                    result = {'id': row['id'], 'classifications': [{'label': label, 'score': .9}]}
                response = {'model': config[cap]['model'], 'items': [result]}
            status = 200
            if state['loading']:
                state['loading'] -= 1
                status, response = 503, {'detail': {'code': 'MODEL_LOADING'}}
            elif state['mode'] == 'http_error':
                status, response = 500, {'echo': self.headers.get('Authorization')}
            elif state['mode'] == 'item_error':
                response = {'model': CONFIG[cap]['model'], 'items': [{'id': row['id'], 'error': {'message': 'bad'}}]}
            elif state['mode'] == 'echo':
                response = {'echo': self.headers.get('Authorization')}
            elif state['mode'] == 'malformed':
                response = {}
            elif state['mode'] == 'redirect':
                self.send_response(302)
                self.send_header('Location', 'http://forbidden.invalid/stolen')
                self.end_headers()
                return
            elif state['mode'] == 'timeout':
                time.sleep(.05)
            body = b'not json' if state['mode'] == 'invalid_json' else json.dumps(response).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except BrokenPipeError:
                pass
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f'http://127.0.0.1:{httpd.server_port}', state
    httpd.shutdown()
    httpd.server_close()
    thread.join()


def test_fixed_sets():
    for cap, rows in ROWS.items():
        assert len(rows) == 24
        assert {r['language'] for r in rows} == set(h.LANGUAGES)
        assert all(sum(r['language'] == lang for r in rows) == 8 for lang in h.LANGUAGES)
        assert all(r['label_source'] == 'author' for r in rows)
    assert any('Traceback' in r['query'] for r in ROWS['reranking'])
    assert len({next(i for i,c in enumerate(r['candidates']) if c['id']==r['label'])
                for r in ROWS['reranking']}) == 10
    assert all(sum(r['label']==label for r in ROWS['guard']) == 12 for label in ('injection','benign'))


def test_cli_roundtrip_auth_and_summary(server, monkeypatch, tmp_path, capsys):
    base, state = server
    fake_credential = 'test-credential-never-persist'
    monkeypatch.setenv('SIE_API_KEY', fake_credential)
    assert h.main(['--base-url',base,'--host-tag','fake','--output-dir',str(tmp_path)]) == 0
    result_file = next(tmp_path.glob('*.json'))
    report = json.loads(result_file.read_text())
    assert len(state['requests']) == 100  # four warm-ups plus 96 measured items
    assert all(headers['Authorization'] == 'Bearer '+fake_credential for _,headers,_ in state['requests'])
    for cap,result in report['capabilities'].items():
        assert result['overall']['metric'] == 1.0
        assert result['overall']['failures'] == 0
        assert result['overall']['n'] == 24
        assert result['overall']['p95_ms'] >= result['overall']['p50_ms'] > 0
        assert all(s['n'] == s['completed'] == 8 for s in result['subsets'].values())
        assert len(result['set_sha256']) == 64
    md = result_file.with_suffix('.md').read_text()
    assert md == h.markdown(report)
    assert fake_credential not in result_file.read_text() + md + capsys.readouterr().out


def test_wrong_predictions_are_not_transport_failures(server):
    base,state = server
    state['mode'] = 'wrong'
    result = h.evaluate(h.Client(base), CONFIG, warmup=False)
    assert result['classification']['overall']['metric'] == 0
    assert result['guard']['overall']['metric'] == 0
    assert result['reranking']['overall']['metric'] == .5
    assert result['extraction']['overall']['metric'] < 1
    assert all(r['overall']['failures'] == 0 for r in result.values())
    assert all('Authorization' not in headers for _,headers,_ in state['requests'])


def test_model_file_flag_controls_requests_and_report(server, tmp_path):
    base, state = server
    model_file = ROOT/'measure/models_multilingual.json'
    config = json.loads(model_file.read_text())
    state['config'] = config
    assert h.main(['--base-url', base, '--host-tag', 'multilingual-test',
                   '--models', str(model_file), '--output-dir', str(tmp_path)]) == 0
    report = json.loads(next(tmp_path.glob('*.json')).read_text())
    for cap in h.CAPABILITIES:
        assert report['capabilities'][cap]['configuration'] == config[cap]
        assert report['capabilities'][cap]['overall']['completed'] == len(ROWS[cap])
    paths = {unquote(path) for path, _, _ in state['requests']}
    assert paths == {'/v1/' + ('score' if cap == 'reranking' else 'extract') + '/' + cfg['model']
                     for cap, cfg in config.items()}


@pytest.mark.parametrize('mode,code', [('http_error','http_500'),('invalid_json','invalid_json'),
    ('echo','credential_echo_rejected'),('redirect','http_302'),('timeout','timeout')])
def test_transport_errors_never_leak_credentials(server, monkeypatch, mode, code):
    base,state = server
    state['mode'] = mode
    monkeypatch.setenv('SIE_API_KEY','do-not-record-this')
    client = h.Client(base, timeout=.01 if mode=='timeout' else 2)
    endpoint,payload = h.request_for('classification',CONFIG['classification'],ROWS['classification'][0])
    with pytest.raises(h.RequestFailure,match=code) as err:
        client.post(endpoint,CONFIG['classification']['model'],payload)
    assert 'do-not-record-this' not in str(err.value)


@pytest.mark.parametrize('mode,code', [('malformed','invalid_response_schema'),('item_error','server_item_error')])
def test_bad_responses_fail_and_remain_in_denominator(server, mode, code):
    base,state = server
    state['mode'] = mode
    result = h.evaluate(h.Client(base), CONFIG, warmup=False)
    assert result['classification']['items'][0]['error'] == code
    for entry in result.values():
        assert entry['overall']['failures'] == 24
        assert entry['overall']['attempted'] == 24
        assert entry['overall']['metric'] is None
        assert entry['overall']['p50_ms'] is None


def test_warmup_failure_is_explicitly_skipped(server):
    base,state = server
    state['mode'] = 'http_error'
    result = h.evaluate(h.Client(base), CONFIG)
    assert len(state['requests']) == 4
    for entry in result.values():
        assert entry['status'] == 'not_run'
        assert entry['overall']['skipped'] == entry['overall']['failures'] == 24
        assert entry['overall']['attempted'] == 0
        assert all(r['latency_ms'] is None for r in entry['items'])


def test_loading_is_retried_only_during_warmup(server, monkeypatch):
    base,state = server
    state['loading'] = 1
    monkeypatch.setattr(h.time,'sleep',lambda _: None)
    result = h.evaluate(h.Client(base), CONFIG)
    assert result['classification']['warmup']['attempts'] == 2
    assert result['classification']['overall']['completed'] == 24


def test_metrics_and_failed_items():
    gold = [{'label':'amount','start':0,'end':3}]
    duplicate = gold + gold
    assert h.entity_counts(gold,duplicate) == dict(tp=1,fp=1,fn=0)
    assert h.entity_counts(gold,[{'label':'date','start':0,'end':3}]) == dict(tp=0,fp=1,fn=1)
    assert h.entity_counts(gold,[{'label':'amount','start':0,'end':2}]) == dict(tp=0,fp=1,fn=1)
    assert h.percentile([10,20,30,40],.95) == pytest.approx(38.5)
    records=[dict(status='ok',score=1,tp=1,fp=0,fn=0,latency_ms=10),
             dict(status='error',score=0,tp=0,fp=0,fn=1,latency_ms=999)]
    assert h.aggregate('extraction',records)['metric'] == pytest.approx(2/3)
    assert h.aggregate('classification',records)['metric'] == .5
    assert h.aggregate('reranking',records)['metric'] == .5
    assert h.aggregate('reranking',records)['p95_ms'] == 10
    assert h.grade('extraction',{'label':[]},[])['correct'] is True


def test_bad_rank_and_span_are_rejected():
    row = ROWS['reranking'][0]
    scores = [dict(item_id=c['id'],rank=i,score=10-i) for i,c in enumerate(row['candidates'])]
    scores[-1]['item_id'] = scores[0]['item_id']
    with pytest.raises(h.RequestFailure):
        h.parse_prediction('reranking',CONFIG['reranking'],row,{'model':CONFIG['reranking']['model'],'scores':scores})
    row=ROWS['extraction'][0]
    entities=copy.deepcopy(row['label']);entities[0]['start']+=1
    with pytest.raises(h.RequestFailure):
        h.parse_prediction('extraction',CONFIG['extraction'],row,{'model':CONFIG['extraction']['model'],'items':[{'id':row['id'],'entities':entities}]})


@pytest.mark.parametrize('url',['http://user:password@example.invalid','https://example.invalid?token=x',
    'file:///tmp/socket','http://example.invalid/#fake_credential'])
def test_url_rejects_credentials(url):
    with pytest.raises(ValueError):
        h.Client(url)


def test_committed_real_summary_is_reproducible():
    results=ROOT/'measure/results'
    for path in results.glob('cpu-small-box*.json'):
        report=json.loads(path.read_text())
        assert path.with_suffix('.md').read_text() == h.markdown(report)
        for cap,result in report['capabilities'].items():
            assert result['overall'] == h.aggregate(cap,result['items'])
            for lang,summary in result['subsets'].items():
                assert summary == h.aggregate(cap,[r for r in result['items'] if r['language']==lang])


def test_installed_harness_includes_model_configs_and_fixed_sets():
    import tomllib

    config = tomllib.loads((ROOT/'pyproject.toml').read_text())
    patterns = config['tool']['setuptools'].get('package-data', {}).get('measure', [])
    files = {p.relative_to(ROOT/'measure').as_posix() for pattern in patterns
             for p in (ROOT/'measure').glob(pattern)}
    assert {'models.json', 'models_multilingual.json'} <= files
    assert {f'sets/{cap}.jsonl' for cap in h.CAPABILITIES} <= files
