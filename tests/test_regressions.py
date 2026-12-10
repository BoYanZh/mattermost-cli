"""Regression tests at the public command boundary using synthetic HTTP responses."""
import json
import os

import httpx
import pytest
import yaml
from click.testing import CliRunner

from mattermost_cli.cli import main


@pytest.fixture
def server(monkeypatch, tmp_path):
    monkeypatch.setenv('MM_HOME', str(tmp_path))
    monkeypatch.setenv('MATTERMOST_URL', 'https://chat.example.test/subpath')
    monkeypatch.setenv('MATTERMOST_TOKEN', 'synthetic-secret-do-not-print')
    routes = {
        'users/me': {'id': 'user'},
        'users/me/teams': [{'id': 'team', 'name': 'demo'}],
        'users/me/teams/team/channels': [{'id': 'channel', 'team_id': 'team',
                                         'name': 'general', 'type': 'O'}],
    }
    requests = []
    original = httpx.Client

    def handler(request):
        requests.append(request)
        route = request.url.path.removeprefix('/subpath/api/v4/')
        response = routes[route]
        if callable(response):
            return response(request)
        return httpx.Response(200, json=response)

    monkeypatch.setattr(httpx, 'Client', lambda **kw: original(
        **kw, transport=httpx.MockTransport(handler)))
    return routes, requests


def call(*args, success=True, input=None):
    result = CliRunner().invoke(main, [*args, '--json'], input=input)
    assert result.exit_code == (0 if success else 1), result.output or repr(result.exception)
    assert 'synthetic-secret-do-not-print' not in result.output
    return json.loads(result.output)


def post(pid='p', text='original', updated=100):
    return {'id': pid, 'channel_id': 'channel', 'message': text, 'user_id': 'user',
            'create_at': 100, 'update_at': updated}


def collection(*posts):
    return {'order': [p['id'] for p in posts], 'posts': {p['id']: p for p in posts}}


def test_unread_lists_counts_without_fetching_messages(server, tmp_path):
    routes, requests = server
    routes['users/me/teams/team/channels'].extend([
        {'id': 'read', 'team_id': 'team', 'name': 'read', 'type': 'O'},
        {'id': 'direct', 'team_id': '', 'name': 'user__other', 'type': 'D'},
    ])
    routes['users/user/channels/channel/unread'] = {'msg_count': 4, 'mention_count': 1}
    routes['users/user/channels/read/unread'] = {'msg_count': 0, 'mention_count': 0}
    routes['users/user/channels/direct/unread'] = {'msg_count': 0, 'mention_count': 1}
    results = call('unread', '--team', 'demo')['data']
    assert [(row['ref'], row['unread_messages'], row['unread_mentions']) for row in results] == [
        ('demo/general', 4, 1), ('direct', 0, 1),
    ]
    assert all(r.method == 'GET' and '/posts' not in r.url.path for r in requests)
    assert list(tmp_path.iterdir()) == []


def test_unread_posts_use_a_bounded_window_and_exclude_old_context(server, tmp_path):
    routes, requests = server
    routes['users/user/channels/channel/unread'] = {'msg_count': 4, 'mention_count': 1}
    routes['channels/channel/members/user'] = {'last_viewed_at': 100}
    first = dict(post('first'), create_at=101)
    second = dict(post('second'), create_at=102)
    later = dict(post('later'), create_at=103)
    old_edit = post('old', updated=200)
    payload = collection(old_edit, second, first, later)
    payload['posts']['extra'] = dict(post('extra'), create_at=102)
    routes['users/user/channels/channel/posts/unread'] = payload
    result = call('unread', 'demo/general', '-n', '2')['data']
    assert result['unread_messages'] == 4
    assert result['count'] == 2
    assert [p['id'] for p in result['messages']] == ['second', 'first']
    assert result['limit_reached'] is True
    [requested] = [r for r in requests if r.url.path.endswith('/posts/unread')]
    assert requested.url.params['limit_before'] == '0'
    assert requested.url.params['limit_after'] == '2'
    assert all(r.method == 'GET' for r in requests)
    assert list(tmp_path.iterdir()) == []


def test_unread_with_no_read_boundary_does_not_fetch_recent_history(server):
    routes, requests = server
    routes['users/user/channels/channel/unread'] = {'msg_count': 2, 'mention_count': 0}
    routes['channels/channel/members/user'] = {'last_viewed_at': 0}
    result = call('unread', 'general', success=False)
    assert result['error']['code'] == 'unread_boundary_unavailable'
    assert all('/posts' not in r.url.path for r in requests)


def test_unread_in_a_read_channel_returns_no_messages_without_fetching_posts(server):
    routes, requests = server
    routes['users/user/channels/channel/unread'] = {'msg_count': 0, 'mention_count': 0}
    result = call('unread', 'general')['data']
    assert result['count'] == 0
    assert result['messages'] == []
    assert result['limit_reached'] is False
    assert all('/posts' not in r.url.path for r in requests)


def test_delta_limit_does_not_advance_cursor(server):
    routes, requests = server
    routes['channels/channel/posts'] = collection(post())
    call('history', 'general', '-n', '1')
    routes['channels/channel/posts'] = collection(*(post(str(n), updated=200) for n in range(1000)))
    assert call('sync', 'general', success=False)['error']['code'] == 'sync_overflow'
    assert call('stats')['data'][0]['checkpoint'] == 100
    assert len(call('search', '')['data']) == 1


def test_full_sync_removes_missing_posts_and_uses_before_pagination(server):
    routes, requests = server
    routes['channels/channel/posts'] = collection(post('gone'), post('keep'))
    call('history', 'general', '-n', '2')
    routes['channels/channel/posts'] = lambda r: httpx.Response(
        200, json=collection() if r.url.params.get('before') else collection(post('keep')))
    assert call('sync', 'general', '--full')['data']['mode'] == 'full'
    assert [p['id'] for p in call('search', '')['data']] == ['keep']
    assert requests[-1].url.params['before'] == 'keep'


def test_history_does_not_skip_pending_delta(server):
    routes, requests = server
    routes['channels/channel/posts'] = collection(post())
    call('history', 'general', '-n', '1')
    routes['channels/channel/posts'] = collection(post('new', updated=500))
    call('history', 'general', '-n', '1')
    assert call('stats')['data'][0]['checkpoint'] == 100


def test_duplicate_channel_names_are_rejected(server):
    routes, requests = server
    routes['users/me/teams/team/channels'].append(
        {'id': 'other', 'team_id': 'team', 'name': 'general'})
    assert call('history', 'general', success=False)['error']['code'] == 'ambiguous_channel'


def test_authentication_errors_are_redacted(server):
    routes, requests = server
    routes['users/me'] = lambda r: httpx.Response(401, json={'message': 'synthetic-secret-do-not-print'})
    assert call('status', success=False)['error']['code'] == 'not_authenticated'


def test_transient_get_is_retried_but_write_is_not(server):
    routes, requests = server
    count = [0]
    def sometimes(request):
        count[0] += 1
        return httpx.Response(429, headers={'Retry-After': '0'}) if count[0] == 1 else \
            httpx.Response(200, json={'id': 'user'})
    routes['users/me'] = sometimes
    call('status')
    assert count == [2]
    routes['posts'] = lambda r: httpx.Response(503)
    assert call('send', 'general', 'hello', '--yes', success=False)['error']['code'] == 'api_error'
    assert len([r for r in requests if r.method == 'POST']) == 1


def test_network_failure_is_structured(server):
    routes, requests = server
    def timeout(request):
        raise httpx.ReadTimeout('synthetic-secret-do-not-print', request=request)
    routes['users/me'] = timeout
    assert call('status', success=False)['error']['code'] == 'network_error'


def test_redirect_is_not_followed(server):
    routes, requests = server
    routes['users/me'] = lambda r: httpx.Response(302, headers={'Location': 'https://other.example/'})
    assert call('status', success=False)['error']['code'] == 'api_error'
    assert len(requests) == 1


def test_environment_url_cannot_reuse_saved_token(server, monkeypatch):
    monkeypatch.delenv('MATTERMOST_TOKEN')
    assert call('status', success=False)['error']['code'] == 'not_authenticated'


def test_insecure_remote_url_is_rejected(server, monkeypatch):
    monkeypatch.setenv('MATTERMOST_URL', 'http://chat.example.test')
    assert call('status', success=False)['error']['code'] == 'insecure_url'


def test_refresh_partial_failure_returns_nonzero_with_details(server):
    routes, requests = server
    routes['channels/channel/posts'] = lambda r: httpx.Response(403)
    payload = call('refresh', '--all', success=False)
    assert payload['error']['code'] == 'partial_sync'
    assert payload['error']['details']['failed'][0]['code'] == 'forbidden'


def test_account_switch_has_separate_offline_cache(server):
    routes, requests = server
    routes['channels/channel/posts'] = collection(post())
    call('history', 'general', '-n', '1')
    routes['users/me'] = {'id': 'another-user'}
    call('auth')
    assert call('search', '')['data'] == []


def test_default_output_is_yaml_and_json_yaml_conflict_fails(server):
    result = CliRunner().invoke(main, ['whoami'])
    assert result.exit_code == 0
    assert yaml.safe_load(result.output)['ok'] is True
    assert call('whoami', '--yaml', success=False)['error']['code'] == 'invalid_options'


def test_csv_export_neutralizes_formula(server, tmp_path):
    routes, requests = server
    routes['channels/channel/posts'] = collection(post(text='=1+1'))
    call('history', 'general', '-n', '1')
    target = tmp_path / 'output.csv'
    call('export', 'general', '-f', 'csv', '-o', str(target))
    assert "'=1+1" in target.read_text(encoding='utf-8')


@pytest.mark.skipif(os.name != 'nt', reason='Windows DPAPI integration with synthetic token')
def test_saved_auth_is_encrypted_and_usable(server, monkeypatch, tmp_path):
    call('auth', '--url', 'https://chat.example.test/subpath', '--token-stdin', '--save',
         input='synthetic-secret-do-not-print\n')
    config = (tmp_path / 'config.json').read_text(encoding='utf-8')
    assert 'synthetic-secret-do-not-print' not in config
    assert 'token_dpapi' in config
    monkeypatch.delenv('MATTERMOST_URL')
    monkeypatch.delenv('MATTERMOST_TOKEN')
    assert call('status')['data']['authenticated'] is True


def test_remote_search_and_confirmed_send_payload(server):
    routes, requests = server
    routes['teams/team/posts/search'] = collection(post(text='found'))
    assert call('remote-search', 'in:general hello', '--team', 'demo', '-n', '1')['data'][0]['message'] == 'found'
    assert json.loads(requests[-1].content)['terms'] == 'in:general hello'
    routes['posts'] = post(text='hello')
    call('send', 'general', 'hello', '--reply-to', 'root', '--yes')
    assert json.loads(requests[-1].content) == {'channel_id': 'channel', 'message': 'hello', 'root_id': 'root'}
