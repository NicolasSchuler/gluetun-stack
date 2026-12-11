# Local secrets

This folder holds one file, `wireguard_private_key`, with only the `PrivateKey` value from your Proton WireGuard configuration. The start checks that the folder has mode 700 and the file mode 600.

Git ignores the key file. Never commit, print or share it.

To create it, follow [Add your Proton WireGuard key](../docs/getting-started.md#add-your-proton-wireguard-key).
