"""CPU launcher wiring without starting SIE or downloading models."""
from pathlib import Path

from measure import run_cpu


def test_launcher_forwards_model_file_to_server_and_harness(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    calls = {}

    class Process:
        pid = 12345

        def poll(self):
            return None

        def wait(self, timeout=None):
            calls['waited'] = True

    class Response:
        def close(self):
            pass

    probes = iter([False, True])

    def ready(*args, **kwargs):
        if not next(probes):
            raise OSError('no server yet')
        return Response()

    def start(command, **kwargs):
        calls['command'] = command
        calls['env'] = kwargs['env']
        return Process()

    def measure(argv):
        calls['argv'] = argv
        return 0

    monkeypatch.setattr(run_cpu, 'urlopen', ready)
    monkeypatch.setattr(run_cpu.subprocess, 'Popen', start)
    monkeypatch.setattr(run_cpu.harness, 'main', measure)
    monkeypatch.setattr(run_cpu.os, 'killpg', lambda *args: None)
    assert run_cpu.main(['8099', '--models', 'chosen.json', '--host-tag', 'multilingual',
                         '--environment', 'env.json', '--output-dir', 'results']) == 0
    assert Path(calls['env']['SIE_MODEL_FILE']) == tmp_path/'chosen.json'
    assert calls['command'] == ['bash', 'measure/serve.sh', '--port', '8099']
    assert calls['argv'] == ['--base-url', 'http://127.0.0.1:8099', '--host-tag', 'multilingual',
                             '--models', 'chosen.json', '--environment', 'env.json',
                             '--output-dir', 'results']
    assert calls['waited']
