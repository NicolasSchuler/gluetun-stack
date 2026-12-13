# Local secrets

Gluetun reads the `PrivateKey` from your Proton WireGuard configuration
through `secrets/wireguard_private_key`. Keep only the key value in this file.
Startup requires mode `700` on the folder and `600` on the file.

[Install your first key](../docs/getting-started.md#add-your-proton-wireguard-key) · [Replace an existing key](../docs/maintenance.md#replace-the-wireguard-key)

Git ignores local keys. Never print, commit or share the key or its original
configuration file.
