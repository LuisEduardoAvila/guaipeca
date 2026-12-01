# Configuration Guide

## Server Parameters

The server behaviour is controlled by the following parameters.

### Connection Table

| Parameter    | Type   | Default | Limits        | Description           |
|--------------|--------|---------|---------------|-----------------------|
| host         | string | 0.0.0.0 | 1-255 chars   | Bind address          |
| port         | int    | 8080    | 1024-65535    | Listen port           |
| workers      | int    | 4       | 1-32          | Worker thread count   |
| timeout      | int    | 30      | 5-300         | Request timeout (s)   |
| max_body     | int    | 1048576 | 4096-10485760 | Max request body (B)  |
| keepalive    | bool   | true    | —             | HTTP keep-alive       |

### Field Types

Supported configuration field types:

- `string` — UTF-8 text, maximum 4096 characters.
- `int` — Signed 32-bit integer.
- `bool` — Boolean (`true` or `false`).
- `float` — Double-precision floating point.
- `enum` — One of a fixed set of allowed values.
- `list` — Ordered collection of strings.

### Limits

The following hard limits apply regardless of configuration:

- Maximum 1024 concurrent connections.
- Maximum 100MB memory per worker.
- Maximum 10MB upload size.
