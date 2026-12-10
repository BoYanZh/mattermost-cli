"""Configuration and credentials. Tokens never appear in CLI output."""
import base64
import ctypes
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from platformdirs import user_data_path

from .errors import CLIError


def home():
    return Path(os.getenv('MM_HOME') or user_data_path('mattermost-cli', appauthor=False))


def normalize_url(url):
    url = url.strip().rstrip('/')
    parts = urlsplit(url)
    if (parts.scheme not in ('https', 'http') or not parts.hostname or parts.username
            or parts.password or parts.query or parts.fragment):
        raise CLIError('invalid_url', 'Use a server URL without credentials, query or fragment.')
    if parts.scheme == 'http' and parts.hostname not in ('localhost', '127.0.0.1', '::1'):
        raise CLIError('insecure_url', 'HTTPS is required except for loopback development servers.')
    return url


def load_config():
    path = home() / 'config.json'
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise CLIError('config_error', 'Cannot read CLI configuration.') from exc


def dpapi(data, *, decrypt=False):
    if os.name != 'nt':
        raise CLIError('unsupported_platform', 'Windows DPAPI requires Windows.')
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]

    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = Blob()
    crypt = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    fn = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                   ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    fn.restype = wintypes.BOOL
    if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise CLIError('credential_error', 'Windows could not protect/unprotect this credential.')
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel.LocalFree(target.data)


def save_credentials(url, token, user):
    home().mkdir(parents=True, exist_ok=True)
    home().chmod(0o700)
    config = {'url': url, 'user_id': user['id']}
    if os.name == 'nt':
        config['token_dpapi'] = base64.b64encode(dpapi(token.encode())).decode()
    else:
        import keyring
        try:
            keyring.set_password('mattermost-local-cli', url, token)
        except keyring.errors.KeyringError as exc:
            raise CLIError('credential_error', 'No usable OS keyring. Use environment variables.') from exc
        config['keyring'] = True
    path = home() / 'config.json'
    temporary = home() / 'config.json.tmp'
    with temporary.open('w', encoding='utf-8') as out:
        temporary.chmod(0o600)
        json.dump(config, out, indent=2)
    temporary.replace(path)


def credentials():
    config = load_config()
    env_url, env_token = os.getenv('MATTERMOST_URL'), os.getenv('MATTERMOST_TOKEN')
    # Never send a saved token to an environment-selected different server.
    if env_url or env_token:
        if not (env_url and env_token):
            raise CLIError('not_authenticated', 'Set both MATTERMOST_URL and MATTERMOST_TOKEN.')
        return normalize_url(env_url), env_token
    if not config.get('url'):
        raise CLIError('not_authenticated', 'Run mm auth --url URL --save first.')
    url = normalize_url(config['url'])
    if config.get('token_dpapi') and os.name == 'nt':
        try:
            token = dpapi(base64.b64decode(config['token_dpapi']), decrypt=True).decode()
        except (ValueError, UnicodeError) as exc:
            raise CLIError('credential_error', 'Saved credential is invalid; authenticate again.') from exc
    elif config.get('keyring') and os.name != 'nt':
        import keyring
        try:
            token = keyring.get_password('mattermost-local-cli', url)
        except keyring.errors.KeyringError as exc:
            raise CLIError('credential_error', 'Cannot read OS keyring.') from exc
    else:
        token = None
    if not token:
        raise CLIError('not_authenticated', 'No credential available. Run mm auth --save.')
    return url, token


def cache_path(url, user_id):
    digest = hashlib.sha256(f'{url}\0{user_id}'.encode()).hexdigest()[:24]
    return home() / f'messages-{digest}.db'


def remember_cache(url, user_id):
    home().mkdir(parents=True, exist_ok=True)
    home().chmod(0o700)
    path = home() / 'active-cache.json'
    temporary = path.with_suffix('.tmp')
    with temporary.open('w', encoding='utf-8') as out:
        temporary.chmod(0o600)
        json.dump({'server': url, 'user_id': user_id}, out)
    temporary.replace(path)


def active_cache():
    try:
        data = json.loads((home() / 'active-cache.json').read_text(encoding='utf-8'))
        return cache_path(data['server'], data['user_id'])
    except (OSError, ValueError, KeyError) as exc:
        raise CLIError('no_cache', 'No active local cache. Run mm history or mm refresh first.') from exc
