# Hive skin assets

Every PNG committed under `client/src/assets/hive/` is listed below with a source and a
licence, or explicitly as licence **unknown**. The inventory is checked in both directions
by `client/src/lib/hive/__tests__/hiveAssetInventory.test.ts`: a committed image no entry
covers fails, and an entry naming a path that is not committed fails.

## Procedural baseline

`scripts/hive/generate_sprites.py` — original placeholder sprites for all four skins.

## The Officeplace (`officeplace/`)

The LimeZu tileset crops this skin used to ship — the drawn floor, the five station icons,
the two artifact icons, the two event icons and the seventeen furniture props — and the
thirteen named cast likenesses were **deleted** by lg-hive-office-2786: the repository is
public and the crops were licensed non-commercial only. `lg-hive-floor-2922` rebuilds the
floor as a tile map and `blob-sprite-studio-227` regenerates the cast from canonical art;
until they land, agents draw as their role portraits and stations as plain markers.

| Asset | Source | License |
|-------|--------|---------|
| `agents/*.png` | Procedural portraits in `portraitArt.ts`, imported from [munder-difflin](https://github.com/chaitanyagiri/munder-difflin) via `scripts/hive/import_officeplace.sh` | MIT (munder-difflin source) |
| `floor-bg.png` | AI-generated (Gemini "Nano Banana") top-down render of the office | Generated for this project |
| `scenery.png` | A 544x352 bake (34x22 tiles at 16px) of munder-difflin's LimeZu tilesets — office-tileset.png, a5-office-floors-walls.png and interiors.png — composited by `scripts/hive/bake_office_scenery.py`. No longer drawn; `floor-bg.png` replaced it. | **Non-commercial only** — see LIMEZUASSETS-LICENSE.txt in munder-difflin |

`floor-bg.png` is the floor background. When it is present, the drawn floor-plan layer
(rooms and doorways in `HiveCssRooms`) is suppressed and only the NPC overlays render on
top. NPC coordinates in `layouts/officeplaceLayout.ts` are hand-aligned to the image.
Collision (`createOfficeplaceOpenWalkGrid`) is a set of room rectangles bridged by 1-tile
doorways, so agents route through doors rather than across walls; it was traced against the
image with a walkability overlay. The green **MDR** room and the foundation strip are
excluded — roaming agents never enter MDR. MDR holds the `testing` station and static
placeholder QA staff (`OFFICEPLACE_MDR_STAFF`).

The wall sign in `floor-bg.png` reads OFFICE / PLACE, after the skin's own name; the render
originally carried a near-legible parody of a television company name, repainted in place by
lg-hive-office-2786.

`scenery.png` is **the same art class as the 40 crops this ticket deleted**, not project art:
it is a bake of the identical non-commercial LimeZu tilesets, and the deleted desk, chair,
monitor, plant and vending sprites are visible in it tile for tile. Nothing draws it — the
app has rendered from `floor-bg.png` since it was added — but it is still committed to a
public repository under a licence that does not permit it, so it remains an open exposure
until **lg-hive-office-3518** removes it. That ticket is a licence removal, not file hygiene.

## The Runeplace (`runeplace/`)

| Asset | Source | License |
|-------|--------|---------|
| `floor.png`, `agents/*.png`, `stations/*.png`, `artifacts/*.png`, `events/*.png` | `scripts/hive/generate_sprites.py` procedural baseline, some regenerated with Gemini Nano Banana | Generated for this project |

## The Netplace (`netplace/`)

| Asset | Source | License |
|-------|--------|---------|
| `floor.png`, `agents/*.png`, `stations/*.png`, `artifacts/*.png`, `events/*.png` | `scripts/hive/generate_sprites.py` procedural baseline, some regenerated with Gemini Nano Banana | Generated for this project |

## The Starplace (`starplace/`)

| Asset | Source | License |
|-------|--------|---------|
| `floor.png`, `agents/*.png`, `stations/*.png`, `artifacts/*.png`, `events/*.png` | `scripts/hive/generate_sprites.py` procedural baseline, some regenerated with Gemini Nano Banana | Generated for this project |

## Third-party source sheets (`source/`)

| Asset | Source | License |
|-------|--------|---------|
| `warcraft_sheet.png` | **Unknown** — a third-party spritesheet with no recorded provenance (1024x558, JPEG data under a .png extension). Referenced by nothing in the tree. | **Unknown** |

`warcraft_sheet.png` has no source and no licence on record, so it is listed as unknown
rather than as licensed. Deleting it is lg-hive-office-3518.
