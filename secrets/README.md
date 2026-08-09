# Local secrets

Create `wireguard_private_key` in this directory with only the `PrivateKey` value from a Proton-generated WireGuard configuration.

When generating that configuration, enable **NAT-PMP (Port Forwarding)**. Protect the local files with:

```sh
chmod 700 secrets
chmod 600 secrets/wireguard_private_key
```

The secret itself is ignored by Git. Do not commit, print, or share it.
