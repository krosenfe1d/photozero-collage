# PhotoZero Collage for developers

This was built over a fortnight, iterating with Claude Code.

## How it works

Everything is in one file, [`photozero-collage.html`](photozero-collage.html): HTML, CSS and JavaScript, with no server, libraries or build step. The browser does the work that once needed a desktop app:

- **Folder access**: the [File System Access API](https://developer.mozilla.org/docs/Web/API/File_System_API) reads the photos where they are. The only files it writes or deletes there are the collages, `name.pz.json`.
- **The collage is plain data, and the page is drawn from it**: each tile has its crop and its place, a rectangle. That *is* the layout: rows, stacks nested to any depth, tiles that interlock and spaces left between them are just patterns the rectangles make. The code is in two parts. One never touches the page: every change is a function that's given a collage and gives back a new one, or nothing if there's no room. The other draws the collage and turns drags, clicks and keys into those changes. So the label that says what letting go will do has tried it, with the same function. The hints in the toolbar, of what can be done where the pointer is, come from the same table as the cursor and what a press does, and those for an edge are its label's own words.
- **A few equations do the layout**: tiles that meet share an edge, and each tile has a shape (its crop's, the tile shape chosen for that photo, or for an empty tile its place's), so its width is its height times that. One such equation for each tile, solved together, gives the place of every edge. Nothing is measured, so the collage comes out the same in any window and at any export size. Dragging an edge goes the other way: the places change, and each tile's image stays the size it is, covered or uncovered by the edge, and larger only where it has to fill the tile. The crop itself stays as it was, so dragging back brings it all back. What moves with an edge is one list, of what gives way: the tiles beside it, those selected to share the change, or a whole row that pushes what's below. The drag, the bar that lights up and the label all read that list. A group of tiles is a small layout of its own, laid out by the same rules, and one tile to what's around it. A tile an edge makes too small goes to the tray, as its × would send it, and the edge carries on over the empty tile, a spacer, left in its place. A spacer doesn't stop an edge: it slides through to the tile behind, catches there, and trims that if it's dragged on. Zooming and panning a tile don't change its crop either, only which part of it shows. A photo fitted to the place of the tile it's dropped on, with Option/Alt held, changes nothing else. Shuffle tries many random layouts without drawing any, and keeps one of the most even; if all the photos have the same tile shape, tiles the same size just trade places.
- **Saved as inputs, not pixels**: a collage's file holds the tiles, each with its place as shares of the collage's width, the group it's in, its crop, its tile shape if one's chosen, how far it's zoomed in and what's written on it, the tray, the border, its color, the corners and the shadow, the export size, the tile shape new photos start in and the photos hidden, as indented JSON with each object of plain values (a page, a crop) on one line, to read easily. Each photo is named by its path and its file's length in bytes, which is as good as unique: if photos have been moved, renamed or downloaded again, the page looks through the folder for files of those lengths and carries on with them. The collage intro, inside the page, is the same text. An undo step is simply the collage as it was, as one is never changed, only replaced. The crop editor has undo steps of its own, by the same rules, until it's closed: the texts, the crop box, the tile shape, the tile view, the HTML, and an HTML tile's size, color and shadow.
- **Big folders stay quick**: nothing is read until it's needed. Opening a folder only lists its own files; a subfolder is listed when it's opened. Each thumbnail is drawn small as it scrolls near, a few at a time, and the latest ones first, so a fast scroll fills the screen you stop on. A photo is decoded larger when it goes into the collage, as a copy as sharp as the screen can show it. A JPEG is decoded at a fraction of its size where that's enough, which skips much of the work for a big photo.
- **iPhone photos (HEIC) without converting them**: Chrome can't open one, but inside it's a grid of small pictures in a video format (HEVC), which Chrome can decode with the computer's own decoder. The page reads the file, decodes the pictures and puts the photo together in memory, with no library and no new file. On a computer without that decoder, the first screen says to convert them.
- **Export** draws each photo from its file onto a canvas at the size set, decoded as large as its tile needs there (more for a zoomed-in tile), a few at a time, each tile drawn as soon as its photo is ready. HTML and text are SVG images, sharp at any size. Text typed on an image is placed and sized as shares of the image, so it's cropped, zoomed and resized with it, and its lines break in the same places in the editor, the collage and the JPEG.
- **Built-in features for the rest**: `<dialog>` and `popover`, View Transitions for the animations, and pointer events for every drag.

## Tests

End-to-end tests drive the page in headless Chromium with a simulated folder of photos and a subfolder:

```sh
pip install playwright && playwright install chromium
python tests/test_collage.py                # every group of checks, side by side
python tests/test_collage.py layout tray    # just these groups
python tests/test_collage.py changed        # the groups that cover what's changed since the last commit
```

Each group starts from a collage of its own, so any of them can run alone. `changed` goes by the headings in the app's code: `COVERS`, in the test file, says which group covers which.

That Chromium can't decode HEIC, so on a Mac one check runs in Microsoft Edge, which has to be installed.

Each run adds a line to `tests/runs.log` (kept out of git): when, how many checks passed, how long it took, the commit, the groups if not all of them, and any checks that failed.
