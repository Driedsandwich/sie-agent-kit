"""Start an isolated CPU server, measure it, and shut down its process group.
Run from the repository root after sourcing measure/env.sh.
"""
import argparse
import os
from pathlib import Path
import signal
import subprocess
import time
from urllib.request import urlopen

from measure import harness


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('port', nargs='?', type=int, default=8081)
    parser.add_argument('--models', type=Path, default=Path('measure/models.json'))
    parser.add_argument('--host-tag', default='cpu-small-box')
    parser.add_argument('--environment', type=Path, default=Path('measure/results/cpu-environment.json'))
    args, extra = parser.parse_known_args(argv)
    port = args.port
    runtime = Path('measure/.runtime')
    runtime.mkdir(parents=True, exist_ok=True)
    base = f'http://127.0.0.1:{port}'
    env = dict(os.environ, SIE_IPC_SOCKET_PATH=str(runtime.resolve()/f'sie-{port}.sock'),
               SIE_MODEL_FILE=str(args.models.resolve()))
    try:
        urlopen(base+'/readyz',timeout=1).close()
    except OSError:
        pass
    else:
        raise RuntimeError('port already has a server; choose another port')
    with (runtime/'cpu-server.log').open('w') as log:
        process = subprocess.Popen(['bash','measure/serve.sh','--port',str(port)],
                                   env=env, stdout=log, stderr=log, start_new_session=True)
        try:
            for _ in range(120):
                if process.poll() is not None:
                    raise RuntimeError('CPU server exited; inspect measure/.runtime/cpu-server.log')
                try:
                    urlopen(base+'/readyz',timeout=1).close()
                    break
                except OSError:
                    time.sleep(1)
            else:
                raise RuntimeError('CPU server readiness timed out')
            return harness.main(['--base-url',base,'--host-tag',args.host_tag,
                                 '--models',str(args.models),
                                 '--environment',str(args.environment), *extra])
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()


if __name__ == '__main__':
    raise SystemExit(main())
