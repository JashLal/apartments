# Apartment dashboard

A Dockerized apartment dashboard backed by MySQL. The scraper's 27-column CSV format is used for bulk imports; workflow statuses and listing reads no longer depend on a CSV file.

## Run MySQL and the dashboard

```bash
docker-compose up -d --build
```

Open **http://localhost:8000**. Both the web port and MySQL port are bound to localhost only. The dashboard waits for MySQL's health check before starting. To use another web port:

```bash
PORT=8080 docker-compose up -d --build
```

Then open `http://localhost:8080`. If your Docker installation uses the Compose plugin, replace `docker-compose` with `docker compose`.

MySQL data is stored in the `mysql-data` named volume. `docker-compose down` preserves it; `docker-compose down -v` deletes the database data.

### Seed MySQL through the bulk API

After the containers are healthy, import the existing file with a raw CSV request:

```bash
curl --fail \
  -H 'Content-Type: text/csv; charset=utf-8' \
  --data-binary @resources/apartments.csv \
  http://127.0.0.1:8000/api/listings/bulk
```

The import is transactional and upserts by `Posting ID`. Every scraper-managed field is updated for existing IDs, new IDs are inserted, and database rows absent from the CSV are not deleted. All 27 scraper columns are required, but column order does not matter. Workflow `Status` is owned by the dashboard: imports preserve it for existing rows and initialize it to `pending` for new rows. For backwards compatibility, legacy `Interested` and `Status` columns are accepted but ignored. Empty CSVs, duplicate posting IDs, unknown columns, and malformed rows are rejected without changing the database. The request body limit is 25 MiB.

Example response:

```json
{
  "ok": true,
  "imported": 194,
  "inserted": 194,
  "updated": 0,
  "count": 194,
  "lastModified": "2026-12-26T22:00:00+00:00"
}
```

Re-run the same command after the scraper produces a new CSV to insert new listings and apply the scraper's updates to old listings without changing workflow statuses.

## Features

- Sort by date added, availability date, or square footage, in either direction.
- Filter by one or more workflow statuses, tier, neighborhood, base rent, and total monthly rent. A text search is also included.
- See color-coded status pills: pending (grey), interested (green), in progress (yellow), and unavailable or uninterested (red).
- Choose Interested or Uninterested while a listing is pending, interested, or uninterested. In-progress and unavailable listings lock the dropdown.
- See a compact listing table; select a row or its title to see every imported field, including address and pricing.
- Open the original Craigslist listing in a new tab.
- Draft decisions for multiple listings, then click **Submit decisions** to save them in one MySQL transaction.
- Refresh from MySQL after running a bulk import. Unsaved drafts are protected by a confirmation prompt.

Availability dates are displayed exactly as imported. For sorting, common formats such as `now`, `12/21/26`, `12/23`, `dec 29`, and `January 9, 2027` are normalized. Missing or unrecognized dates always appear at the end.

## Configuration

Compose uses these local-development defaults:

| Setting | Default |
| --- | --- |
| `MYSQL_DATABASE` | `apartments` |
| `MYSQL_USER` | `apartments` |
| `MYSQL_PASSWORD` | `apartments` |
| `MYSQL_ROOT_PASSWORD` | `apartments-root` |
| `MYSQL_PORT` (host) | `3306` |
| `PORT` (dashboard host) | `8000` |

Set passwords through a local `.env` file for any non-local deployment. The MySQL container exposes `127.0.0.1:3306` by default for local administration; remove its `ports` section if only the dashboard should have network access.

## Run the dashboard without Docker

Python 3.8+ and a reachable MySQL 8 server are required.

```bash
python3 -m pip install -r requirements.txt
python3 app.py
```

Start only MySQL with `docker-compose up -d mysql` to use the default local connection settings. `MYSQL_HOST`, `MYSQL_PORT`, `MYSQL_DATABASE`, `MYSQL_USER`, `MYSQL_PASSWORD`, `PORT`, and `HOST` can override the defaults. The app creates the `listings` table if it does not exist.

## Tests

```bash
python3 -m unittest discover -s tests -v
node --check static/app.js
```

The unit tests cover CSV validation and HTTP behavior with an in-memory store. The Docker seed workflow and API queries exercise the actual MySQL store.

## API

- `GET /api/listings` — current MySQL rows and saved interested IDs.
- `POST /api/status` — atomically set `interested` or `uninterested` when the current status is pending, interested, or uninterested. Requests for in-progress or unavailable listings are rejected without applying any changes. Example:

  ```json
  {
    "changes": [
      {"postingId": "8021233785", "status": "interested"},
      {"postingId": "8021075787", "status": "uninterested"}
    ]
  }
  ```

- `POST /api/interested` — legacy boolean adapter for `/api/status`; `true` maps to interested and `false` to uninterested.
- `POST /api/listings/bulk` — transactionally insert or update listings from a raw `text/csv` or `application/csv` request body without changing workflow statuses.
- `GET /api/health` — checks both the web process and its MySQL connection.
