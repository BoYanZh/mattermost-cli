import json

import httpx
from click.testing import CliRunner

from mattermost_cli.cli import main


def fake_server(monkeypatch, tmp_path, handler):
    monkeypatch.setenv('MM_HOME', str(tmp_path))
    monkeypatch.setenv('MATTERMOST_URL', 'https://chat.example.com/mm')
    monkeypatch.setenv('MATTERMOST_TOKEN', 'test-token')
    real_client = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda **kw: real_client(
        **kw, transport=httpx.MockTransport(handler)))


def invoke(*args):
    result = CliRunner().invoke(main, [*args, '--json'])
    assert result.exit_code == 0, result.output or repr(result.exception)
    return json.loads(result.output)['data']


def test_status_without_login_is_structured_and_unsuccessful(tmp_path, monkeypatch):
    monkeypatch.setenv('MM_HOME', str(tmp_path))
    monkeypatch.delenv('MATTERMOST_URL', raising=False)
    monkeypatch.delenv('MATTERMOST_TOKEN', raising=False)
    result = CliRunner().invoke(main, ['status', '--json'])
    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload['ok'] is False
    assert payload['schema_version'] == '1'
    assert payload['error']['code'] == 'not_authenticated'


def test_status_preserves_server_subpath_and_auth_header(monkeypatch, tmp_path):
    def handler(request):
        assert request.url.path == '/mm/api/v4/users/me'
        assert request.headers['Authorization'] == 'Bearer test-token'
        return httpx.Response(200, json={'id': 'user1', 'username': 'tester'})
    fake_server(monkeypatch, tmp_path, handler)
    assert invoke('status') == {
        'authenticated': True, 'server': 'https://chat.example.com/mm',
        'user': {'id': 'user1', 'username': 'tester'},
    }


def test_history_paginates_then_searches_offline_and_exports(monkeypatch, tmp_path):
    pages = []
    def handler(request):
        path = request.url.path.removeprefix('/mm/api/v4/')
        if path == 'users/me':
            return httpx.Response(200, json={'id': 'u', 'username': 'tester'})
        if path == 'users/me/teams':
            return httpx.Response(200, json=[{'id': 't', 'name': 'demo'}])
        if path == 'users/me/teams/t/channels':
            return httpx.Response(200, json=[{'id': 'c', 'name': 'town-square',
                                             'team_id': 't', 'display_name': 'Town Square'}])
        if path == 'channels/c/posts':
            before = request.url.params.get('before')
            pages.append(before)
            post = {'id': 'old' if before else 'new', 'channel_id': 'c', 'user_id': 'u',
                    'message': 'older note' if before else '你好 Mattermost 100%',
                    'create_at': 1000 if before else 2000, 'update_at': 2000, 'delete_at': 0}
            return httpx.Response(200, json={'order': [post['id']], 'posts': {post['id']: post}})
        raise AssertionError(path)
    fake_server(monkeypatch, tmp_path, handler)
    result = invoke('history', 'town-square', '-n', '2')
    assert [p['id'] for p in result['messages']] == ['new', 'old']
    assert pages == [None, 'new']
    monkeypatch.delenv('MATTERMOST_TOKEN')
    monkeypatch.delenv('MATTERMOST_URL')
    assert [p['id'] for p in invoke('search', '100%', '-n', '5')] == ['new']
    assert invoke('search', '_') == []
    out = tmp_path / 'export.json'
    assert invoke('export', 'town-square', '-f', 'json', '-o', str(out))['count'] == 2
    assert len(json.loads(out.read_text(encoding='utf-8'))['data']) == 2
    collision = CliRunner().invoke(main, ['export', 'town-square', '-o', str(out), '--json'])
    assert collision.exit_code == 1
    assert json.loads(collision.output)['error']['code'] == 'file_exists'


def test_incremental_sync_updates_old_posts_and_handles_deletions(monkeypatch, tmp_path):
    state = {'incremental': False}
    def handler(request):
        path = request.url.path.removeprefix('/mm/api/v4/')
        if path == 'users/me':
            return httpx.Response(200, json={'id': 'u'})
        if path == 'users/me/teams':
            return httpx.Response(200, json=[{'id': 't', 'name': 'demo'}])
        if path == 'users/me/teams/t/channels':
            return httpx.Response(200, json=[{'id': 'c', 'name': 'general', 'team_id': 't'}])
        if path == 'channels/c/posts':
            if request.url.params.get('since'):
                assert dict(request.url.params) == {'since': '1999'}
                state['incremental'] = True
                posts = [dict(id='a', channel_id='c', user_id='u', message='edited',
                              create_at=1000, update_at=3000),
                         dict(id='b', channel_id='c', user_id='u', message='',
                              create_at=2000, update_at=3000, delete_at=3000)]
            else:
                posts = [dict(id='a', channel_id='c', user_id='u', message='original',
                              create_at=1000, update_at=1000),
                         dict(id='b', channel_id='c', user_id='u', message='remove me',
                              create_at=2000, update_at=2000)]
            return httpx.Response(200, json={'order': [p['id'] for p in posts],
                                             'posts': {p['id']: p for p in posts}})
        raise AssertionError(path)
    fake_server(monkeypatch, tmp_path, handler)
    invoke('history', 'general', '-n', '2')
    result = invoke('sync', 'general')
    assert state['incremental'] is True
    assert result['changed'] == 2
    assert [p['message'] for p in invoke('search', '')] == ['edited']


def test_auth_and_read_commands_do_not_write_remote(monkeypatch, tmp_path):
    def handler(request):
        assert request.method == 'GET'
        path = request.url.path.removeprefix('/mm/api/v4/')
        responses = {
            'users/me': {'id': 'u', 'username': 'tester'},
            'users/me/teams': [{'id': 't', 'name': 'demo'}],
            'users/me/teams/t/channels': [{'id': 'c', 'name': 'general', 'team_id': 't'}],
            'posts/root/thread': {'order': ['root'], 'posts': {
                'root': {'id': 'root', 'message': 'thread root', 'create_at': 1000}}},
        }
        return httpx.Response(200, json=responses[path])
    fake_server(monkeypatch, tmp_path, handler)
    assert invoke('auth')['authenticated'] is True
    assert invoke('whoami')['user']['username'] == 'tester'
    assert invoke('teams')[0]['name'] == 'demo'
    assert invoke('channels')[0]['ref'] == 'demo/general'
    assert invoke('info', 'general')['id'] == 'c'
    assert invoke('thread', 'root')[0]['message'] == 'thread root'
    result = CliRunner().invoke(main, ['send', 'general', 'hello', '--json'])
    assert result.exit_code == 1
    assert json.loads(result.output)['error']['code'] == 'confirmation_required'


def test_refresh_skips_dms_by_default_and_queries_recent_stats(monkeypatch, tmp_path):
    from datetime import datetime, timezone
    now = int(datetime.now(timezone.utc).timestamp() * 1000)
    def handler(request):
        path = request.url.path.removeprefix('/mm/api/v4/')
        responses = {
            'users/me': {'id': 'u'}, 'users/me/teams': [{'id': 't', 'name': 'demo'}],
            'users/me/teams/t/channels': [
                {'id': 'c', 'name': 'general', 'team_id': 't', 'type': 'O'},
                {'id': 'd', 'name': 'private-dm', 'team_id': '', 'type': 'D'}],
            'channels/c/posts': {'order': ['a'], 'posts': {
                'a': dict(id='a', channel_id='c', user_id='u', message='今日消息',
                          create_at=now, update_at=now)}},
        }
        return httpx.Response(200, json=responses[path])
    fake_server(monkeypatch, tmp_path, handler)
    assert invoke('refresh', '--all', '-n', '1')['synced'][0]['channel_id'] == 'c'
    assert len(invoke('today')) == 1
    assert len(invoke('recent', '--hours', '24')) == 1
    assert invoke('stats')[0]['messages'] == 1
    assert invoke('cache-info')['user_id'] == 'u'
    result = CliRunner().invoke(main, ['purge', 'general', '--json'])
    assert result.exit_code == 1
    assert invoke('purge', 'general', '--yes')['deleted'] == 1
    assert invoke('search', '') == []
