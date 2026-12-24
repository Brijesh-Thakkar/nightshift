# Edge signature

The Worker in `apps/edge` signs every request it sends to `apps/api`. The API refuses anything without a valid signature (SEC-05). `/healthz` and `/health` are the only exceptions.

Both sides are tested against the same examples in `packages/core/testdata/edge_signature.json`. Change this page and that file first, then the code.

## Headers

| Header | Value |
|---|---|
| `X-Edge-Timestamp` | Unix time in whole seconds: digits only, no leading zero |
| `X-Edge-Signature` | 64 lowercase hex characters |

Each header must appear exactly once.

## Message

Five lines joined with `\n`, with none at the end:

```text
v1
<timestamp>
<METHOD>
<target>
<sha256 of the body, in lowercase hex>
```

- **Method:** upper case, such as `GET`.
- **Target:** the raw path, plus `?` and the raw query if there is one, exactly as sent. Never decode, re-encode or sort it. A decoded target would let `/a%2Fb` and `/a/b` share a signature.
- **Body:** the exact bytes. An empty body still has a hash.

A request target can't contain a line break, so the lines can't be confused.

## Signature

HMAC-SHA256 of the message, in lowercase hex. The key is 32 random bytes, configured as 64 hex characters. Decode it before use.

## What the API checks

1. Both headers are present once and well formed.
2. The timestamp is at most 60 seconds from the API's clock, in either direction.
3. The body is at most 64 KB (65,536 bytes).
4. The signature matches the current key, or the previous key during a rotation. The comparison takes constant time.

Every failure gives the same 401. Only the API log says which check failed.

## Rotating the key

1. Give the API the new key as current and the old key as previous.
2. Give the Worker the new key.
3. After at least 60 seconds, remove the previous key from the API.

## Known limit

A captured `GET` can be sent again until its timestamp is 60 seconds old. ADR 0004 explains why that is acceptable for reads. `POST /api/v1/runs` changes something, so it needs an idempotency key: the same request sent again returns the same run.

The current key also goes into the hash of a visitor's address (ADR 0012). After a rotation, everybody starts with a fresh hourly limit.
