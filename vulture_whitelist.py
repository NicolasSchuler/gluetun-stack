"""Vulture whitelist for stdlib/framework hooks and intentional facade re-exports.

Keep this file tiny and explicit. Every entry here must explain *why* static
call-graph analysis cannot see the caller.
"""

from __future__ import annotations

from typing import Any


# Stdlib urllib/socketserver/signal callback methods invoked by CPython internals.
def _whitelist_hooks(obj: Any) -> None:
    _ = obj.redirect_request
    _ = obj.handle
    _ = obj.process_request
    _ = obj.finish_request
    _ = obj.server_bind
    _ = obj.daemon_threads
    _ = obj.allow_reuse_address
    _ = obj.request_queue_size
    _ = obj.protocol_version
    _ = obj.log_message
