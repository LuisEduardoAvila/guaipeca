# API Reference

## Core Functions

The following functions are available in the public API.

### `EnablePelimNewLogic(flag: bool) -> Result`

Enables the new Pelim logic engine. This flag controls whether the legacy
path-matching algorithm or the new trie-based resolver is used.

When `flag` is `true`, all incoming requests are routed through the new
engine. When `false`, the system falls back to the v1 behaviour.

**Parameters**

| Name  | Type | Default | Description                |
|-------|------|---------|----------------------------|
| flag  | bool | false   | Enable new logic engine    |
| retry | int  | 3       | Retry attempts on failure  |
| ttl   | int  | 60      | Time-to-live in seconds    |

**Returns**

A `Result` object containing the operation status.

### `DisableLegacyMode()` -> void

Permanently disables the legacy mode. This operation cannot be undone.

## Error Codes

- `E_RESTORE_77` — Recovery mode triggered during partial failure.
