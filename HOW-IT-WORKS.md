# PhotoZero Collage for developers

This was built over a fortnight, iterating with Claude Code.

## How it works

Everything is in one file, [`photozero-collage.html`](photozero-collage.html): about 2,100 lines of HTML, CSS and JavaScript, with no server, libraries or build step. The browser does the work that once needed a desktop app:

- **Folder access**: the [File System Access API](https://developer.mozilla.org/docs/Web/API/File_System_API) reads the photos where they are. The only files it writes or deletes there are the collages, `name.pz.json`.
- **The page is the data**: the collage is rows of tiles, nested to any depth, and their order *is* the layout. There's no separate model to keep in sync.
- **CSS does the layout**: each tile's shape is its crop. A little arithmetic turns the crops into row heights, and CSS works out every width. Nothing is measured, so the collage comes out the same in any window and at any export size.
- **Saved as inputs, not pixels**: a collage's file holds the rows and the tray, each tile's crop, the border, its color and the corners, the export size and the photos hidden, as indented JSON with each object of plain values (a page, a crop) on one line, to read easily. An undo step is the same text, and both are laid out again by the same code.
- **Big folders stay quick**: nothing is read until it's needed. Opening a folder only lists its own files; a subfolder is listed when it's opened. Each thumbnail is decoded small (320 px) as it scrolls near, six at a time, and the latest ones first, so a fast scroll fills the screen you stop on. A photo is read in full only when it goes into the collage, as a copy of at most 2000 px, and the original is read again only for Export.
- **Export** draws each photo from the full-size file onto a canvas at the size set. HTML and text are SVG images, sharp at any size.
- **Built-in features for the rest**: `<dialog>` and `popover`, View Transitions for the animations, and pointer events for every drag.

## Tests

End-to-end tests drive the page in headless Chromium with a simulated folder of ten photos and a subfolder:

```sh
pip install playwright && playwright install chromium
python tests/test_collage.py
```

Each run adds a line to `tests/runs.log` (kept out of git): when, how many checks passed, how long it took, the commit, and any checks that failed.
