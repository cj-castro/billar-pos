"""Public keys that may sign licenses (base64 raw 32-byte Ed25519 public keys).

This is the owner's public key; the matching private key never leaves the
owner's Mac (~/.billar-license/private.pem). Never put a private key here.

To rotate the key: add the new public key to this list first and release it,
re-issue every bar's code with the new private key, then remove the old key
in a later release.
"""
PUBLIC_KEYS: list[str] = ['cw9gKCZZiBSAhpod22Oehm7SYQyZe9GwEMD80LrAtxg=']
