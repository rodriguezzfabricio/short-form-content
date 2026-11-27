"""Acquire and renew official Reddit OAuth tokens in a local session."""
from base64 import b64encode
import fcntl
import json
import os
from pathlib import Path
import secrets
from tempfile import NamedTemporaryFile
import time

from .network import BlockClass, FetchError

TOKEN_URL = 'https://www.reddit.com/api/v1/access_token'
REFRESH_MARGIN = 60


def write_session(path, state):
    with NamedTemporaryFile(mode='w', dir=path.parent, suffix='.session', delete=False) as stream:
        staging = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(state, stream)
            stream.flush()
            staging.replace(path)
        finally:
            staging.unlink(missing_ok=True)


def read_session(path):
    try:
        path.chmod(0o600)
        state = json.loads(path.read_text())
        return state if isinstance(state, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def acquire(auth, network):
    path = Path(auth['reddit_session'])
    path.parent.mkdir(parents=True, exist_ok=True)
    client = auth['reddit_client_id']
    grant = auth['reddit_grant']
    with open(path.with_suffix('.lock.session'), 'a', opener=lambda path, flags: os.open(path, flags, 0o600)) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = read_session(path)
        if (state.get('client_id'), state.get('grant')) != (client, grant):
            state = {'client_id': client, 'grant': grant}
        expires_at = state.get('expires_at', 0)
        if (isinstance(expires_at, (int, float)) and expires_at > time.time() + REFRESH_MARGIN
                and isinstance(state.get('access_token'), str)):
            return state['access_token']
        refresh = state.get('refresh_token') or auth['reddit_refresh_token']
        if refresh:
            form = {'grant_type': 'refresh_token', 'refresh_token': refresh}
        elif grant == 'installed_client':
            if 'device_id' not in state:
                state['device_id'] = secrets.token_hex(12)
                write_session(path, state)
            form = {'grant_type': 'https://oauth.reddit.com/grants/installed_client',
                    'device_id': state['device_id']}
        elif grant == 'client_credentials' and auth['reddit_client_secret']:
            form = {'grant_type': 'client_credentials'}
        else:
            raise ValueError('Configure a Reddit client secret, installed_client grant, or refresh token')
        credentials = b64encode(f"{client}:{auth['reddit_client_secret']}".encode()).decode()
        started = time.time()
        try:
            raw, _ = network.json(TOKEN_URL, 'reddit_oauth', headers={'Authorization': f'Basic {credentials}'}, form=form)
        except FetchError as exc:
            if exc.code == 401:
                raise FetchError('Reddit OAuth rejected the client credentials', code=401,
                                 block_class=BlockClass.LOGIN_WALL) from None
            raise
        if not isinstance(raw, dict) or not isinstance(raw.get('access_token'), str) or not raw['access_token']:
            raise FetchError('Reddit OAuth did not issue an access token', block_class=BlockClass.LOGIN_WALL)
        lifetime = raw.get('expires_in')
        if type(lifetime) is not int or lifetime <= 0:
            lifetime = 3600
        state.update(access_token=raw['access_token'], expires_at=started + lifetime)
        if refreshed := raw.get('refresh_token') or refresh:
            state['refresh_token'] = refreshed
        write_session(path, state)
        return state['access_token']


def reddit_token(settings, network):
    auth = settings['auth']
    fallback = auth['reddit_access_token']
    if auth['reddit_client_id']:
        try:
            return acquire(auth, network)
        except (FetchError, ValueError, OSError):
            if not fallback:
                raise
    return fallback
