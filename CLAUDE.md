# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

`AGENTS.md` holds the style, commit/PR, and security conventions, and
`README.md`/`FACES.md` are the user-facing CLI guides. Read them before changing
CLI flags or face behavior. This file covers commands and the architecture you
would otherwise have to piece together from several modules.

## Commands

```bash
uv sync                                   # core + dev deps (add --extra faces / --extra figures)
uv run pytest                             # full suite
uv run pytest tests/unit                  # fast unit tests
uv run pytest tests/unit/test_where_parity.py::test_sql_matches_inmemory   # one test
uv run pytest -m "not exiftool and not faces"   # skip tests that need ExifTool / the faces extra
uv run pytest -m exiftool                 # ExifTool integration (needs exiftool on PATH)
uv run ruff check <files>
uv run black <files>
uv run smart-gallery <command> --help
```

The repository as a whole is not currently Ruff/Black clean. Format and lint
the files you touch instead of reformatting the whole tree in an unrelated
change.

Standalone helpers in `custom/` are not part of the package. Run them directly,
for example `uv run custom/timelapse.py ...` or `./custom/import_canon.ps1`.

## Architecture

### The catalog is the product

Each managed "drive root" (any directory; `E:/` in practice) owns one SQLite
catalog at `<root>/.smart_gallery/gallery.db`. Commands take a drive, any path
on it, or a direct `.db` path, and `config.resolve_db_path` normalizes them.
`media_items.relpath` is a POSIX path relative to the root, unique, and
`COLLATE NOCASE`. The root is derived from where the DB file lives
(`config.drive_root_of`) instead of being stored, so a catalog survives being
remounted under another drive letter. Change detection uses `size_bytes` +
`mtime_ns` only.

All DB access goes through `db/repository.py:GalleryRepository`. Use it as a
context manager via `open(target, read_only=..., create=...)` or `create(...)`.
`_connect` enables `PRAGMA foreign_keys=ON`. Face cleanup depends on that
setting through FK cascades.

### Lock-step contracts enforced by tests

Several definitions exist in two places on purpose, and tests fail if they
drift apart:

- **Media schema.** The `models.MediaItem` fields and `models.DB_COLUMNS` must
  match `CREATE_MEDIA_ITEMS` in `db/schema.py`, in the same order
  (`tests/unit/test_models.py`). To add a media column, update the dataclass,
  `DB_COLUMNS`, the `CREATE TABLE`, and a `migrate()` step. If the value comes
  from EXIF, also update the mapping in `MediaItem.from_exiftool` and the
  ExifTool tag lists in `analysis/extract.py`.
- **Face schema.** `FACE_COLUMNS`/`PERSON_COLUMNS` in `models.py` must match
  `CREATE_FACES`/`CREATE_PERSONS` (`tests/unit/test_faces.py`).
- **Filter parity.** `organize/filters.py:matches()` (the in-memory predicate)
  and `db/where.py:build_where()` (the SQL compiler) must select the same rows
  (`tests/unit/test_where_parity.py`). Any new `FilterOptions` field must be
  implemented in both places and added to the parity `QUERIES`. It also needs
  an entry in `is_query_empty`, in `cli._filter_parser`, and in
  `cli.build_filter_query`. The exceptions are `people`/`person_ids`. They are
  SQL-only (they join `faces`/`persons`) and are deliberately absent from
  `matches()`.
- **Schema versioning.** `config.SCHEMA_VERSION` is the target version.
  `db/schema.py:migrate()` runs on every **read-write** open, so it must stay
  idempotent; add an `if current < N:` block for each new version. Read-only
  opens (export, report, people, compare, dashboard) never migrate.
- **Mirror schema (added in v7).** `mirror_peers`,
  `mirror_baseline` and `mirror_offloaded` (`db/schema.py`, accessed through
  `db/mirror_store.py`) are keyed by relpath and deliberately have **no FK to
  `media_items`**: baseline rows must outlive a deleted media row (that is how
  "deleted on E" is recognised) and offloaded rows describe files absent from
  disk. Read-only opens can meet a catalog without them, so readers tolerate a
  missing table.
- **Stored rotation (v9, `SCHEMA_VERSION = 9`).** `media_items.orientation`
  is an EXIF value 1-8; NULL means "not read yet", a read with no tag stores 1,
  and video Rotation 0/90/180/270 maps to 1/6/3/8
  (`models.orientation_from_exif`). `models.display_size` swaps width and
  height for 5-8, and the grid sizes tiles from it. `sync` backfills NULLs for
  present, non-offloaded image/video rows that this run did not re-analyse:
  `analysis/extract.py:read_orientations` (rotation-only ExifTool profile,
  `-fast`), progress step "Reading rotation", written by
  `repo.set_orientations` (only that column, committed per batch), counted in
  `SyncReport.rotation_read` (skipped with one warning when ExifTool is
  missing, retried next sync) and `--dry-run`. Mirror preview and free-up fill D rows with
  NULL orientation from E (`services/mirror.py:fill_mirror_orientation`) after
  E's sync and before D's, so D's sync reads nothing, only
  when the baseline proves both files are the same bytes. Read-only opens can
  meet an unmigrated catalog: `GalleryRepository.media_select_list()` selects
  NULL for columns it lacks and `MediaItem.from_row` tolerates missing keys.

### Mirror sync (`mirror/`, `services/mirror.py`)

A working catalog (E) pairs with mirror catalogs (D); sync is E -> D only.
`mirror/` holds the pure parts: `types`, `hashing` (blake2b-160), `plan` (the
planner), `faces` (face transfer, face guard), `peers` (find a peer by
`db_uuid`, `choose_mirror`) and `fileops` (per-drive trash under
`.smart_gallery/trash/<stamp>/`, 30-day purge). `services/mirror.py` does
pairing, preview (`plan_mirror_sync`), apply and `MirrorSyncReport`; `free-up`
and `bring-back` live there too, and `import_media` copies to mirrors unless
`--no-mirror`.

- **Planner rule.** "Changed" is decided per drive: size or mtime differs from
  that drive's own snapshot in `mirror_baseline` (cross-drive mtimes are
  unreliable on exFAT/DST). Cross-drive equality is size+mtime, or size+hash
  when they differ. Hashes are computed only when needed (the plan service
  hashes the candidates up front as one counted step). A file deleted on E
  but edited on D is asked about (`changed_on_mirror`), never trashed.
- **Hashes describe the bytes they read.** A row copied to the other drive
  (apply, keep-on-mirror, import, bring back) gets `content_hash = None`, and
  free-up re-hashes both copies from disk (`ensure_hashes(force=True)`)
  before deleting anything.
- **Offloaded rows.** Files freed up from E keep their `media_items` row (and
  faces); `sync_drive` keeps an offloaded row whose file is missing and clears
  the flag only when a file returns with the row's size **and** mtime (a copy
  of the original keeps both); any other file at that path leaves the row and
  flag untouched. The planner excludes them from deletes.
  Free-up flags each file (committed) *before* deleting it, so a kill can
  never leave D's only copy looking deleted on E. A file at a freed-up path
  whose size or mtime differs from the row is listed as `offloaded_conflict`
  (no action). Offloaded images are not face-scan candidates.
- **Safeguards.** Refuse on a missing root, `db_uuid` mismatch or empty walk;
  `--confirm-large-delete` above 5% trashed. `sync-mirror --expect-plan` and
  `free-up --expect-plan` take a `--plan-out` preview and do nothing beyond
  it (sync refuses outright; free-up skips files not listed).

### Why face data is never stored on `media_items`

The media upsert (`ON CONFLICT(relpath) DO UPDATE`) rewrites every media column
on each sync or import. Faces, persons, and scan bookkeeping are therefore kept
in separate tables (`faces`, `persons`, `face_scan_state`) keyed by
`media_items.id`:

- Deleting a media row cascades to its faces.
- Deleting a person sets `faces.person_id` to NULL.
- `sync` calls `invalidate_faces_by_relpath` for files whose size or mtime
  changed.

Keep new derived or ML data out of `media_items` for the same reason.

### Data flow per command

`cli.py` is a thin argparse layer. `_HANDLERS` maps each command name, aliases
included (`convert-cr3`→`convert-raw`, `tui`→`ui`), to a `_handle_*` function.
The handler opens a repository and calls a service from `services/`; those are
re-exported in `services/__init__.py`. Each service returns a `*Report`
dataclass. `main()` turns `FileNotFoundError`, `FileExistsError`, and
`ValueError` into a logged error and exit code 1.

Progress and logging:
- **Progress events.** Long-running services take a
  `progress_callback(ProgressEvent)` (`progress.py`). Each event carries a
  named step (Finding files / Reading metadata / Copying files / Scanning
  faces), `done`/`total`, and, for copy steps, copied/skipped/failed outcomes.
- **Where the events go.** `cli` picks a reporter with
  `progress_reporter()`. In a plain terminal that's a tqdm bar with counts.
  When the TUI runs a command it sets `SG_PROGRESS=json`, so events are
  written as `@sg-progress {...}` lines on stdout, and the TUI turns them
  into its progress panel (`tui_progress.py`).
- **Log levels.** `cli._configure_logging` logs INFO and above to the
  terminal. For the long-running commands in `DETAIL_LOG_COMMANDS`, it also
  writes everything (including per-file DEBUG lines such as "Copied: …") to
  `./logs/<command>-<timestamp>.log`.

- **Metadata extraction** (`analysis/extract.py:analyze_paths`) runs ExifTool in
  batch JSON mode (`-n`) across a thread pool. Batch size and worker count
  scale with file count and can be tuned with `SG_EXIFTOOL_MAX_WORKERS` /
  `SG_EXIFTOOL_BATCH_SIZE`. Non-media files are recorded from `stat` only.
  Passing `drive_root` anchors items (sets `relpath`) for files already on the
  drive.
- **init / sync** walk with `config.iter_files`, which skips `IGNORE_DIRS`,
  including the `.smart_gallery` folder itself. `sync` diffs a stat-only walk
  against `repo.index_for_sync()` and runs ExifTool only on added or changed
  files. It applies deletes and upserts in one transaction (`apply_sync`).
- **import** analyzes the *source* files with no `drive_root`, filters them in
  memory with `matches()` because they aren't in the DB yet, and places them
  with `organize/organize.py:organize_items`. That step only copies, never
  moves. `MediaItem.relocate` re-anchors each item to its destination before
  the insert.
- **export / report / dashboard** filter in SQL via `build_where` on a
  read-only repository and never re-analyze files. Export reuses the same
  placement helpers (`target_dir_for`, `_unique_destination`) or mirrors
  relpaths.
- **dashboard** runs `streamlit run dashboard/app.py` as a subprocess, passing
  the DB path in the `SG_DB_PATH` environment variable.
- **ui** (`tui.py`, Textual) runs commands as `python -m smart_gallery.cli ...`
  subprocesses. Its forms are generated from `cli.build_parser()` by
  `forms.py` (shared with the desktop app):
  - each argparse argument group becomes a form section
  - each option's `help=` text becomes its on-screen hint
  - an option's type, `choices`, and `nargs` pick the widget
  - store_true/store_false pairs and mutually exclusive groups each become one
    control

  So when you add or change a CLI option, put it in the right argument group
  and give it help text (`test_every_field_has_a_hint` enforces the help text).
  Only display labels live in `forms.LABELS`/`HINTS`.

### Optional extras are imported lazily

The core CLI must import cleanly without the extras:

- **`faces`**: `insightface`, `onnxruntime`, `cv2`, `rawpy`, `sklearn`, and
  `hdbscan` are imported inside `analysis/faces.py:FaceScanner` and inside the
  functions in `services/cluster_faces.py`.
- **`figures`**: imported inside the `report --figures` handler.

numpy is a core dependency and may be imported at module level.

### Desktop app (`gui/`)

`smart-gallery gui` opens a PySide6 window and needs the `gui` extra. The CLI
imports `smart_gallery.gui.app` lazily, so the core install never loads Qt.

- **No-Qt/Qt split.** `gui/paths.py` (app-data dir, how to launch the CLI,
  ExifTool/faces availability) imports nothing from Qt, and
  `test_core_import_without_pyside` enforces that. Everything else may import
  PySide6.
- **`AppContext`** (`gui/context.py`) is the signal hub every area shares:
  `gallery_changed`, `catalog_updated`, `filters_changed`, `navigate`,
  `open_in_actions`, `open_in_import`. It also holds the current gallery and filters, and
  `open_repo()` gives a read-only repository for the current gallery.
- **Area registry.** `gui/areas.py:AREAS` lists the areas in order. Each
  `Area.factory(ctx)` imports its view module lazily and returns a QWidget.
  `MainWindow` builds each area on its first visit and shows each as a tab in
  the top bar. Every page sits under a header that names it; a page that exposes a `header_controls`
  widget gets those controls on the header's right (Library's sort and
  Sync options; its folder tree and filter panel each hide behind a slim
  strip instead).
- **No system frame.** `MainWindow` is frameless: its top bar is a
  `gui/titlebar.py:TitleBar` (drag to move, double-click to maximize) with
  `WindowButtons` at the right, and a `ResizeFrame` margin resizes it. Moving
  and resizing use `startSystemMove`/`startSystemResize`, so snapping works.
- **Acrylic backdrop (Windows 11).** When `gui/backdrop.py:supported()` (not
  offscreen, not Windows 10, not `SG_NO_BACKDROP=1`), `MainWindow` instead
  keeps a real frame whose system title bar `nativeEvent` hides, is
  translucent, and gets Acrylic before its first show and again on every
  `WinIdChange` (Qt rebuilds the native window for the web view; missing
  that makes the window flash fully transparent). `paintEvent` tones it down
  with `colors.BACKDROP_TINT_ALPHA`. Both live in `backdrop.BackdropMixin`,
  which the photo viewer uses too: like the main window it has its own
  title bar (its top bar is a `TitleBar` with `WindowButtons`, tools centred,
  a `ResizeFrame` margin; frameless without a backdrop), and only its top bar
  and info panel show the backdrop, the stage and filmstrip stay solid. The viewer is parented
  inside the main window, so it sets its backdrop on first show
  (`finish_backdrop(before_show=False)`) and closes by hiding: creating its
  translucent native window early, or Qt destroying it on close, painted a
  grey patch over the main window's top-left corner. Tests run offscreen,
  so they see no backdrop unless they patch `backdrop.supported`.
- **Sync options button.** `gui/mirror/` (`menu.py`, `dialogs.py`) is the
  Library header's Sync options menu (`MirrorButton`, a QPushButton): sync with disk (`sync --dry-run`,
  then a question built from its `+a ~u -d` line, then `sync`; always shown
  while the drive is readable), sync to a mirror (preview dialog with per-class file lists), free
  up, bring back, pair. It acts only on its own dry run, reads that dry run's
  `--plan-out` JSON, and passes it to the real run as `--expect-plan`. No new
  area.
- **Import and Export windows.** There is no Import/Export area: the Library
  opens `gui/imports/view.py:ImportView` (its header's **Import…**) and
  `gui/exports/view.py:ExportView` (**Export…** in the filter panel's
  `bottom_row`), each inside a modeless `gui/form_window.py:FormWindow` that
  is kept between openings and closes on the form's `ran` signal. History's
  "Run again" on an import navigates to `library` and emits
  `open_in_import`, which the Library answers by opening Import with that
  profile. Export runs `export` on `ctx.filters` (the Library's filters,
  followed live); `gui/exports/model.py:filter_argv` turns them back into CLI
  filter flags (round-trip tested against `build_filter_query`, so a new
  `FilterOptions` field needs a line there too). `--jpeg-only`
  converts CR2/CR3 by copying each into a staging folder under the
  destination and running `convert_cr3` on the batch; the source drive is
  never written. Both windows share the kit: a `SectionHeader` heading, card
  sections, a `Disclosure("Command")` for the command line and an `ActionBar`
  footer (dry run left, primary right).
- **UI kit** (`gui/ui/`). `metrics.py` (Qt-free spacing/width constants) and
  `widgets.py` (`SectionHeader`, `EmptyState`, `ActionBar`, `PanelFooter`,
  `Disclosure`, `status_pill`). Update a `SectionHeader` only through
  `set_title`/`set_subtitle` (an empty subtitle hides itself). Sizes and
  counts go through `smart_gallery/format.py` (`format_size`, `format_count`,
  `format_duration`); viewer clip timecodes stay clock format. `MainWindow`
  pads the page stack and pages have zero root margins; a page may expose
  `summary_changed = Signal(str)` (emit from data callbacks only, `""` when
  there is no gallery or it failed), shown muted beside the title.
  `gui/collapsible_filters.py` (`CollapsiblePanel`, `CollapsibleFilters`) is
  shared by Library and Stats; the Library's folder tree uses it too, with
  its own `tree_shown` key in library.json.
  `tests/gui/test_button_roles.py` enforces one visible primary button per
  page and an icon on every `Browse…` button; icons come from
  `gui/icons.py` (`set_button_icon`).
- **Library grid.** `GroupedGrid` lays photos out in justified rows (Google
  Photos style) instead of fixed tiles. The layout is Qt-free in
  `gui/library/justify.py` (`justify`, `JustifiedRow`, `tile_aspect`; gap 4,
  aspect clamped to 0.4-3.0, row height 110-340, default 190, step 20).
  Each item's aspect comes from `ASPECT_ROLE` (`UserRole+20`), read only on
  model reset, insert, remove and `layoutChanged`, never per paint. The grid
  has `set_row_height`/`row_height_changed`, Ctrl+wheel zoom and a pinned
  heading for the current group. `gui/library/tiles.py:PhotoTileDelegate`
  paints the tiles (no names; hover check, selected ring, video chip,
  offloaded chip) for both the Library and the person page. The photo size
  slider (Library header left of "Sort by"; person page next to the
  Photos/Faces segment) shares one value, `row_height` in library.json, and
  `ctx.photo_size_changed`. Thumbnails are 512 px (`THUMB_EDGE`).
- **Theme** lives in `gui/theme.py`: Segoe UI Variable Text for controls,
  Georgia (`serif_font`) for headings only, and one accent in two shades.
  `ACCENT` (the first Sunset stop, bright coral) is for text and thin lines
  on the dark background: the open tab's underline, links, outlines.
  `ACCENT_FILL` (deeper coral) is for any surface with text on it, always
  with white `ON_ACCENT` text; it is the palette's Highlight/Accent, so
  selections, checked boxes and toggled buttons share it. Style sheets should
  use `palette(highlight)` for a fill and `theme.ACCENT` for a line, never a
  hard-coded colour; `tests/unit/test_colors.py` checks both contrasts. A
  page's main action goes through `theme.primary(button)` (white bold text on
  `ACCENT_FILL`, plain grey while disabled); other buttons stay plain, except `theme.danger` (Storage's Recycle Bin
  buttons: outlined until hover). `theme.SEGMENT_STYLE` (applied by
  `segment()`) styles segmented controls, and `theme.CARD_STYLE` makes a
  `QGroupBox` a card (MainWindow and FormWindow). The brand name
  (`gui/brand.py`) runs along the same `SUNSET` stops.
  The app is **always dark** (no light mode): `apply_theme` asks Qt for the
  dark scheme, and where the platform ignores that (offscreen tests, older
  Windows styles) it switches to Fusion with `theme.dark_palette()`, the same
  colours from `colors.DARK_PALETTE`. Don't add light-mode branches.
- **Photo viewer.** `gui/viewer/` is the one viewer every page opens
  (Library, person photos, `FaceViewer`, the RAW picker); `window.py`
  composes `stage.py` (fit/zoom/boxes), `previews.py`, `filmstrip.py` and the
  Qt-free `info.py`. It never resizes itself; keys go through
  `MediaViewer.keyPressEvent`, so focusable children must not eat arrows.
  Videos play in it: `player.py:VideoPlayer` (QMediaPlayer, FFmpeg backend
  bundled with PySide6) sends frames through a fresh `QVideoSink` per file
  and the stage paints them like a photo, not a native video window (which
  the backdrop fights); only the newest frame is converted, so 4K drops
  frames instead of lagging. `VideoBar` (no focusable children) sits under
  the stage; Space plays/pauses, Shift+Left/Right seek 5 s, M mutes, a
  click on the picture toggles; playback stops on navigate and on close
  (hide); volume and mute live in viewer.json; `.gif` loops. Test clips are
  in `tests/resources/videos/`.
- **GUI tests** live in `tests/gui` (marker `gui`, headless via
  `QT_QPA_PLATFORM=offscreen`) and are skipped when PySide6 is missing.

### Face pipeline

**Mirror guard.** Faces are scanned on E only. `mirror.faces.ensure_not_mirror`
makes scan, filing and every label/person command refuse on a `mirror`-role
catalog; sync copies faces/persons by id (D's tables are cleared on the first
transfer) and invalidates D's cached face crops when they change.

1. **`scan-faces`** is resumable. Images already scanned at the current
   `config.FACE_DET_VERSION` are skipped; bump that constant when the model
   changes. Image decoding runs on a CPU thread pool and feeds one thread that
   owns the GPU.
2. **`file-faces`** (no GPU) runs `analysis/filing.py` (pure numpy; thresholds
   in `FilingConfig`) and applies its decisions: each face not decided by the
   user becomes `auto`, `suggested`, `cluster`, `hidden` or stays `new`.
   `find-faces` is scan then file in one job; the People page's "Find new
   faces" runs it.
3. **`label-faces`**, `name-person`, `merge-persons`, `split-person`,
   `hide-person` and `delete-person` are the user's corrections.
   `models.USER_STATES` (`user`, `ignored`) are locked: filing, `cluster-faces`,
   `identify-faces` and rescans never change them. Rejections live in
   `face_rejections`. `auto`/`cluster` assignments are sticky unless the face
   is rejected from its person; `hidden` faces stay hidden (only
   `cluster-faces --rebuild` regroups them). Naming a group, or merging it
   into a named person, turns its `cluster` faces into `auto`. `label-faces`
   only records corrections as an undoable batch (`undo-faces` reverses the
   last; `--step` pins which one). History's **Undo** on a *Fix faces* job
   (`gui/history/undo.py`) reads the `Saved undo step N (time)` line the job
   logged and is enabled only while that step is the catalog's newest; the
   People page itself keeps only Ctrl+Z. The People page sends each batch as one `label-faces --list PATH
   --refile` job. `--refile` is scoped (`file_faces.refile_after_labels`):
   it files again only faces linked to a person the batch changed or scoring
   near one, and `tests/test_refile_scoped.py` checks it matches a full
   `file_faces(group=False)`, so a new filing rule must keep that test green.
   The person page's **Find more** runs the Qt-free,
   read-only `gui/people/model.py:find_more` (unclassified faces ranked by
   likeness to the person) and reuses the review grid's confirm/reject.
4. **Carry-over.** Before `invalidate_faces_by_relpath` (or a rescan / a
   `FACE_DET_VERSION` bump) deletes a file's faces, user/ignored decisions,
   rejections, and the `auto`/`cluster` faces of named people go to
   `face_carryover`; the next scan copies them to the new face with box
   IoU >= 0.5 (user/ignored rows win over auto rows; named people come back
   as `auto`). A photo that fails to decode keeps its faces and pending
   decisions.
5. **`identify-faces --samples`** (sample-directory `reference_centroid`s) is an
   optional shortcut. **`cluster-faces`** delegates to `file-faces`; `--rebuild`
   keeps named people and user faces, and the old clustering knobs are ignored.
Embeddings are 512-d, L2-normalized, and stored as float32 BLOBs via
`models.embedding_to_blob`/`blob_to_embedding`.

### Tests

`tests/conftest.py` provides these fixtures:

- `drive`: a temp directory used as the drive root
- `repo`: a fresh catalog on `drive`
- `make_item`: builds `MediaItem` objects with image defaults
- `drive_file` / `copy_image`: create real files on the drive

Workflow tests avoid ExifTool by monkeypatching `analyze_paths` in the service
module (see `tests/test_sync.py`). Only tests marked `exiftool` call the
binary, and the RAW/JPEG fixtures live in `tests/resources/images/`.
