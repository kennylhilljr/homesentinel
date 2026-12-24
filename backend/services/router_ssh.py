"""SSH to the Chester router, only when its host key is already pinned.

The router's root password travels over this connection, so an unknown or
changed host key ends the attempt before anything is sent. The pin lives in a
dedicated known_hosts file written by scripts/setup-chester-ssh-key.sh.
"""

import logging
import os
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

# Dedicated key for this integration, so revoking it does not affect any other
# SSH access. Override with CHESTER_SSH_KEY.
DEFAULT_KEY_PATH = "~/.ssh/homesentinel_chester"
# Separate known_hosts so a router firmware reflash that rotates the host key
# does not require touching the user's main ~/.ssh/known_hosts.
DEFAULT_KNOWN_HOSTS = "~/.ssh/homesentinel_known_hosts"

SETUP_HINT = "run ./scripts/setup-chester-ssh-key.sh to install the key on Chester"


def settings(host: str, password: str) -> Dict[str, Any]:
    """Connection settings from CHESTER_SSH_*, with the given host and password as defaults."""
    return {
        "host": os.getenv("CHESTER_SSH_HOST", host),
        "port": int(os.getenv("CHESTER_SSH_PORT", "22")),
        "username": os.getenv(
            "CHESTER_SSH_USERNAME", "root"
        ),  # SSH always uses root, not admin
        "password": os.getenv("CHESTER_SSH_PASSWORD", password),
        "key_path": os.path.expanduser(os.getenv("CHESTER_SSH_KEY", DEFAULT_KEY_PATH)),
        "key_passphrase": os.getenv("CHESTER_SSH_KEY_PASSPHRASE") or None,
        "known_hosts": os.path.expanduser(
            os.getenv("CHESTER_SSH_KNOWN_HOSTS", DEFAULT_KNOWN_HOSTS)
        ),
    }


def connect(creds: Dict[str, Any], timeout: float) -> Tuple[Any, str]:
    """Open a connection to the pinned router, key first and password second.

    Returns (client, auth_method). Raises paramiko or socket exceptions.
    """
    import paramiko

    class RequirePinned(paramiko.MissingHostKeyPolicy):
        def missing_host_key(self, client, hostname, key):
            raise paramiko.SSHException(
                f"No pinned host key for {hostname} in {creds['known_hosts']} "
                "(setting CHESTER_SSH_KNOWN_HOSTS), so nothing was sent. To pin it, "
                "run ./scripts/setup-chester-ssh-key.sh"
            )

    client = paramiko.SSHClient()
    if os.path.exists(creds["known_hosts"]):
        # paramiko raises BadHostKeyException if the router's key differs.
        client.load_host_keys(creds["known_hosts"])
    client.set_missing_host_key_policy(RequirePinned())

    common = {
        "hostname": creds["host"],
        "port": creds["port"],
        "username": creds["username"],
        "timeout": timeout,
        "banner_timeout": timeout,
        "auth_timeout": timeout,
        # Only use the key we were explicitly given; never sweep in the
        # user's default keys or agent identities.
        "allow_agent": False,
        "look_for_keys": False,
    }

    try:
        return client, _authenticate(client, creds, common)
    except BaseException:
        client.close()
        raise


def _authenticate(client: Any, creds: Dict[str, Any], common: Dict[str, Any]) -> str:
    import paramiko

    key_path = creds["key_path"]
    key_error: Optional[str] = None
    if os.path.exists(key_path):
        try:
            client.connect(
                key_filename=key_path, passphrase=creds["key_passphrase"], **common
            )
            logger.info(f"Chester SSH authenticated with key {key_path}")
            return "key"
        except paramiko.BadHostKeyException:
            raise
        except (paramiko.AuthenticationException, paramiko.SSHException) as e:
            # Key rejected by the router, or unreadable/encrypted locally. An
            # unpinned host is refused again by the password attempt.
            key_error = str(e) or e.__class__.__name__
            logger.warning(f"Chester key auth failed ({key_error}); trying password")
    else:
        key_error = f"no key at {key_path}"
        logger.warning(f"Chester SSH key not found at {key_path}; using password auth")

    if creds["password"]:
        client.connect(password=creds["password"], **common)
        logger.warning(f"Chester SSH using password auth ({key_error}), {SETUP_HINT}")
        return "password"

    raise paramiko.AuthenticationException(
        f"{key_error} and no password configured, {SETUP_HINT}"
    )
