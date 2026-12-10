import functools
import json
import os
import sqlite3
import sys
from pathlib import Path

import click
import yaml

from . import __version__
from .client import Client
from .config import active_cache, cache_path, remember_cache
from .errors import CLIError
from .store import Store


def emit(data=None, error=None, mode=None):
    payload = {'ok': error is None, 'schema_version': '1'}
    if error:
        payload['error'] = {'code': error.code, 'message': str(error)}
        if error.details is not None:
            payload['error']['details'] = error.details
    else:
        payload['data'] = data
    mode = mode or os.getenv('OUTPUT', 'auto')
    if mode == 'auto':
        mode = 'human' if sys.stdout.isatty() else 'yaml'
    if mode == 'json':
        click.echo(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        # Human output is deliberately the same readable, escaped YAML document.
        click.echo(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False).rstrip())


def output(fn):
    @click.option('--json', 'json_output', is_flag=True, help='JSON envelope.')
    @click.option('--yaml', 'yaml_output', is_flag=True, help='YAML envelope (default in pipes).')
    @functools.wraps(fn)
    def wrapper(*args, json_output=False, yaml_output=False, **kwargs):
        mode = 'json' if json_output else ('yaml' if yaml_output else None)
        try:
            if json_output and yaml_output:
                raise CLIError('invalid_options', 'Choose either --json or --yaml.')
            emit(fn(*args, **kwargs), mode=mode)
        except (OSError, sqlite3.Error) as exc:
            emit(error=CLIError('local_io_error', 'Local file/database operation failed.'), mode=mode)
            raise click.exceptions.Exit(1) from exc
        except CLIError as exc:
            emit(error=exc, mode=mode)
            raise click.exceptions.Exit(1) from None
    return wrapper


@click.group()
@click.version_option(__version__)
def main():
    """Local-first Mattermost CLI. Start with mm auth --help."""


@main.command()
@output
def status():
    """Check authentication (nonzero on failure)."""
    with Client() as client:
        return {'authenticated': True, 'server': client.url, 'user': client.me()}


def online_store(client):
    user = client.me()
    remember_cache(client.url, user['id'])
    return Store(cache_path(client.url, user['id']))


@main.command()
@click.argument('channel')
@click.option('-n', '--limit', default=100, type=click.IntRange(1, 1000000), show_default=True)
@click.option('--team', help='Team name or ID to disambiguate channel names.')
@output
def history(channel, limit, team):
    """Fetch N recent posts and save them locally (newest first)."""
    with Client() as client, online_store(client) as store:
        item = client.resolve(channel, team)
        posts = client.posts(item['id'], limit)
        # An ad-hoc history fetch must not jump an existing incremental cursor.
        store.save(item, posts, advance=not store.checkpoint(item['id']))
        return {'channel_id': item['id'], 'count': len(posts), 'messages': posts}


@main.command()
@click.argument('query')
@click.option('-c', '--channel')
@click.option('-n', '--limit', default=100, type=click.IntRange(1, 1000000))
@output
def search(query, channel, limit):
    """Search locally cached message text (literal substring, works offline)."""
    with Store(active_cache()) as store:
        return store.query(term=query, channel=channel, limit=limit)


@main.command('export')
@click.argument('channel')
@click.option('-f', '--format', 'fmt', type=click.Choice(['json', 'yaml', 'csv']), default='json')
@click.option('-o', '--output', 'destination', required=True, type=click.Path(path_type=Path))
@output
def export_messages(channel, fmt, destination):
    """Export all cached messages in a channel. Never overwrite a file."""
    import csv
    with Store(active_cache()) as store:
        posts = store.query(channel=channel, limit=None)
    try:
        with destination.open('x', encoding='utf-8', newline='') as out:
            destination.chmod(0o600)
            if fmt == 'csv':
                fields = ['id', 'channel_id', 'user_id', 'create_at', 'update_at', 'message']
                writer = csv.DictWriter(out, fieldnames=fields, extrasaction='ignore')
                writer.writeheader()
                for post in posts:
                    # Protect spreadsheet consumers against formula injection.
                    safe = {key: ("'" + value if isinstance(value, str) and
                            value.startswith(('=', '+', '-', '@', '\t', '\r')) else value)
                            for key, value in post.items()}
                    writer.writerow(safe)
            else:
                payload = {'ok': True, 'schema_version': '1', 'data': posts}
                if fmt == 'json':
                    json.dump(payload, out, ensure_ascii=False, indent=2)
                else:
                    yaml.safe_dump(payload, out, allow_unicode=True, sort_keys=False)
    except FileExistsError as exc:
        raise CLIError('file_exists', 'Export destination exists; choose a new filename.') from exc
    return {'count': len(posts), 'saved_to': str(destination), 'format': fmt}


@main.command()
@click.argument('channel')
@click.option('--team')
@click.option('--full', is_flag=True, help='Fetch ALL visible history and reconcile local deletions.')
@click.option('-n', '--limit', default=500, type=click.IntRange(1, 1000000), help='Initial fetch only.')
@output
def sync(channel, team, full, limit):
    """Incrementally sync a channel, including edits; --full reconciles deletions."""
    from .sync import sync_channel
    with Client() as client, online_store(client) as store:
        return sync_channel(client, store, client.resolve(channel, team), full=full, limit=limit)


@main.command()
@click.option('--url', help='Server URL including subpath, e.g. https://chat.example.com/mm.')
@click.option('--token-stdin', is_flag=True, help='Read a PAT/session token from stdin, never argv.')
@click.option('--password', 'password_login', is_flag=True, help='Interactive username/password/MFA login.')
@click.option('--save', is_flag=True, help='Save a verified token using DPAPI / OS keyring.')
@output
def auth(url, token_stdin, password_login, save):
    """Authenticate via env, hidden PAT prompt, stdin, or password."""
    from .config import credentials, normalize_url, save_credentials
    if token_stdin and password_login:
        raise CLIError('invalid_options', 'Choose one authentication method.')
    if token_stdin:
        if not url:
            url = os.getenv('MATTERMOST_URL')
        if not url:
            raise CLIError('invalid_options', '--token-stdin requires --url or MATTERMOST_URL.')
        token = sys.stdin.read().strip()
        if not token:
            raise CLIError('not_authenticated', 'No token on stdin.')
    elif password_login:
        if not url or not sys.stdin.isatty():
            raise CLIError('interactive_required', 'Password login requires --url and an interactive terminal.')
        username = click.prompt('Username / email', err=True)
        password = click.prompt('Password', hide_input=True, err=True)
        mfa = click.prompt('MFA code (blank if disabled)', default='', show_default=False,
                           hide_input=True, err=True)
        with Client(url=url) as client:
            body = {'login_id': username, 'password': password}
            if mfa:
                body['token'] = mfa
            response = client.request('POST', 'users/login', json=body)
            token = response.headers.get('Token')
            if not token:
                raise CLIError('not_authenticated', 'Server did not provide a login token; SSO may be required.')
    elif url:
        if os.getenv('MATTERMOST_TOKEN'):
            token = os.environ['MATTERMOST_TOKEN']
        elif sys.stdin.isatty():
            token = click.prompt('Personal access / session token', hide_input=True, err=True)
        else:
            raise CLIError('not_authenticated', 'Use --token-stdin or set MATTERMOST_URL and MATTERMOST_TOKEN.')
    else:
        url, token = credentials()
    url = normalize_url(url)
    with Client(url=url, token=token) as client:
        user = client.me()
    if save:
        save_credentials(url, token, user)
    remember_cache(url, user['id'])
    return {'authenticated': True, 'saved': save, 'server': url, 'user': user}


@main.command()
@output
def whoami():
    """Show current authenticated user."""
    with Client() as client:
        return {'user': client.me()}


@main.command()
@output
def teams():
    """List joined teams."""
    with Client() as client:
        return client.teams()


@main.command()
@click.option('--team')
@output
def channels(team):
    """List joined channels; use ref or ID in history/sync."""
    with Client() as client:
        return client.channels(team)


def unread_counts(client, channel):
    counts = client.channel_unread(channel['id'])
    messages, mentions = counts.get('msg_count'), counts.get('mention_count')
    if type(messages) is not int or type(mentions) is not int:
        raise CLIError('api_error', 'Mattermost did not return valid channel unread counts.')
    return {
        'channel_id': channel['id'],
        'ref': channel.get('ref', channel['id']),
        'display_name': channel.get('display_name') or channel['name'],
        'type': channel.get('type'),
        'unread_messages': messages,
        'unread_mentions': mentions,
    }


def has_unread(row):
    return row['unread_messages'] > 0 or row['unread_mentions'] > 0


@main.command()
@click.argument('channel', required=False)
@click.option('--team', help='Limit team channels to a joined team; DMs are not team-scoped.')
@click.option('-n', '--limit', type=click.IntRange(1, 200),
              help='Max posts with CHANNEL (default: 20).')
@output
def unread(channel, team, limit):
    """List unread counts or read one channel's unread window without marking it read."""
    if channel is None and limit is not None:
        raise CLIError('invalid_options', '--limit requires a CHANNEL.')
    with Client() as client:
        if channel is None:
            results = (unread_counts(client, item) for item in client.channels(team))
            return [row for row in results if has_unread(row)]
        limit = limit or 20
        row = unread_counts(client, client.resolve(channel, team))
        messages = client.unread_posts(row['channel_id'], limit) if has_unread(row) else []
        return {**row, 'count': len(messages), 'limit_reached': len(messages) == limit,
                'messages': messages}


@main.command()
@click.argument('channel')
@click.option('--team')
@output
def info(channel, team):
    """Show channel metadata."""
    with Client() as client:
        return client.resolve(channel, team)


@main.command()
@click.argument('post_id')
@click.option('-n', '--limit', default=100, type=click.IntRange(1, 1000))
@output
def thread(post_id, limit):
    """Read a thread (up to N posts, not cached)."""
    from .client import segment
    with Client() as client:
        response = client.get(f'posts/{segment(post_id)}/thread', perPage=limit)
        return sorted(response.get('posts', {}).values(),
                      key=lambda p: (p.get('create_at', 0), p['id']))[:limit]


@main.command()
@click.argument('channel')
@click.argument('message')
@click.option('--team')
@click.option('--reply-to', help='Root post ID for a reply.')
@click.option('--yes', is_flag=True, help='Explicitly authorize sending this message.')
@output
def send(channel, message, team, reply_to, yes):
    """Send a message. Refuses without --yes. Never retries writes."""
    if not yes:
        raise CLIError('confirmation_required', 'Sending requires explicit --yes.')
    if not message.strip():
        raise CLIError('invalid_message', 'Message must not be empty.')
    with Client() as client:
        item = client.resolve(channel, team)
        body = {'channel_id': item['id'], 'message': message}
        if reply_to:
            body['root_id'] = reply_to
        return client.request('POST', 'posts', json=body).json()


@main.command()
@click.option('--all', 'all_channels', is_flag=True, help='Include uncached joined channels.')
@click.option('--include-dms', is_flag=True, help='Also sync direct/group messages.')
@click.option('--team')
@click.option('--full', is_flag=True, help='Reconcile complete visible channel histories.')
@click.option('-n', '--limit', default=500, type=click.IntRange(1, 1000000), help='Initial fetch per channel.')
@output
def refresh(all_channels, include_dms, team, full, limit):
    """Refresh cached joined channels; --all opts into discovering more."""
    from .sync import sync_channel
    synced, failed = [], []
    with Client() as client, online_store(client) as store:
        cached = {row['id'] for row in store.stats()}
        joined = client.channels(team)
        for item in joined:
            if not all_channels and item['id'] not in cached:
                continue
            if item.get('type') in ('D', 'G') and not include_dms:
                continue
            try:
                synced.append(sync_channel(client, store, item, full=full, limit=limit))
            except CLIError as exc:
                failed.append({'channel_id': item['id'], 'code': exc.code, 'message': str(exc)})
        # Don't silently retain revoked channels as if they were refreshed.
        if not team:
            for cid in cached - {c['id'] for c in joined}:
                failed.append({'channel_id': cid, 'code': 'not_joined',
                               'message': 'No longer joined; local copy retained. Use mm purge ID --yes.'})
    data = {'synced': synced, 'failed': failed}
    if failed:
        raise CLIError('partial_sync', 'Some channels were not refreshed.', details=data)
    if not synced:
        data['hint'] = 'No eligible channels. Use mm history CHANNEL or mm refresh --all.'
    return data


@main.command()
@click.option('--hours', default=24.0, type=click.FloatRange(min=0, min_open=True))
@click.option('-c', '--channel')
@click.option('-n', '--limit', default=100, type=click.IntRange(1, 1000000))
@output
def recent(hours, channel, limit):
    """Read recent cached messages; no network requests."""
    import time
    with Store(active_cache()) as store:
        return store.query(channel=channel, since=int((time.time() - hours * 3600) * 1000), limit=limit)


@main.command()
@click.option('-c', '--channel')
@click.option('-n', '--limit', default=100, type=click.IntRange(1, 1000000))
@output
def today(channel, limit):
    """Read cached messages since local midnight."""
    from datetime import datetime
    since = int(datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
    with Store(active_cache()) as store:
        return store.query(channel=channel, since=since, limit=limit)


@main.command()
@output
def stats():
    """Show cached message counts and synchronization cursors."""
    with Store(active_cache()) as store:
        return store.stats()


@main.command('cache-info')
@output
def cache_info():
    """Identify the last authenticated/synced account used by offline queries."""
    from .config import home
    path = active_cache()
    data = json.loads((home() / 'active-cache.json').read_text(encoding='utf-8'))
    return dict(data, database=str(path))


@main.command()
@click.argument('channel')
@click.option('--yes', '-y', is_flag=True)
@output
def purge(channel, yes):
    """Delete a channel's LOCAL cache only; never deletes server messages."""
    if not yes:
        raise CLIError('confirmation_required', 'Local cache deletion requires --yes.')
    with Store(active_cache()) as store:
        return {'deleted': store.purge(channel), 'remote_deleted': False}


@main.command('remote-search')
@click.argument('query')
@click.option('--team', required=True, help='Joined team name or ID.')
@click.option('-n', '--limit', default=100, type=click.IntRange(1, 1000))
@output
def remote_search(query, team, limit):
    """Mattermost server-side search, including in:/from: syntax (not cached)."""
    from .client import segment
    with Client() as client:
        teams = [t for t in client.teams() if team in (t['id'], t['name'])]
        if len(teams) != 1:
            raise CLIError('team_not_found', 'Use a joined team name or ID.')
        results, seen, page = [], set(), 0
        while len(results) < limit:
            response = client.request('POST', f"teams/{segment(teams[0]['id'])}/posts/search",
                                      json={'terms': query, 'is_or_search': False, 'page': page,
                                            'per_page': min(100, limit - len(results))}).json()
            ordered = response.get('order', [])
            fresh = [pid for pid in ordered if pid not in seen]
            if not fresh:
                break
            results.extend(response['posts'][pid] for pid in fresh)
            seen.update(fresh)
            page += 1
        return results[:limit]


main.add_command(refresh, 'sync-all')
main.add_command(auth, 'login')
main.add_command(history, 'messages')
main.add_command(channels, 'chats')


if __name__ == '__main__':
    main()
