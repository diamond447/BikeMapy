# Architecture

BikeMapy is a Django modular monolith with a separate React frontend. Django
apps live in `backend/apps/`:

| App | Responsibility |
| --- | --- |
| `catalogue` | Routes, sources, immutable versions, deduplication, spatial products, moderation |
| `ingestion` | BikeForum crawler and GPX import |
| `api` | Public read-only REST API |
| `reports` | Anonymous route reports |
| `analytics` | Three aggregate product counters |
| `accounts` | Owner login (GitHub OAuth) |

## Catalogue model

A `Route` is the stable public identity (UUID plus a readable slug). Each
`RouteSource` is one Mapy.com link found in a forum post and belongs to one
route. Every import of a source creates an immutable `RouteVersion` with the
normalized geometry, distance, elevation and a 500-point elevation profile. A
route is public only when it is `published` and has a `current_approved_version`.

Moderation actions run in transactions and append a `ModerationDecision`
with the actor, reason and before/after state. Source URLs and versions are
never rewritten: a merge records a provenance alias, and a soft removal adds
a denylist entry so the source is not re-imported.

## Ingestion

The crawler fetches public BikeForum pages through Celery, pacing requests,
honouring `robots.txt`, and resuming from leased work items and checkpoints
stored in PostgreSQL. BikeForum has moved part of its threads to mtbiker.cz and
redirects to them; the crawler follows those redirects (mtbiker.cz is a
configured origin with its own `robots.txt` and a 5-second interval,
`BIKEFORUM_HOST_RATE_LIMITS`), walks every page of a moved thread, and does not
crawl the rest of mtbiker.cz. Mapy links are read from links on any Mapy host
the GPX import accepts (`mapy.cz`, `mapy.com`, `www.` and language subdomains),
from mtbiker.cz's `/external-click/` wrapper without fetching it, and from
links written as plain text. A `429` waits for `Retry-After`. Only the configured origins are fetched, every redirect
and DNS answer is checked for private addresses, and responses are size
capped. Raw HTML is cached for 24 hours for conditional requests.

GPX files are fetched from Mapy.com through `mapy-gpx-exporter` behind an
adapter, parsed with `defusedxml`, and bounded in size and point count.
Sources found by the crawler are queued for import right away, and imported
GPX files can be downloaded from the route detail.

## Duplicates and variants

Valid versions are compared on a distance-resampled polyline in both
directions, and loops across every start offset, so point density, direction
and loop start do not matter. A bounded candidate scan (PostGIS envelope and
length pre-filters, keyset paging) keeps the comparison cheap without
dropping late matches. Only a route's current approved version takes part; an
unreviewed route uses its valid historical versions.

Default thresholds (`ROUTE_*` settings):

- **Duplicate:** at most 10 % length difference, 25 m mean and 100 m maximum
  alignment distance. The duplicate route is quarantined and its payload is
  removed after 7 days, so a restore until then keeps the GPX; its source,
  evidence and audit trail remain. On import its posts are
  shown under the public route it repeats (`merge_imported_duplicate`); it waits
  for a decision when that route is not public or goes the other way. "Keep both"
  in the administration undoes the merge, except for the removed payload, and
  `merge_waiting_duplicates` handles duplicates imported before this was automatic.
- **Variant:** any other pair with a score of at least 0.55. Variants stay
  separate public routes and are linked to each other.

The score combines `exp(-mean_distance / (4 × 30 m GPS tolerance))` with the
length similarity.

## Map browsing

Two derived products are rebuilt from the approved versions:

- `RouteBrowseGeometry`: one simplified line per zoom in
  `SPATIAL_BROWSE_ZOOMS` (default `6,8,10,12,14`), simplified to half a
  Web Mercator pixel. A viewport reads the closest stored zoom at or below
  its own.
- `RouteHeatmapCell`: a tile grid with the number of distinct routes per cell,
  served below `SPATIAL_ROUTE_LINES_MIN_ZOOM` (default 0, so not at all), at
  most up to the highest `SPATIAL_HEATMAP_ZOOMS` value (default 8).

From `SPATIAL_ROUTE_LINES_MIN_ZOOM` on, at every zoom by default, a viewport
answers with route lines: with about a thousand routes the whole country fits in
one response, and the frontend draws them as solid lines, widest with the whole
country in view. Below the lowest browse zoom the
zoom-6 line stands in. Raise the setting to bring the heatmap back for far-out
views if the catalogue grows past the route limit of one response.

Viewport responses are bounded (2,000 routes, 10,000 cells, 90° span), cached
for 60 seconds with epoch-based invalidation, and sent with
`Cache-Control: public, max-age=60` and an `ETag`. The frontend snaps
viewports to the tile grid so nearby positions share a URL. The list and
thread groups are cached and sent the same way; a route's detail and geometry
carry the same headers but are rendered every time, because their reviews,
descriptions and variants change without advancing an epoch. After a bulk
import, run `manage.py rebuild_spatial_products`; it also refreshes the
planner statistics.

### Route snapshot

The map's route lines also come as a static file, so that panning the map
sends no API requests. `manage.py build_route_snapshot` (Celery beat every five
minutes; `deploy/build-route-snapshot.sh` in lean mode) writes vector tiles of
every public route, zooms 0–14, into one PMTiles file. Each zoom uses the same
stored browse line as the viewport API. The command first compares a
fingerprint of the public routes, their approved versions and the times their
lines were generated, and does nothing when nothing changed. A full build of
about 1,900 routes takes about 35 seconds and makes an 11 MB file; a view of the
whole country at zoom 8 loads about 150 KB of tiles, against 430 KB (brotli)
from the viewport API.

`ROUTE_SNAPSHOT_DIR` (the `route_snapshot` volume, `/app/snapshot`) holds
`current.json` and version directories `v/<hash>/` that never change, with
`routes.pmtiles` and `ids.json`. A tile feature has no properties except
distance `d` and ascent `a` in metres; its id is its route's place in
`ids.json`, counted from 1. Nginx serves the directory at `/snapshot/`:
`current.json` for 60 seconds, version files for a day (so a removed route
leaves caches within the removal policy's 24 hours), with Range requests and
`Access-Control-Allow-Origin: *`. The three newest versions stay on disk for
pages that loaded an older `current.json`; a page that asks for a pruned one
falls back to the viewport API.

The tiles take the same stored lines as the viewport API: the closest browse
zoom at or below the tile's zoom, else the version's full line (the API
leaves out a route without browse lines). MapLibre draws a fractional zoom from
the tiles below it, so between x.5 and x+1 the snapshot can draw a coarser line
than the API, which rounds the zoom. A line shorter than a pixel drops out of a
tile, so very short routes (under 400 m at zoom 7, mostly two-point tracks)
are missing at low zooms, where the API draws a dot; the default 5 km minimum
hides them anyway. `SPATIAL_ROUTE_LINES_MIN_ZOOM` does not apply: the snapshot
has lines at every zoom.

### Static catalogue

The site can also run without the public API. `manage.py export_static_catalogue
<directory>` writes the whole public catalogue as files: `index/<hash>.json` with
every route's list fields and a coarse line, `r/<id>.<hash>.json` with a route's
detail and full geometry, the approved GPX files, the route snapshot in `snapshot/`,
`pages.json` with the name of every route, and `current.json`, which names the index.
A rebuild writes only what changed and deletes what no public route needs. About 1,900 routes take 8 seconds and make an index of 250 KB (brotli).

A frontend built with `VITE_STATIC_CATALOGUE_URL` answers its API requests from
that index (`src/api/staticCatalogue.ts`) and reads the route snapshot from
`snapshot/` next to it. A Pages Function makes the HTML page of a route
(`/trasa/<thread>/<id>`, `functions/catalogue.ts`) from its file in the bucket, and
another the sitemap from `pages.json`, so publishing needs no build of the site. Search
ignores diacritics, unlike the API's. The product event counters need a server and
are off in this mode.

Route reports go to a Pages Function of the site at the API's own path
(`functions/api/v1/routes/[id]/reports.ts`). It checks Turnstile and puts the report
into a private R2 bucket; `deploy/collect-reports.sh` moves the reports from there into
the review queue of the administration (`manage.py import_reports`). The database
machine only makes outgoing connections, and the function can read neither the
catalogue nor the reports of others.

The frontend loads `current.json` and `ids.json`, checks `current.json` again
every ten minutes (new ids only for a new version), and draws the routes
from the tiles while the filters are empty or only set distance and ascent
ranges. It applies those ranges itself, and like the API it leaves out routes
without a value. Search, author, year, category or an open thread switch the map
back to the viewport API, and so does any failure of the snapshot: a missing
pointer, a bad path or a tile that fails to load. The list and the thread
groups always come from the API. The map waits up to 1.5 seconds for the
snapshot before it asks the API, and keeps the lines it has until the new ones
are drawn, in both directions. `VITE_ROUTE_SNAPSHOT=false` keeps the map on the
API.

## Town search

Typing a town in the search field offers "<town> and surroundings", which moves
the map there and clears the text; Enter does it for a whole name. The towns are
`frontend/src/discovery/places.csv`, about 7,800 around Czechia and Slovakia,
a cut of GeoNames (CC BY 4.0) with the Czech names of the big cities. The page loads the list with the first use of the field and looks towns up itself.

## Administration and reports

`/admin/` is limited to the GitHub accounts whose numeric IDs are listed in
`GITHUB_OWNER_IDS`. The owner reviews routes, metadata, duplicate decisions,
source removals and reports there. The `Reviewed` badge means only that the
latest review confirmed technical validity, source context and content
suitability.

Anonymous reports (`POST /api/v1/routes/<id>/reports/`) need a Turnstile
token and are rate limited per HMAC-derived client identifier (3 per hour, 10
per day); raw IP addresses are not stored. Reports never change a route on
their own. Contact e-mail is removed 90 days after a report is closed and
report details are anonymized after a year.
