# Location sharing

A person can let the Biflok app on their phone report where they are. Nothing is stored
until they turn sharing on, and each use of the location is a separate opt-in:

| Switch | Who sees the location |
| --- | --- |
| `share_assistant` | The assistant, in a conversation with that person on a trusted, personal channel |
| `share_ha` | Home Assistant, as a `device_tracker` entity from the Biflok integration |
| `viewers` | The chosen household people, on the **Tracker** page in the app and the console |

Turning `sharing` off stops the phone and deletes the stored location. Biflok keeps only the
newest point for each person: no history. Admins get no extra view of anybody's location;
the routes below always act for the signed-in account's own person.

The reporting interval is a phone setting (1, 5, 15, 30 or 60 minutes); the phone reports
from a foreground service with a visible notification while sharing is on.

## Storage

Migration `0071_person_locations`:

- `person_location_settings(person_key PK → people ON DELETE CASCADE, sharing bool, share_assistant bool, share_ha bool, updated_at)`
- `person_location_shares(owner_key → people, viewer_key → people, created_at, PK (owner_key, viewer_key), CHECK owner_key <> viewer_key)`, both `ON DELETE CASCADE`
- `person_locations(person_key PK → people ON DELETE CASCADE, lat double precision, lon double precision, accuracy_m real, altitude_m real, speed_mps real, battery_pct smallint, recorded_at timestamptz, received_at timestamptz DEFAULT now())`

## Console and app API (`/admin/api/me`, session cookie)

All routes resolve the signed-in account's person; an account with no linked person gets
404 as the other `me` routes do. There is no `?person=` override for these routes.

`GET /admin/api/me/location`

```json
{
  "settings": {"sharing": false, "share_assistant": false, "share_ha": false, "viewers": ["ava"]},
  "last": null,
  "people": [{"key": "ava", "name": "Ava"}],
  "home": null
}
```

`last`, when present: `{"lat", "lon", "accuracy_m", "altitude_m", "speed_mps", "battery_pct", "recorded_at", "received_at"}`
(ISO 8601 times; the optional numbers may be null). `people` lists the other enabled people the
person may share with. `home` is `{"lat", "lon", "radius_m"}` from Home Assistant's `zone.home`
when Biflok can read it, else null.

`PUT /admin/api/me/location/settings` with `{"sharing", "share_assistant", "share_ha", "viewers"}`
(all required, `viewers` a list of person keys from `people`, at most 32, unknown keys → 422)
returns the same body as the GET. `sharing: false` deletes the stored point.

`POST /admin/api/me/location` with
`{"lat": -90..90, "lon": -180..180, "accuracy_m"?: 0..100000, "altitude_m"?, "speed_mps"?: >= 0, "battery_pct"?: 0..100, "recorded_at": ISO 8601}`
returns 202 `{"stored": true}`, or `{"stored": false}` when the point is older than the
stored one. `recorded_at` more than 5 minutes in the future → 422. Sharing off → 409
`{"detail": "Location sharing is off."}`.

`DELETE /admin/api/me/location` deletes the stored point (204).

`GET /admin/api/me/find`

```json
{
  "people": [
    {"key": "hugo", "name": "Hugo", "self": true, "lat": 48.85, "lon": 2.34, "accuracy_m": 12,
     "battery_pct": 81, "recorded_at": "2026-12-18T10:02:00Z", "at_home": true, "distance_home_m": 40}
  ],
  "home": {"lat": 48.85, "lon": 2.34, "radius_m": 100}
}
```

The person themself (when sharing and a point exists) first, then everyone who has sharing on,
has a point, and lists this person as a viewer, by name. `at_home` and `distance_home_m` are
null without `home`.

## Home Assistant API (`/v1`, conversation API key)

`GET /v1/locations`

```json
{"version": 1, "people": [{"key": "hugo", "name": "Hugo", "lat": 48.85, "lon": 2.34,
  "accuracy_m": 12, "altitude_m": null, "speed_mps": null, "battery_pct": 81,
  "recorded_at": "2026-12-18T10:02:00Z"}]}
```

Only people with `sharing` and `share_ha` on and a stored point. The integration polls it every
60 seconds and keeps one `device_tracker.biflok_<key>` (GPS source) per person it has seen;
a person who stops sharing becomes unavailable.

## Assistant

With `sharing` and `share_assistant` on, a conversation with that person on a trusted
(`verified` or `recognized`), non-shared channel carries one line in the `<person>` block: the
coordinates, accuracy, age, and "at home" or the distance from home when `home` is known.
Shared satellites and lower trust never get it.
