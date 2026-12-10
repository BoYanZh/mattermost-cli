"""Small Mattermost v4 client: TLS, bounded retries, no redirects or token logging."""
import time
from urllib.parse import quote

import httpx

from . import __version__
from .config import credentials, normalize_url
from .errors import CLIError


def segment(value):
    return quote(str(value), safe='')


class Client:
    def __init__(self, url=None, token=None):
        if url is None:
            url, token = credentials()
        self.url = normalize_url(url)
        headers = {'User-Agent': f'mattermost-local-cli/{__version__}'}
        if token:
            headers['Authorization'] = f'Bearer {token}'
        self.http = httpx.Client(base_url=self.url + '/api/v4/', headers=headers,
                                 timeout=30, follow_redirects=False)
        self._user = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.http.close()

    def request(self, method, path, **kwargs):
        # Only GET is retried: a timed-out write must not create a duplicate post.
        for attempt in range(4):
            try:
                response = self.http.request(method, path, **kwargs)
            except httpx.RequestError as exc:
                raise CLIError('network_error', 'Cannot reach Mattermost (network/TLS/timeout).') from exc
            if method == 'GET' and response.status_code in (429, 502, 503, 504) and attempt < 3:
                try:
                    delay = float(response.headers.get('Retry-After', 2 ** attempt))
                except ValueError:
                    delay = 2 ** attempt
                time.sleep(min(30, max(0, delay)))
                continue
            if response.status_code >= 300:
                codes = {401: 'not_authenticated', 403: 'forbidden', 404: 'not_found',
                         429: 'rate_limited'}
                raise CLIError(codes.get(response.status_code, 'api_error'),
                               f'Mattermost returned HTTP {response.status_code}.')
            return response
        raise CLIError('api_error', 'Request failed.')

    def get(self, path, **params):
        try:
            return self.request('GET', path, params=params).json()
        except ValueError as exc:
            raise CLIError('api_error', 'Mattermost did not return JSON; check the server URL.') from exc

    def me(self):
        if self._user is None:
            self._user = self.get('users/me')
        return self._user

    def teams(self):
        return self.get('users/me/teams')

    def channels(self, team=None):
        teams = self.teams()
        if team:
            teams = [t for t in teams if team in (t['id'], t['name'])]
            if not teams:
                raise CLIError('team_not_found', 'No joined team matches that name or ID.')
        found = {}
        for item in teams:
            for channel in self.get(f"users/me/teams/{segment(item['id'])}/channels"):
                # DMs can appear in every team's response.
                channel['team_name'] = item['name'] if channel.get('team_id') else ''
                channel['ref'] = (f"{channel['team_name']}/{channel['name']}"
                                  if channel.get('team_id') else channel['id'])
                found[channel['id']] = channel
        return list(found.values())

    def resolve(self, ref, team=None):
        # IDs are unambiguous, avoid enumerating every team for repeated syncs.
        if len(ref) == 26 and ref.isalnum():
            return self.get(f'channels/{segment(ref)}')
        channels = self.channels(team)
        exact = [c for c in channels if ref in (c['id'], c.get('ref'), c['name'])]
        matches = exact or [c for c in channels if ref.casefold() ==
                           c.get('display_name', '').casefold()]
        if not matches:
            raise CLIError('channel_not_found', 'No joined channel matches. Run mm channels.')
        if len(matches) != 1:
            raise CLIError('ambiguous_channel', 'Multiple channels match; use team/channel or an ID.')
        return matches[0]

    def channel_unread(self, channel_id):
        return self.get(f'users/{segment(self.me()["id"])}/channels/{segment(channel_id)}/unread')

    def unread_posts(self, channel_id, limit):
        user = segment(self.me()['id'])
        channel = segment(channel_id)
        member = self.get(f'channels/{channel}/members/{user}')
        last_viewed = member.get('last_viewed_at')
        if type(last_viewed) is not int or last_viewed <= 0:
            raise CLIError('unread_boundary_unavailable',
                           'Mattermost did not provide a usable channel read boundary.')
        result = self.get(f'users/{user}/channels/{channel}/posts/unread',
                          limit_before=0, limit_after=limit, skipFetchThreads='true')
        # Some servers fall back to recent history if there is no unread anchor.
        # Only consider ordered posts in this channel, strictly past the read boundary.
        posts = result.get('posts') or {}
        candidates = [posts[pid] for pid in dict.fromkeys(result.get('order') or [])
                      if pid in posts and posts[pid].get('channel_id') == channel_id
                      and posts[pid].get('create_at', 0) > last_viewed]
        oldest_first = sorted(candidates, key=lambda post: (post['create_at'], post['id']))
        return oldest_first[:limit][::-1]

    def posts(self, channel_id, limit=100):
        posts, seen, before = [], set(), None
        while limit is None or len(posts) < limit:
            params = {'per_page': min(200, limit - len(posts)) if limit else 200}
            if before:
                params['before'] = before
            result = self.get(f'channels/{segment(channel_id)}/posts', **params)
            order = result.get('order', [])
            if not order:
                break
            fresh = [pid for pid in order if pid not in seen]
            if not fresh:
                raise CLIError('pagination_stalled', 'Server repeated a posts page; cache unchanged.')
            posts.extend(result['posts'][pid] for pid in fresh)
            seen.update(fresh)
            before = order[-1]
        return posts[:limit]
