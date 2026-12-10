"""Transactional local cache. Each server/account gets its own SQLite file."""
import json
import sqlite3

from .errors import CLIError


class Store:
    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=30)
        path.chmod(0o600)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS channels (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, ref TEXT NOT NULL,
                display_name TEXT NOT NULL, checkpoint INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS posts (
                id TEXT PRIMARY KEY, channel_id TEXT NOT NULL, user_id TEXT NOT NULL,
                message TEXT NOT NULL, create_at INTEGER NOT NULL,
                update_at INTEGER NOT NULL, payload TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS posts_channel_time ON posts(channel_id, create_at);
            CREATE INDEX IF NOT EXISTS posts_time ON posts(create_at);
        ''')

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.db.close()

    def channel_id(self, ref):
        rows = self.db.execute('SELECT id FROM channels WHERE id=? OR name=? OR ref=? '
                               'OR display_name=?', (ref, ref, ref, ref)).fetchall()
        if not rows:
            raise CLIError('channel_not_found', 'Channel is not cached. Run mm history first.')
        if len(rows) != 1:
            raise CLIError('ambiguous_channel', 'Multiple cached channels match; use ID or team/channel.')
        return rows[0]['id']

    def checkpoint(self, channel_id):
        row = self.db.execute('SELECT checkpoint FROM channels WHERE id=?', (channel_id,)).fetchone()
        return row['checkpoint'] if row else 0

    def save(self, channel, posts, *, replace=False, advance=True):
        cid = channel['id']
        previous = self.checkpoint(cid)
        timestamps = [max(p.get('update_at', 0), p.get('create_at', 0),
                          p.get('delete_at', 0)) for p in posts]
        checkpoint = max([previous, *timestamps]) if advance else previous
        with self.db:
            self.db.execute('''INSERT INTO channels VALUES(?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET name=excluded.name,ref=excluded.ref,
                display_name=excluded.display_name,checkpoint=excluded.checkpoint''',
                (cid, channel['name'], channel.get('ref', channel['name']),
                 channel.get('display_name', ''), checkpoint))
            if replace:
                self.db.execute('DELETE FROM posts WHERE channel_id=?', (cid,))
            for post in posts:
                if post.get('channel_id') != cid:
                    raise CLIError('api_error', 'Received a post for a different channel.')
                if post.get('delete_at', 0):
                    self.db.execute('DELETE FROM posts WHERE id=?', (post['id'],))
                else:
                    self.db.execute('''INSERT INTO posts VALUES(?,?,?,?,?,?,?)
                        ON CONFLICT(id) DO UPDATE SET message=excluded.message,
                        update_at=excluded.update_at,payload=excluded.payload
                        WHERE excluded.update_at>=posts.update_at''',
                        (post['id'], cid, post.get('user_id', ''), post.get('message', ''),
                         post.get('create_at', 0), post.get('update_at', post.get('create_at', 0)),
                         json.dumps(post, ensure_ascii=False)))

    def query(self, *, term=None, channel=None, since=None, limit=100):
        clauses, params = [], []
        if channel:
            clauses.append('p.channel_id=?')
            params.append(self.channel_id(channel))
        if term is not None:
            escaped = term.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
            clauses.append("p.message LIKE ? ESCAPE '\\'")
            params.append('%' + escaped + '%')
        if since is not None:
            clauses.append('p.create_at>=?')
            params.append(since)
        where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
        sql = ('SELECT p.payload,c.ref FROM posts p JOIN channels c ON p.channel_id=c.id' +
               where + ' ORDER BY p.create_at DESC,p.id DESC')
        if limit is not None:
            sql += ' LIMIT ?'
            params.append(limit)
        rows = self.db.execute(sql, params)
        return [dict(json.loads(row['payload']), channel=row['ref']) for row in rows]

    def stats(self):
        return [dict(row) for row in self.db.execute('''
            SELECT c.id,c.ref AS channel,count(p.id) AS messages,
                   min(p.create_at) AS oldest_at,max(p.create_at) AS newest_at,c.checkpoint
            FROM channels c LEFT JOIN posts p ON c.id=p.channel_id
            GROUP BY c.id ORDER BY messages DESC,c.ref
        ''')]

    def purge(self, channel):
        cid = self.channel_id(channel)
        with self.db:
            count = self.db.execute('DELETE FROM posts WHERE channel_id=?', (cid,)).rowcount
            self.db.execute('DELETE FROM channels WHERE id=?', (cid,))
        return count
