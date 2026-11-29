# Discovery API Contract (VCHAT-05B / B3)

Endpoint: `GET /messaging/v1/react/contacts/discover/`
Auth: session login required (`@login_required`). Rate limit:
`UserDiscoveryThrottle` — scope `user_discovery`, default `30/minute`
(env `USER_DISCOVERY_RATE`).

## Request

| Param | Type | Default | Notes |
|-------|------|---------|-------|
| `q` | string | `''` | Case-insensitive substring match on `username`, `first_name`, `second_name`, `last_name`. Empty = browse discoverable users. |
| `page` | int | `1` | ≥1; invalid → 1. |
| `page_size` | int | `20` | 1–50; invalid → 20. |

## Response `200`

```json
{
  "results": [
    {
      "id": 42,
      "username": "amy_friend",
      "first_name": "Amy",
      "second_name": "",
      "last_name": "Friend",
      "profile_pic": "/media/avatars/...",
      "profile_pic_url": "/media/avatars/...",
      "is_online": false,
      "relationship": "friend",
      "has_conversation": true
    }
  ],
  "count": 137,
  "page": 1,
  "page_size": 20,
  "has_next": true,
  "next_page": 2
}
```

- `relationship`: `friend` (mutual follow) → `following` (requester follows
  candidate) → `contact` (existing direct conversation) → `user` (other
  discoverable account). Ranking uses the same order.
- `has_conversation`: true when a DIRECT conversation already exists with the
  requester — lets the client open chat instead of creating one.
- Minimal public fields only — no email, phone, or privacy internals.
- Ordering is stable: `rel_rank, username, id`.

## Privacy enforcement (server-side, `apply_user_discovery_exclusions`)

- Excludes: requester, deactivated accounts, bidirectional blocks, hidden
  authors, `AuthorPreference='none'`, `profile_privacy=PRIVATE`, and
  `FOLLOWERS`-only profiles the requester does not follow.
- `AUTHENTICATED` profiles are discoverable to any logged-in user;
  `PUBLIC` to all.

## Errors

- `429 {"error": "rate_limited", "detail": "Too many discovery requests."}`
- Anonymous → login redirect (302) / 401/403 depending on client.

## Boundary

Discovery **never** grants permission to start a conversation. Conversation
creation still flows through the existing authorized endpoint with its own
checks (blocks, restrictions, throttles). This endpoint is read-only search.
