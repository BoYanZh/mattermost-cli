"""Exercise an installed CLI against a real loopback HTTP socket, using synthetic data only.

    python scripts/smoke.py --executable mm

Never reads Desktop profiles or real credentials. All state is in a temporary directory.
"""
import argparse
import json
import os
import shutil
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--executable', default='mm')
    args = parser.parse_args()
    executable = shutil.which(args.executable)
    if not executable:
        raise SystemExit('Install the CLI first: uv tool install .')

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.headers.get('Authorization') != 'Bearer synthetic-smoke-token':
                self.send_error(401)
                return
            path = urlsplit(self.path)
            routes = {
                '/mm/api/v4/users/me': {'id': 'smoke-user', 'username': 'smoke-user'},
                '/mm/api/v4/users/me/teams': [{'id': 't', 'name': 'demo'}],
                '/mm/api/v4/users/me/teams/t/channels': [
                    {'id': 'c', 'team_id': 't', 'type': 'O', 'name': 'general'}],
                '/mm/api/v4/users/smoke-user/channels/c/unread': {
                    'msg_count': 1, 'mention_count': 0},
                '/mm/api/v4/channels/c/members/smoke-user': {'last_viewed_at': 900},
            }
            if path.path in ('/mm/api/v4/channels/c/posts',
                             '/mm/api/v4/users/smoke-user/channels/c/posts/unread'):
                params = parse_qs(path.query)
                posts = [] if 'before' in params else [{
                    'id': 'p', 'channel_id': 'c', 'user_id': 'smoke-user',
                    'message': 'edited 你好 Mattermost' if 'since' in params else '你好 Mattermost',
                    'create_at': 1000, 'update_at': 2000 if 'since' in params else 1000,
                }]
                body = {'order': [p['id'] for p in posts], 'posts': {p['id']: p for p in posts}}
            elif path.path in routes:
                body = routes[path.path]
            else:
                self.send_error(404)
                return
            payload = json.dumps(body, ensure_ascii=False).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory(prefix='mattermost-cli-smoke-') as directory:
            env = dict(os.environ, MM_HOME=directory,
                       MATTERMOST_URL=f'http://127.0.0.1:{server.server_port}/mm',
                       MATTERMOST_TOKEN='synthetic-smoke-token', PYTHONUTF8='1')

            def run(*command, ok=True):
                result = subprocess.run([executable, *command, '--json'], env=env,
                                        capture_output=True, text=True, encoding='utf-8', timeout=30)
                assert result.returncode == (0 if ok else 1), result.stdout + result.stderr
                payload = json.loads(result.stdout)
                assert payload['ok'] is ok
                assert 'synthetic-smoke-token' not in result.stdout
                # Log the command, not Unicode/private arguments; legacy consoles remain safe.
                print(f"PASS: mm {command[0]}")
                return payload.get('data', payload.get('error'))

            assert run('status')['authenticated'] is True
            assert run('whoami')['user']['id'] == 'smoke-user'
            assert run('channels')[0]['ref'] == 'demo/general'
            assert run('unread')[0]['unread_messages'] == 1
            assert run('unread', 'demo/general', '-n', '5')['messages'][0]['id'] == 'p'
            assert not list(Path(directory).iterdir()), 'Unread must not create local cache files.'
            assert run('history', 'general', '-n', '10')['count'] == 1
            assert run('sync', 'general')['mode'] == 'incremental'
            # Remove credentials entirely: subsequent commands must work offline.
            env.pop('MATTERMOST_URL')
            env.pop('MATTERMOST_TOKEN')
            assert run('search', '你好')[0]['message'] == 'edited 你好 Mattermost'
            output = Path(directory) / 'export.json'
            assert run('export', 'general', '-o', str(output))['count'] == 1
            assert json.loads(output.read_text(encoding='utf-8'))['data'][0]['id'] == 'p'
            assert run('stats')[0]['messages'] == 1
            assert run('send', 'general', 'must-not-send', ok=False)['code'] == 'confirmation_required'
            assert run('status', ok=False)['code'] == 'not_authenticated'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    print('Installed CLI socket smoke: PASS (synthetic server only; not a production login test).')


if __name__ == '__main__':
    main()
