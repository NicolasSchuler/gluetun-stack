# Local secrets

Gluetun reads the `PrivateKey` from your Proton WireGuard configuration
through `secrets/wireguard_private_key`. Keep only the key value in this file.
Startup requires mode `700` on the folder and `600` on the file. When set via
`gluetun-stack init`, `gluetun-stack qbt-password`, or `Gluetun Stack.app`,
the optional `secrets/qbt_webui_password` file (also mode `600`) lets the
native Transfer HUD authenticate against `127.0.0.1:8080` without Keychain
prompts across ad-hoc app updates.

[Install your first key](../docs/getting-started.md#add-your-proton-wireguard-key) · [Replace an existing key](../docs/maintenance.md#replace-the-wireguard-key)

Git ignores local keys. Never print, commit or share the key or its original
configuration file.
