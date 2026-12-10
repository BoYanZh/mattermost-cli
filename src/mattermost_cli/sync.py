from .client import segment
from .errors import CLIError


def sync_channel(client, store, channel, *, full=False, limit=500):
    checkpoint = store.checkpoint(channel['id'])
    if full:
        posts = client.posts(channel['id'], limit=None)
        store.save(channel, posts, replace=True)
        mode = 'full'
    elif checkpoint:
        response = client.get(f"channels/{segment(channel['id'])}/posts",
                              since=max(1, checkpoint - 1))
        posts = list(response.get('posts', {}).values())
        # Mattermost's since endpoint is unpaginated and capped at 1000 changes.
        # Never silently advance past a potentially truncated delta.
        if len(posts) >= 1000:
            raise CLIError('sync_overflow', 'Delta reached 1000 posts; run mm sync CHANNEL --full.')
        store.save(channel, posts)
        mode = 'incremental'
    else:
        posts = client.posts(channel['id'], limit)
        store.save(channel, posts)
        mode = 'initial'
    return {'channel_id': channel['id'], 'channel': channel.get('ref', channel['name']),
            'changed': len(posts), 'mode': mode, 'checkpoint': store.checkpoint(channel['id'])}
