# PROTEKNAS FESTIVAL 2026 — VMS API

Base URL (production): `http://172.22.100.90:9090/festival2026/api`

## Authentication

All `/api/visitors*` endpoints require header:

```
X-API-Key: proteknas-vms-2026
```

Configure via environment variable `VMS_API_KEY`.

Public exception: `POST /api/cari-member` (registration form lookup, no API key).

## Endpoints

### GET /api/visitors

Return all registered visitors.

**Response:** JSON array of visitor objects.

### GET /api/visitors/{id}

Return one visitor by ID.

**404:** `{"error": "Visitor not found"}`

### GET /api/visitors/{id}/photo

Return visitor selfie as binary image (JPEG/PNG).

**404:** `{"error": "Visitor not found"}` or `{"error": "Photo not found"}`

## Visitor object

| Field | Type | Description |
|-------|------|-------------|
| `id` | integer | Participant ID |
| `name` | string | Full name |
| `company` | string | Company / institution |
| `is_member` | boolean | `true` = Proteknas member |
| `registration_pass` | string | Event pass: `"1 hari"` or `"2 hari"` |
| `photo_url` | string | Absolute URL to selfie endpoint |

### registration_pass values

| Value | Meaning (VMS) |
|-------|----------------|
| `"1 hari"` | Single-day pass (28 Aug or 29 Aug only) |
| `"2 hari"` | Two-day pass (28–29 Aug) |

Derived from registration form **Kehadiran** choice:

- `28 Agustus 2026` → `"1 hari"`
- `29 Agustus 2026` → `"1 hari"`
- `28-29 Agustus 2026` (any variant) → `"2 hari"`

Legacy rows without the column are backfilled on startup (default `"2 hari"`).

## Example

```bash
curl -H "X-API-Key: proteknas-vms-2026" \
  http://172.22.100.90:9090/festival2026/api/visitors/10
```

```json
{
  "id": 10,
  "name": "Zaifaizal",
  "company": "CV. Inspira Mulia",
  "is_member": true,
  "registration_pass": "2 hari",
  "photo_url": "http://172.22.100.90:9090/festival2026/api/visitors/10/photo"
}
```
