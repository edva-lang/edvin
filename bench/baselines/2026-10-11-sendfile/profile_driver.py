import http.client
import json
from pathlib import Path
import sys
import tempfile
sys.path.insert(0, str(Path.cwd() / 'bench'))
from nginx_comparison import Server, BODIES, validate_response

out = Path(sys.argv[1]).resolve()
out.mkdir(parents=True, exist_ok=False)
results = []
for workload, path in [('plaintext','/plaintext'), ('small','/small.txt'), ('medium','/medium.txt')]:
    with tempfile.TemporaryDirectory(prefix='edvin-profile-') as temporary:
        root = Path(temporary)
        for fixture, body in BODIES.items():
            (root / fixture[1:]).write_bytes(body)
        server = Server(str(Path('edvin').resolve()), 'edvin', 1, root, root, '0')
        server.command = ['strace', '-f', '-c', '-o', str(out / f'profile-{workload}.txt'), *server.command]
        try:
            server.start()
            connection = http.client.HTTPConnection('127.0.0.1', server.port, timeout=5)
            for i in range(1000):
                connection.request('GET', path)
                response = connection.getresponse()
                assert response.status == 200 and response.read() == BODIES[path]
            connection.close()
            results.append({'workload': workload, 'validated_requests': 1000, 'command': server.command})
        finally:
            server.stop()
(out / 'profile.json').write_text(json.dumps(results, indent=2)+'\n')
