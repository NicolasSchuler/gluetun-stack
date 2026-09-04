# Local secrets

Create `wireguard_private_key` in this directory with only the `PrivateKey` value from a Proton-generated WireGuard configuration.

For the default port-forwarding mode, enable **NAT-PMP (Port Forwarding)**
when generating that configuration. The other supported modes do not request
a forwarded port. Protect the local files with:

```sh
chmod 700 secrets
chmod 600 secrets/wireguard_private_key
```

The secret itself is ignored by Git. Do not commit, print, or share it.

See [docs/getting-started.md](../docs/getting-started.md#3-add-the-proton-wireguard-key)
for the full setup.
