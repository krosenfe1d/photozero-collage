"""End-to-end tests for photozero-collage.html.

Serves the page on localhost, replaces the folder picker with a folder in the browser's private file system (OPFS)
holding ten generated JPEGs of different shapes (each shows its number) and a subfolder with one more, and drives it
with headless Chromium. Real HEIC decoding, which that Chromium can't do, is checked in Edge, with a photo made by macOS's
`sips` (on a Mac only).

    pip install playwright && playwright install chromium
    python tests/test_collage.py                 every group, a few at a time
    python tests/test_collage.py layout tray     just these groups
    python tests/test_collage.py changed         the groups that cover what's changed since the last commit (see COVERS)

Each group has a browser, a folder and a starting collage of its own, so it needs nothing from another.
"""
import asyncio, base64, functools, http.server, inspect, json, os, re, shutil, socketserver, subprocess, sys, tempfile, threading, time, traceback
from playwright.async_api import async_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a): pass
server = socketserver.TCPServer(('localhost', 0), functools.partial(Quiet, directory=ROOT))
URL = f'http://localhost:{server.server_address[1]}/photozero-collage.html'
threading.Thread(target=server.serve_forever, daemon=True).start()

# In the page, a file written in a folder: the open one, if none is given
WRITE_FILE = """() => { window.writeFile = async (name, data, folder = dir) => {
  const writer = await (await folder.getFileHandle(name, {create:true})).createWritable(); await writer.write(data); await writer.close();
} }"""
# The tests' own ways into the page, all by the app's: what's there now, and a change made at once, as any the app makes. A tile here is
# its data; its element's `tile` is that, and is another object after a change
HELPERS = """() => {
  const settingsNow = () => collageNow().settings, gapNow = () => gapOf(settingsNow());
  Object.assign(window, {
    layout: () => savedTextOf(collageNow()),   // the collage as its text: nothing's changed if that's the same
    restore: plan => change(collageFrom(plan, photoNow)),   // a plan (such as a layout(), parsed) put on the page
    restoreInView: plan => { restore(plan); setViewZoom(1); main.scrollTo(0, 0) },   // and seen as one opened: at full width, from its top
    undoSteps: () => { let n = 0; while (collageHistory.canUndo()) collageHistory.undo(), n++; for (let i = 0; i < n; i++) collageHistory.redo(); return n },   // how many there are to undo
    tileCalled: name => allTiles(collageNow()).find(tile => tileName(tile) === name),
    tileElements: () => collageNow().tiles.filter(tile => !isSpacer(tile)).map(({ id }) => elements.get(id)),   // the collage's, no spacers
    spotsNow: () => spotsOf(collageNow()), gapNow, spotShape: sides => shapeOfBox(shareBox(sides, gapNow())),
    newCopy: tile => ({ ...inTray(tile), id: newId() }),
    newTile: entry => tileFrom(entryNow(entry, undefined, settingsNow(), photoNow), settingsNow()),
    photoEntry: (key, { ratio = 1, bytes, ...more } = {}) => ({ type: 'photo', photo: { key, ratio, bytes }, ...more }),   // a photo's, as in a file
    setSettings: changes => change(withSettings(collageNow(), changes)),
    setShape: (tileShape, tiles = allTiles(collageNow())) => change(shaped(collageNow(), idsOf(tiles), tileShape)),
    setTile: ({ id }, changes) => change(withTiles(collageNow(), [id], () => changes)),
    place: (tiles, target) => change(dropped(collageNow(), tiles, target)),
    restoreImages: tiles => change(restored(collageNow(), tiles.map(({ id }) => id))),
    // The tiles put at these spots, with new ones (`added`), and a new spacer at any that's only a place; `centered`: as an edge dragged with Option/Alt held, or not (see keepingView)
    putSpots: (spots, { added, centered } = {}) => change(withSpots(collageNow(), finished(spots.map(spot => spot.shape ? spot : spacerSpot(spot)), gapNow()), { added, viewOf: centered === undefined ? undefined : keepingView(collageNow(), centered, () => false) })),
    putRows: rows => putSpots(settled(spotsFrom(rows.map(row => row.map(tile => spotOf(tile, settingsNow())))), gapNow()), { added: rows.flat() }),   // only these tiles, in these rows
    lineAt: (at, side, more) => ({ zone: 'edge', at, side, whole: true, chosen: [], ...more }),   // the edge of all of the line there, nothing selected, to drag or to drop at
    moveEdge: (edge, d) => change(edgeAnswer(collageNow(), { edge }, { x: 0, y: 0, [isWide(edge.side) ? 'x' : 'y']: d * outward(edge.side) }).next),   // outward by d
    trimAll: () => { const spots = spotsNow(); putSpots(movedBy(spots, false, rateOf([{ spots, lots: [{ from: heightOf(spots, 0), to: 0 }] }]), -.1 * heightOf(spots, gapNow())), { centered: true }) },   // the collage made a tenth lower, so every tile is trimmed
    // A plan with its tiles given as rows of entries (or { stack: rows }): the same with them in their places, as the app lays out new rows
    inPlaces: ({ rows, ...plan }) => {   // what it leaves out, as in a new collage; its photos in the tile shape it's set to
      const settings = { ...collageDefaults, ...plan.settings }, items = new Map(), toSpots = rows => rows.map(row => row.map(item => {
        if (item.stack) return { stack: toSpots(item.stack) };
        item = { ...isPhoto(item) && chosenShape(settings) && { tileShape: settings.tileShape }, ...item };
        const tile = tileFrom(entryNow(item, undefined, settings, photoNow), settings); items.set(tile.id, item); return spotOf(tile, settings) }));
      return { ...newCollage(), ...plan, settings, tiles: settled(spotsFrom(toSpots(rows)), gapOf(settings)).map(spot => ({ place: placeOf(spot), ...items.get(spot.id) })) };
    },
  });
  for (const ask of [shownCrop, isTrimmed, currentShape, defaultShape, canRestore, showsPart]) window[`${ask.name}Now`] = tile => ask(tile, settingsNow());   // as the collage is set now
}"""
# Ten photos "photo 1.jpg" … "photo 10.jpg" (landscape, portrait, square and a panorama), and a subfolder "party/" with a
# copy of photo 1. The folder picker is mocked and confirm() always says OK (its text kept in `asked`). Slide animations
# made near-instant.
SETUP = """async () => {
  const root = await navigator.storage.getDirectory();
  for await (const [n] of root.entries()) await root.removeEntry(n, {recursive:true});
  const dir = await root.getDirectoryHandle('trip', {create:true});
  const sizes = [[1200,800],[800,1200],[1200,900],[1600,600],[900,1200],[1200,800],[1000,1000],[1200,800],[800,1100],[1500,1000]];
  for (const [i,[w,h]] of sizes.entries()) {
    const c = new OffscreenCanvas(w,h), ctx = c.getContext('2d'), g = ctx.createLinearGradient(0,0,w,h);
    g.addColorStop(0, `hsl(${i*36},70%,45%)`); g.addColorStop(1, `hsl(${i*36+60},70%,75%)`);
    ctx.fillStyle = g; ctx.fillRect(0,0,w,h); ctx.fillStyle = '#fff'; ctx.font = `bold ${h/3}px sans-serif`;
    ctx.textAlign = 'center'; ctx.textBaseline = 'middle'; ctx.fillText(String(i+1), w/2, h/2);
    ctx.strokeStyle = '#000'; ctx.lineWidth = 8; ctx.strokeRect(4,4,w-8,h-8);
    await writeFile(`photo ${i+1}.jpg`, await c.convertToBlob({type:'image/jpeg'}), dir);
  }
  await dir.getFileHandle('IMG_1.tiff', {create:true});   // a format Chrome can't show
  await writeFile('photo 21.jpg', await (await dir.getFileHandle('photo 1.jpg')).getFile(), await dir.getDirectoryHandle('party', {create:true}));   // a subfolder, with a copy of photo 1
  window.showDirectoryPicker = async () => dir;
  window.confirm = m => (window.asked = m, true);
  document.head.insertAdjacentHTML('beforeend', '<style>::view-transition-group(*), ::view-transition-old(*), ::view-transition-new(*) { animation-duration: 1ms !important; }</style>');
  const startViewTransition = document.startViewTransition.bind(document);   // slides counted
  window.slides = 0; document.startViewTransition = change => (slides++, startViewTransition(change));
}"""

# The groups, and the headings (── … ──) in the app's code each covers; '<body>' is the page's own HTML. A heading not listed here
# is code everything uses (Layout, Drawing, History…): a change there runs every group. The longest first, for the shortest run.
COVERS = {
    'pointer': ['Zones', 'Drops', 'Pointer rules', 'Resizing', 'Edges', 'Moving sides', 'A tile\'s image: pan and zoom'],
    'layout': ['The collage', 'Zones', 'Drops', 'Pointer rules', 'Resizing', 'Edges', 'Groups\' layouts', 'Moving sides'],
    'tray': ['Tray', 'Selection', 'Zones', 'Drops', 'Dragging tiles and photos', 'Tiles in and out', 'Sidebar and tray edges'],
    'files': ['<body>', 'Toolbar', 'First screen', 'Collages dialog', 'Folder', 'Messages', 'Notice', 'Collage files', 'Screen copies', 'Decoding photos', 'HEIC',
              'HTML images', 'Collage intro', 'Settings', 'Export'],
    'sizes': ['<body>', 'Toolbar', 'The collage', 'Tile', 'Pointer rules', 'Hints', 'Resizing', 'Edges', 'Moving sides', 'Tiles in and out', 'Zooming the collage', 'Full screen', 'Settings', 'Menus and keys',
              'A tile\'s image: pan and zoom', 'Crop editor', 'Draft', 'Shuffle'],
    'actions': ['Selection', 'Groups', 'Groups\' layouts', 'Zones', 'Drops', 'Dragging tiles and photos', 'Shuffle', 'Resizing', 'Moving sides', 'Tiles in and out', 'A tile\'s image: pan and zoom', 'Menus and keys', 'Settings'],
    'picker': ['Picker', 'Folder', 'Screen copies', 'Decoding photos', 'Selection', 'Sidebar and tray edges'],
    'crop': ['<body>', 'The collage', 'Draft', 'Crop editor', 'The HTML pane', 'Writing texts', 'Texts', 'Tile', 'HTML images', 'Settings', 'Pointer rules', 'A tile\'s image: pan and zoom', 'Menus and keys', 'Export'],
}
AT_ONCE = 4   # groups run at the same time

ok, failed, START = [], [], time.time()

NUMBER = "tile => parseInt(tileName(tile).slice(8))"   # "./photo 5.jpg" → 5 (a note: "…5.jpg (missing)")

# A HEIC photo decoded by the app, in Edge: taken sideways, as a phone held upright does (800 × 1200 upright, red above blue).
HEIC_SETUP = """async heic => {
  const dir = await (await navigator.storage.getDirectory()).getDirectoryHandle('iphone', {create:true});
  await writeFile('IMG_1.HEIC', Uint8Array.fromBase64(heic), dir);
  window.showDirectoryPicker = async () => dir;
}"""
# A JPEG as a phone held upright stores it, sideways, its EXIF turning it: upright, 800 × 1200, red above blue
async def sideways_jpeg(pg):
    jpeg = base64.b64decode(await pg.evaluate("""async () => {
      const c = new OffscreenCanvas(1200, 800), ctx = c.getContext('2d'); ctx.fillStyle = '#f00'; ctx.fillRect(0, 0, 600, 800); ctx.fillStyle = '#00f'; ctx.fillRect(600, 0, 600, 800);
      return (await (await c.convertToBlob({type:'image/jpeg'})).bytes()).toBase64() }"""))
    turned = b'Exif\0\0MM\0*\0\0\0\x08\0\x01\x01\x12\0\x03\0\0\0\x01\0\x06\0\0\0\0\0\0'   # EXIF orientation 6: a quarter turn clockwise
    return jpeg[:2] + b'\xff\xe1' + (len(turned) + 2).to_bytes(2, 'big') + turned + jpeg[2:]
DRAW_SMALL = """async file => { const c = await drawPhoto(file, 80), ctx = c.getContext('2d');   // a photo file as the app draws it: its size, its color near the top and the bottom
  const color = y => [...ctx.getImageData(40, y, 1, 1).data].slice(0, 3).map(n => Math.round(n / 255)); return [c.width, c.height, color(20), color(100)] }"""
UPRIGHT = [80, 120, [1, 0, 0], [0, 0, 1]]
async def check_heic(p, check):
    browser = await p.chromium.launch(channel='msedge'); pg = await browser.new_page()
    await pg.goto(URL)
    with tempfile.TemporaryDirectory() as folder:
        photo = os.path.join(folder, 'photo.jpg'); heic = os.path.join(folder, 'photo.heic')
        with open(photo, 'wb') as f: f.write(await sideways_jpeg(pg))
        subprocess.run(['sips', '-s', 'format', 'heic', photo, '--out', heic], capture_output=True, check=True)
        with open(heic, 'rb') as f: await pg.evaluate(WRITE_FILE); await pg.evaluate(HEIC_SETUP, base64.b64encode(f.read()).decode())
    to_convert = await pg.is_visible('#convert-first')
    await pg.click('#first-open'); await pg.wait_for_function("!$('tools').disabled")
    thumbnail = await pg.evaluate(f"async () => ({DRAW_SMALL})(await fileOf('./IMG_1.HEIC'))")
    check('Edge: a HEIC photo is a photo as any other, nothing about converting; upright, its colors kept',
          [to_convert, await pg.text_content('.folder'), await pg.locator('.thumbnail').count(), thumbnail], [False, 'iphone', 1, UPRIGHT])
    await browser.close()

async def run_group(p, group):
    browser = await p.chromium.launch(ignore_default_args=['--hide-scrollbars'])   # real scrollbars, as with a mouse
    window_size = {'width': 1200, 'height': 900}
    pg = await browser.new_page(viewport=window_size, accept_downloads=True)
    errors = []; pg.on('pageerror', lambda e: errors.append(str(e)))
    def check(name, got, want):
        ok.append(got == want)
        if got != want: failed.append(f'{group}: {name}'); print(f'FAIL {group}: {name} got {got!r} want {want!r}')

    # Photos by number, as in the code: a tile in the collage or tray, a thumbnail in the picker
    tile_named = lambda name: pg.locator(f'.tile[data-name="{name}"]:not(#ghost)')   # not a drag's ghost of it
    tile = lambda n: tile_named(f'./photo {n}.jpg')
    thumbnail = lambda n: pg.locator(f'.thumbnail[data-name="./photo {n}.jpg"]')
    # The collage as rows, read from the tiles' places: a stack: its rows; tiles no line goes right across: { interlocked: them }
    rows = lambda: pg.evaluate(f"""(() => {{ const numberOf = ({{ id }}) => ({NUMBER})(elements.get(id).tile), numbers = spots => cut(spots, false).map(row => cut(row, true).map(item => item.length === 1 ? numberOf(item[0])
        : cut(item, false).length > 1 ? numbers(item) : {{ interlocked: inReadingOrder(item).map(numberOf) }})); return numbers(spotsNow()) }})()""")
    ROWS = "cut(spotsNow(), false)"   # each its spots
    async def block_box(block):   # the box round these spots on screen, as bounding_box() gives an element's
        box = await pg.evaluate(f"screenBox(boundsOf({block}))"); return {'x': box['x'], 'y': box['y'], 'width': box['w'], 'height': box['h']}
    row_box = lambda i: block_box(f"{ROWS}.at({i})")
    in_tray = lambda: pg.evaluate(f"[...tray.children].map(({{ tile }}) => ({NUMBER})(tile))")
    in_collage = lambda: pg.evaluate(f"collageNow().tiles.filter(tile => !isSpacer(tile)).map({NUMBER})")   # in order, stacks and all; no spacers
    # The one selection: thumbnails by key, photo tiles by number, HTML tiles by name
    SELECTION = f"[...document.querySelectorAll('.selected')].map(({{ key, tile }}) => !tile ? key : isPhoto(tile) ? ({NUMBER})(tile) : tileName(tile))"
    selection = lambda: pg.evaluate(SELECTION)
    used = lambda: pg.evaluate("allThumbnails().map(thumbnail => thumbnail.matches('.used') ? 'u' : '-').join('')")
    shown_crop = lambda n: tile(n).evaluate("({ tile }) => Object.fromEntries(Object.entries(shownCropNow(tile)).map(([k, v]) => [k, Math.round(v * 1000) / 1000]))")
    tile_shape = lambda n: tile(n).evaluate("({ tile }) => currentShapeNow(tile)")
    layout = lambda: pg.evaluate("layout()")
    async def file_menu(item): await pg.click('#file-btn'); await pg.click(f'#{item}')   # an item of the File menu chosen
    async def loaded(): await pg.wait_for_function("!$('file-btn').disabled")   # the collage chosen loaded (busy grays File meanwhile)
    async def collage_menu(item):   # an item of the Collage menu chosen, its slide ended
        await pg.click('#collage-btn'); await pg.click(f'#{item}'); await pg.wait_for_function("!document.activeViewTransition")
    async def open_collage(file):   # chosen in the collages dialog (open already)
        await pg.click(f'#collage-dialog button[value="{file}"]'); await pg.wait_for_function("$('readout').dataset.said === 'Collage as saved'")
    async def save_as(name):   # Save as…, the name typed, Enter
        await file_menu('save-as'); await pg.fill('#new-name', name); await pg.press('#new-name', 'Enter')
        await pg.wait_for_function("name => $('readout').children[1]?.textContent === name", arg=name)
    # The drop marker: 'tray' or 'main' lit up, 'ring', or a bar 'across' or 'down' (its length)
    marker = lambda: pg.evaluate("""(() => { const dropArea = document.querySelector('[data-drop]'), marker = $('markers').firstChild;
        if (dropArea) return dropArea.id; if (!marker) return ''; if (marker.matches('.ring')) return 'ring';
        const r = marker.getBoundingClientRect(); return r.width > r.height ? `across ${Math.round(r.width)}` : `down ${Math.round(r.height)}` })()""")
    CURSOR = "getComputedStyle(document.documentElement).getPropertyValue('--cursor')"   # the pointer rules'
    NOTHING_SHOWN = "!document.querySelector('#ghost, #badge, #pointer-label, .dragging, .pressed, [data-drop]') && !$('markers').firstChild"
    pointer_label = lambda: pg.evaluate("$('pointer-label')?.textContent ?? ''")   # above the pointer: what letting go does, or dragging the edge there
    says_why = lambda: pg.evaluate("!!document.querySelector('#pointer-label.why-not')")   # or why it can't be
    # Everything filled and lined up: the tiles that share an edge have it in one place, a border between them, the outer ones at the collage's own
    ALIGNED = """(() => { const whole = collage.getBoundingClientRect(), half = whole.width * collageNow().settings.collageBorder / 2, places = {};
        for (const { id, ...edges } of withJoints(spotsNow())) { const r = elements.get(id).getBoundingClientRect();
            for (const [side, out] of [['left', -1], ['right', 1], ['top', -1], ['bottom', 1]]) (places[edges[side]] ??= []).push(r[side] + out * half); }
        return !spotsNow().length || Object.values(places).every(list => Math.max(...list) - Math.min(...list) < 1)
            && Object.entries(outerJoints).every(([side, edge]) => Math.abs(places[edge][0] - whole[side]) - half < 1) })()"""
    # What the gesture rules look at, in one call
    rule_state = lambda: pg.evaluate(f"""({{ layout: layout(), undos: undoSteps(), slides, nothingShown: ({NOTHING_SHOWN}), aligned: ({ALIGNED}),
        selection: {SELECTION}, tileSelected: !!document.querySelector('.tile.selected') }})""")

    restore_to = lambda text: pg.evaluate("text => restoreInView(JSON.parse(text))", text)   # a layout() put back, at full width
    size_labels = lambda: pg.evaluate("Object.fromEntries(tileElements().filter(el => getComputedStyle(el, '::before').content !== 'none').map(el => [tileName(el.tile), el.dataset.label]))")   # the sizes shown on tiles
    async def settle():   # after a slide (view transitions made near-instant in SETUP, but one may wait on its new images) or a resize; other changes are instant
        await pg.wait_for_timeout(60); await pg.wait_for_function("!document.activeViewTransition")
    async def press(key):   # undo and redo may slide
        await pg.keyboard.press(key)
        if key.lower().endswith('z'): await settle()
    async def awaited(*values): return [await value if inspect.isawaitable(value) else value for value in values]
    async def gesture(name, action, result, want, moves, selected=()):
        """Do `action` (one gesture: a drag, a ×, a menu item, Apply…) and check `result(what action returned)` against
        `want`, together with the rules every gesture keeps: nothing left on screen from it (ghost, badge, marker, label, dimmed
        tile, lit area); every row filled, everything in it one height; only `selected` selected; it slides only if it
        `moves` tiles; then one ⌘Z gives back exactly the layout before and ⇧⌘Z the one after, each sliding as it did,
        no tile selected; or, if it changed nothing, nothing to undo. It ends redone, scrolled and selected as after the
        gesture. A broken rule shows by name in what the check got."""
        start = await rule_state()
        got = result(await action())
        if inspect.isawaitable(got): got = await got
        await pg.mouse.move(5, 5)   # off the collage: an edge lit by hovering isn't left over from the gesture
        end = await rule_state()
        broken = [rule for rule, kept in [
            ('left on screen', end['nothingShown']), ('rows', end['aligned']),
            ('selection', sorted(map(str, end['selection'])) == sorted(map(str, selected))),
            ('slides', (end['slides'] > start['slides']) == moves)] if not kept]
        if end['layout'] == start['layout']:
            if end['undos'] != start['undos']: broken.append('an undo step for nothing')
        else:
            view = await pg.evaluate("window.keptSelection = selection, [main.scrollTop, tray.scrollLeft]")
            await pg.keyboard.press('ControlOrMeta+z')   # (an instant change is undone at once; a slide takes a moment)
            if moves: await settle()
            back = await rule_state()
            await pg.keyboard.press('ControlOrMeta+Shift+z')
            if moves: await settle()
            again = await rule_state()
            await pg.evaluate("""([top, left]) => { main.scrollTop = top; tray.scrollLeft = left;   // each may scroll to what it changed,
                setSelection(keptSelection); draw() }""", view)   # and leaves tiles unselected
            broken += [rule for rule, kept in [
                ('⌘Z', back['layout'] == start['layout']), ('⇧⌘Z', again['layout'] == end['layout']),
                ('selected after undo', not back['tileSelected'] and not again['tileSelected']),
                ('undo slides', again['slides'] - end['slides'] >= 2 if moves else again['slides'] == end['slides'])] if not kept]
        check(name, [got, broken], [want, []])

    async def drag(source, x, y, during=marker):
        """Drag `source` (a tile or a thumbnail) to (x, y); returns `during()` as it was just before the drop."""
        box = await source.bounding_box()
        await pg.mouse.move(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2); await pg.mouse.down()
        await pg.mouse.move(x, y, steps=8); seen = await during()
        await pg.mouse.up(); await pg.wait_for_function("$('readout').dataset.said !== 'Adding…'"); await settle()
        return seen
    async def on_own_edge(n, side):   # a point on tile n's own edge on that side, or its middle
        box = await tile(n).bounding_box()
        return {'left': box['x'] + at_own_edge, 'right': box['x'] + box['width'] - at_own_edge}.get(side, box['x'] + box['width'] / 2), \
               {'top': box['y'] + at_own_edge, 'bottom': box['y'] + box['height'] - at_own_edge}.get(side, box['y'] + box['height'] / 2)
    async def select_for_edges(n):   # tile n, if it isn't: only then can its own edges be dragged
        await pg.evaluate(f"n => {{ const {{ key }} = tileElements().find(({{ tile }}) => ({NUMBER})(tile) === n); if (!selection.includes(key)) {{ setSelection([key]); draw() }} }}", n)
    async def drag_onto(n, onto, side='right', **kw):   # tile n onto tile `onto`: on its own edge on that side, or its middle
        return await drag(tile(n), *await on_own_edge(onto, side), **kw)
    async def to_tray(source, **kw):
        box = await pg.locator('#tray').bounding_box()
        return await drag(source, box['x'] + box['width'] / 2, box['y'] + box['height'] / 2, **kw)
    async def copy_drag(step):   # `step` (a drag) with ⌘/Ctrl held
        await pg.keyboard.down('ControlOrMeta'); seen = await step; await pg.keyboard.up('ControlOrMeta'); return seen
    async def point_at_x(of):   # its middle, and there (in the collage it shows only near the top of its tile)
        await of.hover(); box = await of.locator('.round-btn >> nth=0').bounding_box(); at = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
        await pg.mouse.move(at[0], at[1] + 1); await pg.mouse.move(*at); return at
    async def press_x(of, *keys): await point_at_x(of); await of.locator('.round-btn >> nth=0').click(modifiers=keys); await settle()
    async def press_restore(n): await point_at_x(tile(n)); await tile(n).locator('.restore-btn').click(); await settle()   # its ⤢, grayed unless it shows part of its crop
    async def remove(n): await press_x(tile(n))
    async def drag_by(x, y, dx, dy):   # press at (x, y), move by (dx, dy), let go
        await pg.mouse.move(x, y); await pg.mouse.down(); await pg.mouse.move(x + dx, y + dy, steps=5); await pg.mouse.up()
    async def with_alt(step):   # `step` with Option/Alt held
        await pg.keyboard.down('Alt'); seen = await step; await pg.keyboard.up('Alt'); return seen
    async def with_shift(step):   # and with Shift: dropped at an edge, along all of the line there
        await pg.keyboard.down('Shift'); seen = await step; await pg.keyboard.up('Shift'); return seen
    async def row_edge(i):   # a point on the edge under row i: the middle of the border
        box = await row_box(i)
        return box['x'] + 200, box['y'] + box['height'] + await border_middle()
    async def resize_row(i, dy): await drag_by(*await row_edge(i), 0, dy)
    async def pan(n, dx, dy):   # pressed on the edge under its row, lit until Space is held; whether it was lit, then with each key
        box = await tile(n).bounding_box(); x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] - at_line
        edge_lit = lambda: pg.evaluate(CURSOR + " === 'ns-resize'")
        await pg.mouse.move(x, y); lit = [await edge_lit()]
        for key in ('ControlOrMeta', 'Space'):
            await pg.keyboard.down(key); await pg.mouse.move(x + 1, y); lit.append(await edge_lit())
            if key == 'Space': await drag_by(x, y, dx, dy)
            await pg.keyboard.up(key)
        return lit
    async def open_editor(of, kind=''):   # a tile or thumbnail double-clicked; `kind`: a selector the editor must match
        await of.dblclick(); await pg.wait_for_selector(f'#crop-editor{kind}[open]')
    async def close_editor(): await press('Escape'); await pg.wait_for_selector('#crop-editor', state='hidden')
    async def exported_jpeg():   # Export clicked: the JPEG's name, and what's in it, as base64
        async with pg.expect_download() as download: await pg.click('#export')
        jpeg = await download.value; await pg.wait_for_function("!$('export').disabled")
        with open(await jpeg.path(), 'rb') as f: return jpeg.suggested_filename, base64.b64encode(f.read()).decode()
    keys = lambda *numbers: [f'./photo {n}.jpg' for n in numbers]
    collage_boxes = lambda: pg.evaluate("tileElements().map(el => { const r = el.getBoundingClientRect(), c = collage.getBoundingClientRect(); return [r.x - c.x, r.y - c.y, r.width, r.height].map(Math.round) })")
    readout = lambda: pg.evaluate("[...$('readout').children].map(span => span.textContent)")
    async def shape_7(_): return round(await tile_shape(7), 1)
    async def new_collage():   # an empty one, the thumbnails drawn
        await file_menu('new'); await loaded(); await press('Escape')
        await pg.wait_for_function("allThumbnails().every(thumbnail => thumbnail.firstChild.width > 0)")
    said = lambda: pg.evaluate("$('readout').dataset.said ?? ''")   # the message in the readout's place
    async def open_menu(menu):   # by its button, if it's shut; the pointer stays where it is
        if await pg.evaluate("menu => $(menu).matches(':popover-open')", menu): return
        await pg.evaluate("menu => document.querySelector(`[popovertarget=${menu}]`).click()", menu); await pg.wait_for_function("menu => $(menu).querySelector('button:enabled') === document.activeElement", arg=menu)   # (its first action focused, a moment later)
    async def shut_menus():   # by Esc
        if await pg.evaluate("isMenuOpen()"): await pg.keyboard.press('Escape'); await pg.wait_for_function("!isMenuOpen()")   # (Chrome closes it a moment later; a second Esc would clear the selection)
    async def type_in(box, value):   # in a number box, its menu opened first if it's shut (and left open)
        await open_menu(await pg.evaluate("box => document.querySelector(box).closest('.menu').id", box))
        await pg.fill(box, str(value))
    async def set_height(height): await type_in('#collage-size-h', height); await pg.keyboard.press('Enter'); await shut_menus()   # the JPEG's, typed ('': none)
    async def begin(tile_rows, tray=(), crops={}, **settings):   # a starting collage: these photos in rows and in the tray, some with crops, `settings` by the file's names
        await pg.evaluate("""async ([rows, tray, crops, settings]) => {
            await Promise.all(allThumbnails().map(thumbnail => screenCopyOf(thumbnail.key)));
            const tile = n => photoEntry(`./photo ${n}.jpg`, crops[n] && { crop: crops[n] }), plan = JSON.parse(layout());
            restoreInView({ ...inPlaces({ ...plan, settings: { ...plan.settings, ...settings }, rows: rows.map(row => row.map(tile)) }), tray: tray.map(tile) }) }""",
            [tile_rows, list(tray), {str(n): crop for n, crop in crops.items()}, settings])
        await pg.check('#show-used'); await settle()

    await pg.goto(URL); await pg.evaluate(WRITE_FILE); await pg.evaluate(HELPERS); await pg.evaluate(SETUP)
    # Points by the app's own sizes, px in from a tile's edge: on the row's edge, on the tile's own edge, in its middle
    line_band, edge_band, scroll_band = await pg.evaluate("[lineBand, edgeBand, scrollBand]")
    at_line, at_own_edge, at_middle = line_band / 2, line_band + 2, edge_band + 6
    border_middle = lambda: pg.evaluate("collage.getBoundingClientRect().width * collageNow().settings.collageBorder / 2")   # px out from a tile's edge: the middle of the border


    async def files_checks():
        unsaved = lambda: pg.evaluate("isUnsaved()")
        collage_name = lambda: pg.evaluate("[$('readout').children[1].textContent, document.title]")   # the collage's name: above it, in the tab
        async def open_collages_dialog(): await file_menu('open-collage'); await pg.wait_for_selector('#collage-dialog[open]')
        set_border = lambda value: pg.evaluate("value => { const slider = $('collage-border'); slider.value = value; slider.oninput(); slider.onchange() }", value)   # as its slider dragged and let go
        if shutil.which('sips'): await check_heic(p, check)
        # ── First screen, Folder ──
        shown = lambda: pg.evaluate("['#first-screen', 'header', '#picker', '#tray'].map(sel => document.querySelector(sel).checkVisibility())")
        first_screen = await shown(); to_convert = await pg.is_visible('#convert-first')
        intro = await pg.evaluate("$('collage-intro').textContent.trim()")   # the collage intro's file, in the page
        await pg.click('#first-open'); await pg.wait_for_function("!$('tools').disabled")
        check('the first screen alone (no toolbar) until a folder is chosen, a line on it to convert HEIC, as this Chromium can’t decode it; then the toolbar, picker and tray',
              [first_screen, to_convert, await shown()], [[True, False, False, False], True, [False, True, True, True]])
        check('no collages saved in it: no dialog, the collage intro, Untitled, exactly as its file in the page; the picker has the 10 photos',
              [await pg.is_visible('#collage-dialog'), await collage_name(), await layout() == intro, await unsaved(),
               await pg.locator('.thumbnail').count()],
              [False, ['Untitled', 'Untitled – trip'], True, False, 10])
        folders = lambda: pg.evaluate("[...document.querySelectorAll('.folder')].map(folder => [folder.textContent, folder.matches('.open')])")
        check('the folder’s own photos, open; its subfolder folded; a TIFF left out and counted on its folder’s line, no notice',
              [await folders(), await pg.is_visible('#notice')], [[['trip · 1 TIFF not shown', True], ['trip/party', False]], False])
        check('a JPEG stored sideways, as most phones do for an upright photo: drawn upright',
              await pg.evaluate(f"jpeg => ({DRAW_SMALL})(new File([Uint8Array.fromBase64(jpeg)], 'phone.jpg'))", base64.b64encode(await sideways_jpeg(pg)).decode()), UPRIGHT)
        await new_collage()   # as the intro's last step says

        # ── Saving ──
        await begin([[2, 3], [5, 1], [6, 7, 8], [9, 10]], tray=[4], crops={3: {'x': 0.1, 'y': 0.1, 'w': 0.5, 'h': 0.5}}, collageBorder=0.02, cornerRadius=0.0061)
        await pg.evaluate("$('collage-color').value = '#cc2222'; ['input', 'change'].forEach(type => $('collage-color').dispatchEvent(new Event(type)))")
        await file_menu('save'); await pg.wait_for_selector('#collage-dialog[open]'); asked = await pg.is_visible('#new-name')
        await pg.fill('#new-name', 'Take 1'); await pg.press('#new-name', 'Enter'); await pg.wait_for_function("!isUnsaved()")
        text = await pg.evaluate("async () => (await (await dir.getFileHandle('Take 1.pz.json')).getFile()).text()")
        saved = json.loads(text)
        check('Save on a new collage asks its name (Enter saves); then the readout and the tab show it; Take 1.pz.json holds its schema and version, and the layout: tiles, crops, border share, corners, color, tray',
              [asked, await collage_name(), text == await layout(), saved['schema'], saved['version'], 'crop' in saved['tiles'][0], *[saved['settings'][name] for name in ('collageBorder', 'cornerRadius', 'collageColor')], [c['photo']['key'] for c in saved['tray']]],
              [True, ['Take 1', 'Take 1 – trip'], True, 'pz-collage', '0.7', True, 0.02, 0.0061, '#cc2222', ['./photo 4.jpg']])
        await pg.evaluate("main.scrollTo(0, 0)"); await drag_onto(3, 2, 'left')
        await set_border(6)
        await file_menu('open-folder'); await open_collage('Take 1.pz.json')
        check('reopening asks about the unsaved changes; then the folder’s collages to choose from; Take 1: exactly as saved',
              ["aren't saved" in await pg.evaluate("window.asked || ''"), await layout() == text], [True, True])
        await file_menu('open-folder'); await pg.wait_for_selector('#collage-dialog[open]'); await pg.keyboard.press('Escape'); await loaded()
        check('a folder opened, its collages dialog closed with Esc: a new collage, empty, with no file',
              [await collage_name(), await in_collage(), await pg.evaluate("collageFile"), await unsaved()], [['Untitled', 'Untitled – trip'], [], '', False])
        await file_menu('open-folder'); await open_collage('Take 1.pz.json')

        # ── Collage files: Save as, another opened, one deleted, a new one ──
        await set_border(12)
        await save_as('Take 2'); take2 = await layout()
        await open_collages_dialog(); listed = await pg.evaluate("[...$('collage-list').children].map(line => line.firstChild.textContent)")
        await open_collage('Take 1.pz.json')
        check('Save as Take 2; Open collage… lists both; Take 1 opened: its layout, not Take 2’s',
              [listed, await layout() == text, take2 != text, await collage_name()], [['Take 1', 'Take 2'], True, True, ['Take 1', 'Take 1 – trip']])
        await save_as('Take 3'); await open_collages_dialog(); await open_collage('Take 1.pz.json'); await open_collages_dialog()
        deletable = await pg.evaluate("[...$('collage-list').children].map(choice => choice.querySelector('.delete') ? '×' : '')")
        await pg.hover('#collage-list > div:nth-child(3)'); await pg.click('#collage-list > div:nth-child(3) .delete')
        await pg.wait_for_function("$('collage-list').children.length === 2")
        files = await pg.evaluate("(async () => { const f = []; for await (const n of dir.keys()) if (n.endsWith('.pz.json')) f.push(n); return f.sort(); })()")
        check('Open collage…: × on each but the open one; × on Take 3 deletes it, from the list and the folder',
              [deletable, await pg.evaluate("[...$('collage-list').children].map(line => line.firstChild.textContent)"), files],
              [['', '×', '×'], ['Take 1', 'Take 2'], ['Take 1.pz.json', 'Take 2.pz.json']])
        await pg.keyboard.press('Escape')
        await file_menu('save-as'); await pg.wait_for_selector('#collage-dialog[open]')
        async def name_refused(name): await pg.fill('#new-name', name); await pg.press('#new-name', 'Enter'); return await pg.evaluate("$('collage-dialog').open")
        check('Save as…: no name, or one starting with a dot, which would never be listed, isn’t taken: the dialog stays open',
              [await name_refused(name) for name in ('', '.trip')], [True] * 2)
        await pg.keyboard.press('Escape')
        await pg.click('#file-btn'); nothing_to_revert = await pg.is_disabled('#revert'); await pg.keyboard.press('Escape')
        await set_border(30); await pg.evaluate("window.asked = ''")
        await file_menu('revert'); await loaded()
        check('File ▸ Revert to saved: grayed with no changes; after one, it asks about the unsaved changes, then Take 1 exactly as saved, nothing to undo',
              [nothing_to_revert, "aren't saved" in await pg.evaluate("window.asked"), await layout() == text, await pg.is_disabled('#undo')], [True, True, True, True])
        await file_menu('new'); await loaded()
        new = json.loads(await layout()); defaults = await pg.evaluate("collageDefaults")
        check('File ▸ New collage: Untitled, empty, the border, corners, color and size the defaults, nothing in the tray, nothing to undo or redo',
              [await collage_name(), new['tiles'], new['settings'], new['tray'], await pg.is_disabled('#undo'), await pg.is_disabled('#redo')],
              [['Untitled', 'Untitled – trip'], [], defaults, [], True, True])
        check('Shuffle grayed with fewer than two tiles', await pg.is_disabled('#shuffle'), True)
        async def how_to_start():   # the empty collage's message, if shown: whether its settings are the toolbar's
            return await pg.is_visible('#how-to-start') and await pg.evaluate("['border', 'corners', 'shadow'].every((name, i) => $('start-' + name).textContent === [$('border-px'), $('corner-px'), $('shadow-number')][i].textContent)")
        empty = [await how_to_start()]; await set_border(30); empty.append(await how_to_start()); await press('ControlOrMeta+z')
        await file_menu('open-intro'); await loaded()
        check('an empty collage says how to start, with the toolbar’s border, corners and shadow, as they change; not once it has tiles', [*empty, await how_to_start()], [True, True, False])
        check('File ▸ Open collage intro: Untitled, exactly as its file, nothing to undo; the gray and blue copied in it still the app’s',
              [await collage_name(), await layout() == intro, await pg.is_disabled('#undo'), await pg.evaluate("text => ['--bg', '--accent'].map(name => text.includes(getComputedStyle(document.documentElement).getPropertyValue(name)))", intro)],
              [['Untitled', 'Untitled – trip'], True, True, [True, True]])
        await open_collages_dialog(); await open_collage('Take 1.pz.json')

        # ── The arrow keys in a menu ──
        await pg.click('#file-btn'); await pg.wait_for_function("document.activeElement.closest('#file-menu')")   # focused just after it opens
        actions = await pg.evaluate("[...document.querySelectorAll('#file-menu button:enabled')].map(button => button.id)"); focused = []
        for key in (None, 'ArrowDown', 'ArrowUp', 'End'):
            if key: await pg.keyboard.press(key)
            focused.append(await pg.evaluate("document.activeElement.id"))
        await pg.keyboard.press('Escape')
        check('a menu opens on its first action; the arrow keys and End move through them', focused, [actions[0], actions[1], actions[0], actions[-1]])

        # ── What's not saved, cut off or can't be shown, said ──
        dot = lambda: pg.evaluate("$('readout').matches('.unsaved')")
        await pg.wait_for_function("!isUnsaved()"); marks = [await dot()]
        await set_border(int(await pg.input_value('#collage-border')) + 1); marks.append(await dot()); await press('ControlOrMeta+z'); marks.append(await dot())
        first = pg.locator('#collage > .tile >> nth=0'); await first.hover(); await pg.keyboard.down('Space'); await pg.mouse.wheel(0, -200); await pg.keyboard.up('Space')
        await pg.wait_for_function("isUnsaved()"); await pg.wait_for_function("$('readout').matches('.unsaved')", timeout=3000)
        await press('ControlOrMeta+s'); await pg.wait_for_function("!isUnsaved()"); marks.append(await dot())
        check('a dot after the name with changes not saved: a setting, an image zoomed; not once undone or saved', marks, [False, True, False, False])
        async def notice_on_export(height):
            await set_height(height); await exported_jpeg()
            return await pg.text_content('#notice span')
        tall = await pg.evaluate("jpegHeight(collageNow())"); cut, blank, whole = [await notice_on_export(height) for height in (tall - 150, tall + 70, '')]
        check('Export with a height the collage doesn’t fit: a notice how much is cut off, or blank; gone with the next export, with none set',
              ['150' in cut, '70' in blank, whole], [True, True, ''])
        hold_photos = lambda: pg.evaluate("() => { window.decodeNow = decodePhoto; window.waiting = []; decodePhoto = async (...of) => { await new Promise(go => waiting.push(go)); return decodeNow(...of) } }")   # none decoded till let
        await hold_photos()
        async with pg.expect_download() as download:
            await pg.click('#export'); await first.click(); grayed = await pg.is_disabled('#export')
            await pg.evaluate("decodePhoto = decodeNow; waiting.forEach(go => go())"); await download.value
        await pg.wait_for_function("!$('export').disabled"); await press('Escape')
        check('Export stays grayed until it’s done, though a tile is clicked meanwhile', grayed, True)

        # ── The shadow in the JPEG: how far from the border's color it is right beside the first tile, and halfway across the border to the next ──
        was = await layout()
        async def shadow_in_jpeg(color, strength, page=None):   # by photo 1, or an HTML tile with that color and shadow; and whether the screen shows one
            await begin([[1, 2]], collageBorder=0.02, collageColor=color, shadowStrength=strength)
            if page: await pg.evaluate("page => { putRows([[tileFrom({ type: 'html', name: 'Plain', html: ' &nbsp;', page: { width: 300, height: 300, ...page } }, collageNow().settings), collageNow().tiles[1]]]) }", page)
            on_screen.append(await pg.evaluate("getComputedStyle(tileElements()[0]).boxShadow !== 'none'"))
            _, jpeg = await exported_jpeg()
            beside, halfway = await pg.evaluate("""async jpeg => {
              const image = await createImageBitmap(new Blob([Uint8Array.fromBase64(jpeg)])), ctx = new OffscreenCanvas(image.width, image.height).getContext('2d'); ctx.drawImage(image, 0, 0);
              const { x, y, w, h } = shareBox(spotsNow()[0], gapNow()), border = collageNow().settings.collageBorder;
              return [border / 10, border / 2].map(off => ctx.getImageData((x + w + off) * image.width, (y + h / 2) * image.width, 1, 1).data[0] - parseInt(collageNow().settings.collageColor.slice(1, 3), 16)) }""", jpeg)
            return ['darker' if beside < -20 else 'lighter' if beside > 20 else 'none', abs(halfway) < 8]
        on_screen = []; in_jpeg = [await shadow_in_jpeg(*how) for how in (('#ffffff', 1), ('#000000', 1), ('#ffffff', 0))]
        by_html = [await shadow_in_jpeg('#ffffff', 1, {'color': color, 'shadow': shadow}) for color, shadow in (('collage', True), ('collage', False), ('#fefefe', False))]
        check('an HTML tile has a shadow or none as set, whatever its color, in the JPEG and on screen', [[look for look, _ in by_html], on_screen[-3:]], [['darker', 'none', 'none'], [True, False, False]])
        check('the shadow in the JPEG: dark on a white border, light on a black one, none at 0; it never reaches halfway across the border',
              in_jpeg, [['darker', True], ['lighter', True], ['none', True]])

        # ── A see-through picture on a border in a color: the middle of its clear left half, on screen and in the JPEG ──
        async def see_through():
            await pg.evaluate("""async () => {
              const canvas = new OffscreenCanvas(400, 300); canvas.getContext('2d').fillRect(200, 0, 200, 300); await writeFile('logo.png', await canvas.convertToBlob());
              await screenCopyOf('./logo.png'); restore(inPlaces({ settings: { collageColor: '#cc2222' }, rows: [[photoEntry('./logo.png')]] })) }"""); await settle()
            box = await pg.locator('#collage .tile').bounding_box(); part = {'x': box['x'] + box['width'] / 4, 'y': box['y'] + box['height'] / 4, 'width': 4, 'height': 4}
            await pg.mouse.move(1, 1); on_screen = base64.b64encode(await pg.screenshot(clip=part)).decode(); _, jpeg = await exported_jpeg()
            seen = [await pg.evaluate("""async ([image, share]) => {
              const { width, height } = image = await createImageBitmap(new Blob([Uint8Array.fromBase64(image)])), ctx = new OffscreenCanvas(width, height).getContext('2d'); ctx.drawImage(image, 0, 0);
              const [r, g, b] = ctx.getImageData(width * share, height * share, 1, 1).data; return [r, g, b].every((n, i) => Math.abs(n - parseInt(collageNow().settings.collageColor.slice(1 + 2 * i, 3 + 2 * i), 16)) < 8) }""", [image, .25]) for image in (on_screen, jpeg)]
            await pg.evaluate("async () => { await dir.removeEntry('logo.png'); freeScreenCopy(screenCopies.get('./logo.png')); screenCopies.delete('./logo.png') }"); return seen
        check('a see-through picture shows the border’s color through it, on screen as in the JPEG', await see_through(), [True, True])
        await restore_to(was); await settle()

        # ── Another collage opened while the last one is still being saved or exported; what's under way stays said ──
        file_text = lambda name: pg.evaluate("async name => (await (await dir.getFileHandle(name)).getFile()).text()", f'{name}.pz.json')
        await save_as('Slow'); slow = await layout()
        await pg.evaluate("""() => { const open = FileSystemFileHandle.prototype.createWritable; window.waiting = [];
          FileSystemFileHandle.prototype.createWritable = async function () { await new Promise(go => waiting.push(go)); FileSystemFileHandle.prototype.createWritable = open; return open.call(this) } }""")   # the next file not written till let
        await press('ControlOrMeta+s'); await pg.wait_for_function("waiting.length"); await file_menu('new'); await loaded()
        await pg.evaluate("waiting.forEach(go => go())"); await pg.wait_for_function("$('readout').dataset.said === 'Saved Slow'")
        await press('ControlOrMeta+s'); await pg.wait_for_selector('#collage-dialog[open]'); await press('Escape')
        check('a new collage started before the last one is written: it’s still Untitled, ⌘S asks its name, and the last one’s file has the last one',
              [(await collage_name())[0], await file_text('Slow') == slow], ['Untitled', True])
        await pg.evaluate("() => { window.yes = confirm; window.confirm = text => (window.asked = text, false) }")
        async def save_as_taken(how): await file_menu('save-as'); await pg.wait_for_selector('#collage-dialog[open]'); await how(); await pg.wait_for_selector('#collage-dialog', state='hidden'); await pg.wait_for_timeout(100)
        async def type_slow(): await pg.fill('#new-name', 'Slow'); await pg.press('#new-name', 'Enter')
        await save_as_taken(type_slow); refused = ['Slow' in await pg.evaluate("asked"), await file_text('Slow') == slow, (await collage_name())[0]]
        await pg.evaluate("asked = ''"); await save_as_taken(lambda: pg.click('#collage-dialog button[value="Slow.pz.json"]')); await pg.wait_for_function("$('readout').children[1].textContent === 'Slow'")
        check('Save as, a name typed that’s taken: it asks, and with Cancel nothing’s saved; picked from the list, it’s saved over without asking',
              [refused, await pg.evaluate("asked"), await file_text('Slow') == await layout() != slow], [[True, True, 'Untitled'], '', True])
        await pg.evaluate("() => { window.confirm = yes; dir.requestPermission = async () => 'denied' }")   # Chrome's prompt, answered no
        await set_border(20); await press('ControlOrMeta+s'); await pg.wait_for_function("$('readout').dataset.said"); not_saved = [await said(), await dot()]
        await pg.evaluate("say('')"); await pg.evaluate("deleteCollage('Take 2.pz.json', document.createElement('div'))")
        check('Chrome not allowed to change files: ⌘S says it’s not saved, the dot stays; × on a collage, that it’s not deleted, and it isn’t',
              [not_saved[0].startswith('Not saved'), not_saved[1], (await said()).startswith('Not deleted'), bool(await file_text('Take 2'))], [True] * 4)
        await pg.evaluate("delete dir.requestPermission"); await open_collages_dialog(); await open_collage('Take 1.pz.json')
        await hold_photos()
        async with pg.expect_download() as download:
            await pg.click('#export'); await pg.evaluate("say('Something else')"); over = await said(); await pg.evaluate("say('')"); again = await said()
            await file_menu('new'); await loaded(); still = await said()
            await pg.evaluate("decodePhoto = decodeNow; waiting.forEach(go => go())"); name = (await download.value).suggested_filename
        await pg.wait_for_function("!underWay.size")
        check('Export, another message meanwhile, then another collage: it still says it’s exporting till it’s done; the JPEG has the name of the collage exported',
              [over, again == still, again.startswith('Exporting'), name, (await said()).startswith('Exported')], ['Something else', True, True, 'Take 1.jpg', True])
        await open_collages_dialog(); await open_collage('Take 1.pz.json')
        await pg.evaluate("() => { window.alerted = []; window.alert = text => alerted.push(text) }")
        gone = await pg.evaluate("async () => { const key = collageNow().tiles.find(isPhoto).photo.key; await dir.removeEntry(key.slice(2)); return key }")
        await pg.click('#export'); await pg.wait_for_function("!$('notice').hidden && !$('export').disabled")
        check('Export with a photo gone from the folder: the notice names it, nothing’s exported, no alert', [gone in await pg.text_content('#notice span'), await said(), await pg.evaluate("alerted")], [True, 'Not exported', []])
        await pg.evaluate("""async () => { const dir = await (await navigator.storage.getDirectory()).getDirectoryHandle('left out', {create:true});
          for (const name of ['1.tiff', '2.tiff', '3.dng']) await dir.getFileHandle(name, {create:true}); window.showDirectoryPicker = async () => dir; }""")
        await file_menu('open-folder'); await loaded()
        noticed = '1 DNG, 2 TIFF' in await pg.text_content('#notice span'); await file_menu('new'); await loaded()
        check('a folder of only photos Chrome can’t show: the notice counts them by type, not "No photos"; so does an empty collage, as the sidebar',
              [noticed, await pg.inner_text('#start-left-out'), ('left out · ' + await pg.text_content('#start-left-out')).startswith(await pg.text_content('.folder'))], [True, '1 DNG, 2 TIFF not shown until converted to JPEG', True])
        await pg.evaluate("""async () => { const trip = await (await navigator.storage.getDirectory()).getDirectoryHandle('trip');
          await writeFile('5.HEIC', await (await trip.getFileHandle('photo 1.jpg')).getFile());
          for (const name of ['6.HEIC', '7.HEIC']) await dir.getFileHandle(name, {create:true}); }""")
        await pg.click('#refresh'); await pg.wait_for_function("!$('refresh').disabled && allThumbnails()[0]?.firstChild.width !== 300")
        check('HEIC photos are photos as any other, not counted; a JPEG named .HEIC has its thumbnail drawn even where HEIC can’t be decoded',
              await pg.evaluate("[allThumbnails().map(thumbnail => [thumbnail.key, thumbnail.firstChild.width !== 300]), document.querySelector('.folder').textContent]"),
              [[['./5.HEIC', True], ['./6.HEIC', False], ['./7.HEIC', False]], 'left out · 1 DNG, 2 TIFF not shown'])
        noticed = await pg.evaluate("""async () => { const notices = [], [, ...unreadable] = allThumbnails();
          for (const list of [unreadable.slice(0, 1), unreadable]) { clearNotice(); await dropPhotos(list.map(({ key }) => key), { zone: 'tray' }); notices.push($('notice').firstChild.textContent); }
          await writeFile('Unreadable.pz.json', JSON.stringify(inPlaces({ rows: [unreadable.map(thumbnail => photoEntry(thumbnail.key))] })));
          clearNotice(); closeCollage(); await whileBusy('loading', '', () => openCollage('Unreadable.pz.json')); return [...notices, $('notice').firstChild.textContent, tray.children.length]; }""")
        check('photos that can’t be read, dropped (one, then two) or in a collage opened: one line for them all, nothing placed',
              ['6.HEIC' in noticed[0], *['2 photos' in notice and len(notice.splitlines()) == 1 for notice in noticed[1:3]], noticed[3]], [True, True, True, 0])
        faulty = await pg.evaluate("""async () => { const opened = [], place = { x: 0, y: 0, w: 1, h: 1 }, { settings, ...rest } = newCollage();
          for (const plan of [{ ...rest, tiles: [{ ...photoEntry('./5.HEIC'), place }] }, { ...rest, settings, tiles: [{ ...photoEntry('./5.HEIC'), place: { ...place, w: 0 } }] }]) {   // one with no settings; a tile with no width
            await writeFile('Faulty.pz.json', JSON.stringify(plan));
            clearNotice(); await replaceCollage('Faulty.pz.json'); opened.push([$('notice').textContent.includes('Faulty.pz.json'), allTiles(collageNow()).length, collageFile]); }
          return opened }""")
        check('a collage file with a mistake in it: the notice says it can’t be read, and a new collage starts', faulty, [[True, 0, '']] * 2)
        await pg.evaluate("restore(inPlaces({ rows: [[photoEntry('./6.HEIC'), photoEntry('./gone.HEIC')]] }))")
        check('a collage with a photo that can’t be read: its note says so, not that it’s gone; one that’s gone, that it is',
              await pg.evaluate("collageNow().tiles.map(tile => [`can't be read`, 'no longer'].map(words => tile.html.includes(words)))"), [[True, False], [False, True]])

        # A photo that's missing, back, damaged, then mended, ↻ clicked each time: its entry in the layout, and every tile's place
        stood_for = await pg.evaluate("""async () => {
          const canvas = new OffscreenCanvas(800, 1200); canvas.getContext('2d').fillRect(0, 0, 800, 1200); const jpeg = await canvas.convertToBlob({type:'image/jpeg'});
          const places = () => tileElements().flatMap(el => { const r = el.getBoundingClientRect(); return [r.width, r.height]; });
          const savedEntry = () => { const { place, ...item } = JSON.parse(layout()).tiles[1]; return item }, shown = () => [collageNow().tiles[1].photo?.key ?? collageNow().tiles[1].html.split('\\n')[1], places().every((size, i) => Math.abs(size - before[i]) < 1)];
          closeCollage(); await openCollage('');
          const cleared = $('notice').hidden, photo = photoEntry('./back.jpg', { ratio: 0.6667, crop: { x: 0.1, y: 0.2, w: 0.8, h: 0.5 } });
          await screenCopyOf('./5.HEIC'); restore(inPlaces({ rows: [[photoEntry('./5.HEIC'), photo]] }));
          const kept = JSON.stringify(savedEntry()) === JSON.stringify(photo);
          trimAll();   // resized while it's missing
          const before = places(), resized = layout(), seen = [];
          restore(JSON.parse(resized)); seen.push(shown());
          for (const data of [jpeg, 'damaged', jpeg]) { await writeFile('back.jpg', data); await $('refresh').onclick(); await document.activeViewTransition?.finished; seen.push(shown()); }
          return [cleared, kept, savedEntry().crop, seen, isTrimmedNow(collageNow().tiles[1])];
        }""")
        check('a photo that’s missing or damaged keeps its place in the layout, its crop and what it’s resized to; ↻ shows it again once it can; opening a collage closes the notice', stood_for,
              [True, True, {'x': 0.1, 'y': 0.2, 'w': 0.8, 'h': 0.5}, [['is no longer in the folder', True], ['./back.jpg', True], ["can't be read", True], ['./back.jpg', True]], True])

        # ── Photos moved, renamed, put back ── Each photo is a JPEG with bytes added at its end (which change nothing it shows), so
        # each is a length of its own: photo(1), photo(2)…. A collage opened from a file: its tiles, those selected, how many photos the
        # notice says were found, whether there's a change to save
        await pg.evaluate("""async () => {
          const canvas = new OffscreenCanvas(800, 600); canvas.getContext('2d').fillRect(0, 0, 800, 600); const jpeg = await canvas.convertToBlob({type:'image/jpeg'});
          window.photo = added => new Blob([jpeg, 'x'.repeat(added)]);
          window.opened = async plan => {   // (no plan: the file as it is)
            if (plan) await writeFile('Found.pz.json', JSON.stringify(inPlaces(plan)));
            await replaceCollage('Found.pz.json');
            return { tiles: collageNow().tiles.map(tileName), selected: allTiles(collageNow()).filter(({ id }) => selection.includes(id)).map(tileName), found: parseInt($('notice').textContent.match(/(\\d+) photos? had moved/)?.[1] ?? 0), unsaved: isUnsaved() };
          };
        }""")
        first, saved_again, in_tray_only = await pg.evaluate("""async () => {
          const names = ['renamed', 'moved', 'replaced', 'edited', 'deleted'], entries = names.map((name, i) => photoEntry(`./${name}.jpg`, { bytes: photo(i + 1).size }));
          await writeFile('beach.jpg', photo(1)); await writeFile('moved.jpg', photo(2), await dir.getDirectoryHandle('sub', {create:true}));
          await writeFile('replaced(2).jpg', photo(3)); await writeFile('replaced.jpg', photo(20)); await writeFile('edited.jpg', photo(21));
          const first = await opened({ rows: [entries] }); await saveCollage();
          return [first, await opened(), await opened({ rows: [[entries[3]]], tray: [entries[0]] })];
        }""")
        now_at = ['./beach.jpg', './sub/moved.jpg', './replaced(2).jpg', './edited.jpg', './deleted.jpg (missing)']
        check('a collage opened after its photos were renamed, moved to a subfolder, or replaced at their path by another photo: found by their length and selected, a notice, a change to save; one edited is still itself, one deleted has its note',
              first, {'tiles': now_at, 'selected': now_at[:3], 'found': 3, 'unsaved': True})
        check('…once saved, opened again: as saved, nothing to find', saved_again, {'tiles': now_at, 'selected': [], 'found': 0, 'unsaved': False})
        check('…one found that’s only in the tray: selected there', in_tray_only, {'tiles': ['./edited.jpg'], 'selected': ['./beach.jpg'], 'found': 1, 'unsaved': True})
        put_back = await pg.evaluate("""async () => { const missing = await opened({ rows: [[photoEntry('./deleted.jpg', { bytes: photo(5).size })]] }); await writeFile('deleted.jpg', photo(5));
          return [missing, await opened()].map(({ tiles, found }) => [tiles[0], found]) }""")
        check('a photo put back where it was: shown when the collage is opened again, without ↻', put_back, [['./deleted.jpg (missing)', 0], ['./deleted.jpg', 0]])
        kept = await pg.evaluate("""async () => { const before = allThumbnails(), { tiles } = await opened({ rows: [[photoEntry('./beach.jpg', { bytes: photo(1).size })]] });
          return [tiles, before.length > 0, before.every(thumbnail => thumbnail.isConnected)] }""")
        check('a collage opened with every photo there: the sidebar’s thumbnails kept, not loaded again', kept, [['./beach.jpg'], True, True])
        unreadable = await pg.evaluate("""async () => { const { values } = FileSystemDirectoryHandle.prototype, plan = { rows: [[photoEntry('./gone.jpg', { bytes: photo(1).size })]] }; let refused = 0;
          await dir.getDirectoryHandle('locked', {create:true});
          FileSystemDirectoryHandle.prototype.values = function () { if (this.name !== 'locked') return values.call(this); refused++; throw Error('locked'); };
          const searched = await opened(plan), skipped = refused; await setOpen(pickerItem('./locked/')); const listed = await opened(plan);
          FileSystemDirectoryHandle.prototype.values = values;
          return [searched.tiles, skipped > 0, listed.tiles, pickerItem('./locked/').textContent.endsWith("can't be read")] }""")
        check('a subfolder that can’t be read: passed over in finding a photo; its line clicked says so, and a collage still opens', unreadable, [['./beach.jpg'], True, ['./beach.jpg'], True])

    async def picker_checks():
        async def tray_holds(n): return n in await in_tray()
        # ── Picker ──
        async def out_and_back():
            box = await thumbnail(3).bounding_box(); await pg.mouse.move(box['x'] + 20, box['y'] + 20); await pg.mouse.down()
            await pg.mouse.move(box['x'] - 200, box['y'] + 20, steps=5); seen = await pg.evaluate("[!!$('ghost'), !$('badge')]")
            await pg.mouse.move(box['x'] + 20, box['y'] + 20, steps=5); await pg.mouse.up()
            return seen
        await gesture('one thumbnail dragged out and back: a ghost follows it, no count; let go on the picker, nothing dropped',
                      out_and_back, lambda seen: awaited(seen, rows()), [[True, True], []], moves=False)
        await thumbnail(1).click(); await thumbnail(10).click(modifiers=['Shift']); await thumbnail(5).click(); await thumbnail(8).click(modifiers=['Shift']); from_5 = await selection()
        await press('Escape'); await thumbnail(8).click(modifiers=['Shift']); from_none = await selection()
        await thumbnail(1).click(); await thumbnail(10).click(modifiers=['Shift']); ranged = await pg.text_content('#picker-count')
        await thumbnail(10).click(modifiers=['ControlOrMeta']); out = await pg.text_content('#picker-count'); await thumbnail(10).click(modifiers=['ControlOrMeta'])
        check('Shift-click selects a range, from the last one clicked, selected already or not, or with nothing selected just the one; ⌘-click takes one out, and puts it back', [from_5, from_none, ranged, out, await pg.text_content('#picker-count')],
              [keys(5, 6, 7, 8), keys(8), '10 photos · 10 selected', '10 photos · 9 selected', '10 photos · 10 selected'])
        box = await pg.locator('main').bounding_box(); middle = (box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
        drag_limit = await pg.evaluate("dragLimit"); await pg.evaluate("dragLimit = 3")
        await gesture('more than the limit: the badge gives their count, the no-entry cursor and a label why; nothing is dropped',
                      lambda: drag(thumbnail(1), *middle, during=lambda: pg.evaluate("[$('badge').textContent, " + CURSOR + " === 'not-allowed', $('pointer-label').textContent.includes(dragLimit)]")),
                      lambda seen: awaited(seen, rows()), [['10 photos', True, True], []], moves=False, selected=keys(*range(1, 11)))
        await pg.evaluate("limit => dragLimit = limit", drag_limit)
        async def all_placed(_): return [sorted(await in_collage()), await used()]
        await gesture('the selection dragged in: all 10 in rows, marked used in the picker', lambda: drag(thumbnail(1), *middle),
                      all_placed, [list(range(1, 11)), 'u' * 10], moves=True)
        shown_thumbnails = lambda: pg.evaluate("allThumbnails().filter(thumbnail => thumbnail.checkVisibility()).length")
        hidden_used = [await shown_thumbnails(), await pg.text_content('#picker-count')]; await pg.click('#show-used')
        check('Show used (off to start): none shown, the count says how many are used; on: all 10 shown',
              [*hidden_used, await shown_thumbnails()], [0, '10 photos · 10 used', 10])
        columns = lambda: pg.evaluate("getComputedStyle(picks).gridTemplateColumns.split(' ').map(parseFloat)")
        async def divider_by(dx):
            box = await pg.locator('#divider').bounding_box(); await drag_by(box['x'] + box['width'] / 2, box['y'] + 200, dx, 0); return await columns()
        start = await columns(); wide = await divider_by(-200); narrowed = await divider_by(200); mid = await divider_by(-20)
        sizes_now = lambda: pg.evaluate("[$('picker').offsetWidth, document.body.style.cssText, localStorage.sizes]"); sizes_were = await sizes_now()
        box = await pg.locator('#divider').bounding_box(); at = box['x'] + box['width'] / 2, box['y'] + 200
        await pg.mouse.move(*at); await pg.mouse.down(); await pg.mouse.move(at[0] + 60, at[1], steps=5); dragged_to = await sizes_now()
        await pg.keyboard.press('Escape'); await pg.mouse.move(at[0] + 90, at[1], steps=2); await pg.mouse.up()
        check('Esc while the divider is dragged: called off, its width as it was, on screen and as kept', [dragged_to[0] < sizes_were[0], await sizes_now()], [True, sizes_were])
        picker_state = lambda: pg.evaluate("[$('picker').offsetWidth, picks.checkVisibility(), collage.offsetWidth, localStorage.sizes.includes('--picker: 0px')]")
        strip = await pg.evaluate("parseFloat(getComputedStyle(document.body).getPropertyValue('--hidden-size'))")
        was = await picker_state(); await pg.locator('#divider').dblclick(); hidden = await picker_state()
        await pg.locator('#divider').dblclick(); back = [await columns() == mid, (await picker_state())[0] == was[0]]
        await divider_by(400); shut = (await picker_state())[:2]
        box = await pg.locator('#divider').bounding_box(); await drag_by(box['x'] + box['width'] / 2, box['y'] + 200, -200, 0)
        out = (await picker_state())[1]
        in_sidebar = lambda: pg.evaluate("[getComputedStyle(picks).gridTemplateColumns.split(' ').length, allThumbnails()[0].offsetWidth <= picks.clientWidth, allThumbnails()[0].offsetWidth]")
        async def little_by(dx):   # with room for one small thumbnail on a line
            await pg.evaluate("document.body.style.cssText = `--picker: ${2 * minThumbnail}px`"); before = await in_sidebar(); await divider_by(dx); after = await in_sidebar()
            return [before[0], after[0], after[1], before[2] - after[2] == dx]
        check('the sidebar with room for only one small thumbnail on a line, dragged a little wider or narrower: the thumbnail gets as much larger or smaller, none of it cut off', [await little_by(dx) for dx in (-10, 10)], [[1, 1, True, True]] * 2)
        await pg.evaluate("document.body.style.cssText = `--picker: ${innerWidth / 2}px`")
        large = await in_sidebar(); await pg.set_viewport_size({**window_size, 'width': window_size['width'] // 2}); await settle(); in_small = await in_sidebar()
        await pg.set_viewport_size(window_size); await settle()
        check('the window made smaller: the thumbnails shrink with the sidebar; then as it was: as large again', [in_small[1], in_small[2] < large[2], await in_sidebar()], [True, True, large])
        await pg.evaluate("document.body.style.cssText = localStorage.sizes = ''")   # as it opens, for the checks below
        check('the divider: dragged wider, one more thumbnail on a line; dragged back, as it was; double-click: hidden, a strip, the collage wider, kept so; '
              'double-click again: back as it was; dragged far right: hidden; the strip dragged out: shown',
              [len(wide) - len(start), narrowed == start,
               hidden[0] == strip, hidden[1], hidden[2] > was[2], hidden[3], back, shut, out],
              [1, True, True, False, True, True, [True, True], [strip, False], True])

        # ── ↻: a photo added, one in the collage removed, another edited (now 600×1200) ──
        await begin([[4, 6, 3], [2], [7, 8], [9, 10]], tray=[5, 1])
        edited, gone, taken = 2, 6, 3
        await tile(edited).scroll_into_view_if_needed(); await copy_drag(to_tray(tile(edited)))
        box_in_collage = lambda el: el.evaluate("el => { const r = el.getBoundingClientRect(), c = collage.getBoundingClientRect(); return [r.x - c.x, r.y - c.y, r.width, r.height].map(Math.round) }")   # in the collage
        was = await box_in_collage(tile(gone))
        await pg.evaluate("""async ([edited, gone]) => {
          const writePhoto = async (name, w, h) => { const canvas = new OffscreenCanvas(w, h); canvas.getContext('2d').fillRect(0, 0, w, h);
            await writeFile(name, await canvas.convertToBlob({type:'image/jpeg'})); };
          await writePhoto('photo 11.jpg', 800, 600); await writePhoto(`photo ${edited}.jpg`, 600, 1200); await dir.removeEntry(`photo ${gone}.jpg`);
        }""", [edited, gone])
        await pg.click('#refresh'); await pg.wait_for_function("$('readout').dataset.said?.startsWith('Read')"); await settle()
        note = tile_named(f'./photo {gone}.jpg (missing)')
        check('↻: the new photo in the picker; the removed one gone from it, a note in its place, as big, and the notice says so; the edited one redrawn, its copy too',
              [await thumbnail(11).count(), await thumbnail(gone).count(), await note.evaluate("({ tile }, gone) => tile.html.includes(`./photo ${gone}.jpg`)", gone), await box_in_collage(note) == was,
               await pg.is_visible('#notice') and '1' in await pg.text_content('#notice span'),
               await pg.evaluate(f"allTiles(collageNow()).filter(tile => tile.photo?.key === './photo {edited}.jpg').map(tile => tile.photo.ratio)")],
              [1, 0, True, True, True, [0.5, 0.5]])
        check('…the new photo selected, and only it', await selection(), keys(11))
        copy = pg.locator('#tray > .tile >> nth=0'); await copy.hover(); await copy.locator('.round-btn >> nth=0').click(); await settle()   # the copy taken out
        await note.scroll_into_view_if_needed(); box = await note.bounding_box(); await pg.mouse.click(box['x'] + box['width'] / 2, box['y'] + box['height'] * .7); before_note = await layout(); x, y = box['x'] + box['width'] - at_own_edge, box['y'] + box['height'] / 2
        await pg.mouse.move(x, y); await pg.mouse.down(); await pg.mouse.move(x - 2000, y, steps=4); await pg.mouse.up(); await settle()
        in_its_tray = await pg.evaluate("[...tray.children].filter(({ tile }) => tile.standsFor).length"); await press('ControlOrMeta+z'); await settle()
        check('the note shrunk to nothing goes to the tray, as with its ×; undo brings it back', [in_its_tray, await layout() == before_note], [1, True])
        # A photo of the collage dropped on the note, with Option and without: whether they've traded places, and the others are where they were, and all keep their shapes
        await note.scroll_into_view_if_needed(); box = await note.bounding_box(); traded, beside = [], 4
        spots_were = await pg.evaluate("spotsNow()"); ids = [await el.evaluate("el => el.tile.id") for el in (tile(beside), note)]
        for step in (with_alt, lambda step: step):
            await step(drag(tile(beside), box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)); await settle()
            traded.append(await pg.evaluate("""([were, [photo, note]]) => { const now = spotsNow(), traded = { [photo]: note, [note]: photo };
              return [now.length === were.length && were.every(({ id }) => isSamePlace(oneWith(now, id), oneWith(were, traded[id] ?? id))),
                      were.every(({ id, shape }) => Math.abs(oneWith(now, id).shape - shape) < 1e-3)] }""", [spots_were, ids]) + [await rows()])
            await press('ControlOrMeta+z'); await settle()
        swapped = [[{beside: gone, gone: beside}.get(n, n) for n in row] for row in await rows()]
        check('a photo of the collage dropped on the note: they trade places, as any two tiles; with Option, each fits the other’s and nothing else moves; without, all keep their shapes',
              [traded, await layout() == before_note], [[[True, False, swapped], [False, True, swapped]], True])
        k = (await in_tray())[-1]; was = await rows(); await note.scroll_into_view_if_needed(); box = await note.bounding_box()
        await gesture('a tile from the tray dropped on the note takes its place; the note goes, not to the tray',
                      lambda: drag(tile(k), box['x'] + box['width'] / 2, box['y'] + box['height'] / 2),
                      lambda _: awaited(note.count(), rows(), tray_holds(k)),
                      [0, [[k if n == gone else n for n in row] for row in was], False], moves=True)

        # ── × on a thumbnail: it, or the selection's photos not in use, zapped (in the layout); Show: hidden, ↺ ──
        spare = (await in_tray())[0]
        await gesture('× in the tray: its thumbnail, its photo no longer in use, the selection, in the picker', lambda: remove(spare),
                      lambda _: tray_holds(spare), False, moves=True, selected=keys(spare))
        for n in (11, taken): await thumbnail(n).click(modifiers=['ControlOrMeta'])
        await thumbnail(11).hover(); await thumbnail(11).locator('.round-btn').click()
        zapped = [await thumbnail(n).is_visible() for n in (11, spare, taken)]; in_layout = json.loads(await layout())['zapped']
        await pg.click('#show-zapped'); await thumbnail(11).hover(); await thumbnail(11).locator('.round-btn').click()
        visible = [await thumbnail(n).is_visible() for n in (11, spare)]
        await press('ControlOrMeta+z'); undone = json.loads(await layout())['zapped']; await pg.click('#show-zapped')
        both = sorted(keys(11, spare))
        check('× on a selected thumbnail: the selection’s photos not in use zapped, kept in the layout; one in '
              'use stays; Show: hidden, ↺: one shown again; ⌘Z zaps it again; the count says how many',
              [zapped, in_layout, visible, undone, '· 2 hidden' in await pg.text_content('#picker-count')],
              [[False, False, True], both, [True, True], both, True])

        # ── Folders: a subfolder read when opened; Shift-click passes over folder lines; folded, its thumbnails hidden and
        # unselected; ↻ opens the folder of a photo in use ──
        party, thumbnail21 = pg.locator('.folder >> nth=1'), pg.locator('.thumbnail[data-name="./party/photo 21.jpg"]')
        unread = await thumbnail21.count(); await party.click(); await settle(); opened = await thumbnail21.is_visible()
        await thumbnail21.click(); await thumbnail(taken).click(modifiers=['Shift'])
        across = [await pg.locator('.folder.selected').count(), await selection()]
        await party.click()
        folded = [await thumbnail21.is_visible(), await selection()]
        await party.click(); await settle(); await press('Escape'); await thumbnail21.scroll_into_view_if_needed(); await to_tray(thumbnail21); await party.click()
        await pg.click('#refresh'); await pg.wait_for_function("$('readout').dataset.said?.startsWith('Read')"); await settle()
        check('a subfolder: read when opened; Shift-click across its line leaves the line out; folded, its thumbnail hidden '
              'and unselected; its photo in the tray by its key; ↻ opens its folder again',
              [unread, opened, across[0], './party/photo 21.jpg' in across[1], folded[0], './party/photo 21.jpg' in folded[1],
               '"./party/photo 21.jpg"' in await layout(), await party.evaluate("folder => folder.matches('.open')")],
              [0, True, 0, True, False, False, True, True])
        await press('Escape')

        await begin([[4, 3]])
        await thumbnail(7).click(); await file_menu('new'); await loaded()
        check('New collage leaves nothing selected',
              await selection(), [])
        panel_sizes = lambda: pg.evaluate("[$('picker').offsetWidth, tray.offsetHeight]")
        await divider_by(-300); box = await pg.locator('#tray-edge').bounding_box(); await drag_by(box['x'] + 100, box['y'] + box['height'] / 2, 0, -200); set_to = await panel_sizes()
        await pg.set_viewport_size({'width': 600, 'height': 400}); await settle(); smaller = await panel_sizes()
        await pg.set_viewport_size(window_size); await settle()
        check('the window made small, then as it was: the sidebar and the tray smaller, then the sizes they were set to', [[a < b for a, b in zip(smaller, set_to)], await panel_sizes()], [[True, True], set_to])

    async def layout_checks():
        aligned = lambda: pg.evaluate(ALIGNED)
        async def arrange(spec):   # the collage as rows of these photos (a list in a row: a stack of rows), as rows() gives it
            await pg.evaluate("""spec => { const c = n => allTiles(collageNow()).find(tile => tile.photo?.key === `./photo ${n}.jpg`);
                const plan = rows => rows.map(row => row.map(item => Array.isArray(item) ? { stack: plan(item) } : entryOf(c(item), collageNow().settings)));
                restoreInView(inPlaces({ ...JSON.parse(layout()), rows: plan(spec) })) }""", spec)
        async def arrange_between(edges):   # or each photo between four edges, [left, right, top, bottom]: the collage's 0 to 3, any other numbers its own
            await pg.evaluate("""edges => { const spots = edges.map(([n, left, right, top, bottom]) => { const tile = tileCalled(`./photo ${n}.jpg`); return { id: tile.id, shape: cropShape(tile), left, right, top, bottom } });
                change(withSpots(collageNow(), finished(settled(spots, gapNow()), gapNow()), { viewOf: tile => ({ centeredOn: middleOf(tile.crop) }) })); restoreInView(JSON.parse(layout())) }""", edges)
        same_box = lambda a, b: all(round(a[k]) == round(b[k]) for k in a)   # two bounding boxes, to the pixel
        await begin([[1, 2, 3], [4, 5], [6, 7, 8], [9, 10]])
        # ── Dragging ──
        for dragged, onto, rows_made in [((1, 2, 3), 4, [[1, 2, 3]]), ((4, 5, 6), 1, [[4, 5], [6]])]:
            box = await tile(onto).bounding_box()
            async def drag_all():
                await pg.evaluate(f"numbers => {{ setSelection(collageNow().tiles.filter(tile => numbers.includes(({NUMBER})(tile))).map(({{ id }}) => id)); draw() }}", dragged)
                return await with_shift(drag(tile(dragged[0]), box['x'] + box['width'] / 2, box['y'] + box['height'] - at_line, during=pointer_label))
            async def rows_after(label): return [label, [row for row in await rows() if set(row) <= set(dragged)]]
            await gesture(f'{len(dragged)} tiles dropped under a row, with Shift: its label says whether they make one row or more',
                          drag_all, rows_after, ['New row' if len(rows_made) == 1 else 'New rows', rows_made], moves=True)
            await press('ControlOrMeta+z')
        tall = round((await tile(5).bounding_box())['height'])
        async def after_5(seen): row = next(row for row in await rows() if 5 in row); return [*seen, row[row.index(5) + 1]]
        await gesture('beside 5: a bar as tall as 5, a ghost following; then 1 is right after 5',
                      lambda: drag_onto(1, 5, during=lambda: asyncio.gather(marker(), pg.evaluate("!!$('ghost')"))), after_5, [f'down {tall}', True, 1], moves=True)
        box = await tile(2).bounding_box(); row_width = round((await row_box(0))['width'])
        async def under_2(seen): before = await rows(); i = next(i for i, row in enumerate(before) if 2 in row); return [seen, before[i + 1]]
        await gesture('the bottom of 2 with Shift: a bar across the collage; then 4 alone in a new row there',
                      lambda: with_shift(drag(tile(4), box['x'] + box['width'] / 2, box['y'] + box['height'] - at_line)), under_2, [f'across {row_width}', [4]], moves=True)

        # ── Stacks: 4 dropped under 2 makes them a stack, and the rest of the row spans its two rows ──
        plain = await layout(); box = await tile(2).bounding_box()
        async def stacked(seen): return [seen, any([[2], [4]] in row for row in await rows())]
        await gesture('on the bottom edge of 2 (its own): a bar as wide as 2; then 2 and 4 stacked; the row’s tiles as tall as the stack',
                      lambda: drag(tile(4), box['x'] + box['width'] / 2, box['y'] + box['height'] - at_own_edge), stacked, [f'across {round(box["width"])}', True], moves=True)
        box = await tile(4).bounding_box(); tall = round((await row_box(next(i for i, row in enumerate(await rows()) if [[2], [4]] in row)))['height'])
        async def beside_stack(seen): row = next(row for row in await rows() if [[2], [4]] in row); return [seen, row[row.index([[2], [4]]) + 1]]
        await gesture('the right edge of 4 (the stack’s edge) with Shift: a bar the whole row’s height; then 5 right after the stack, as tall',
                      lambda: with_shift(drag(tile(5), box['x'] + box['width'] - at_line, box['y'] + box['height'] / 2)), beside_stack, [f'down {tall}', 5], moves=True)
        b2, b4, b5 = [await tile(n).bounding_box() for n in (2, 4, 5)]
        async def stack_resized(_):
            a2, a4, a5 = [await tile(n).bounding_box() for n in (2, 4, 5)]
            return [round(a2['height'] - b2['height']), round(b4['height'] - a4['height']), same_box(a5, b5)]
        await gesture('the edge between 2 and 4, in the stack, dragged 30 px down: 2 that much taller, 4 shorter; 5 beside them as it was',
                      lambda: drag_by(b2['x'] + b2['width'] / 2, (b2['y'] + b2['height'] + b4['y']) / 2, 0, 30), stack_resized, [30, 30, True], moves=False)
        for _ in range(3): await press('ControlOrMeta+z')   # back to the plain rows
        top = await rows(); n = top[0][-1]; await arrange([[[top[0][:-1], top[1]], n], *top[2:]])   # n beside a stack of the first two rows
        await pg.evaluate(f"elements.get({ROWS}[1][0].id).scrollIntoView({{ block: 'center' }})"); await settle()
        # Stacks in stacks: 5 beside 4 in 3's stack, then 1 on the top of 5; the row under 1 (two stacks in) resized
        await drag_onto(5, 4); await drag_onto(1, 5, 'top'); nested = (await rows())[0]
        box1 = await tile(1).bounding_box(); await drag_by(box1['x'] + box1['width'] / 2, box1['y'] + box1['height'] + await border_middle(), 0, 20)
        grew = round((await tile(1).bounding_box())['height'] - box1['height']); lined_up = await aligned()
        async def two_stacks(_): return [nested, grew, lined_up, (await rows())[0]]
        await gesture('stacks in stacks: 1 on the top of 5 in a stack’s row stacks with just 5; the row under 1 resizes, all still lined up; '
                      '6 under the spanning tile: two stacks side by side', lambda: drag_onto(6, n, 'bottom'), two_stacks,
                      [[[[2], [4, [[1], [5]]]], n], 20, True, [[[2], [4, [[1], [5]]]], [[n], [6]]]], moves=True)
        await restore_to(plain); await settle()
        m = top[1][-1]; await tile(m).scroll_into_view_if_needed()   # in the second row: its top edge resizes
        box, x_shown = await tile(m).bounding_box(), lambda: tile(m).locator('.round-btn >> nth=0').is_visible(); x, _ = await point_at_x(tile(m))
        async def shown_at(y): await pg.mouse.move(x, y); return [await x_shown(), await pg.evaluate(CURSOR)]
        seen = [await shown_at(box['y'] + at_line), await shown_at((await point_at_x(tile(m)))[1]), await shown_at(box['y'] + box['height'] / 2)]
        await gesture('a tile’s × shows near its top, not on its edge there, which lights up, nor lower down; a click moves it to the tray',
                      lambda: press_x(tile(m)), lambda _: awaited(seen, in_tray()), [[[False, 'ns-resize'], [True, ''], [False, 'grab']], [m]], moves=True, selected=[m])   # ('': the button's own cursor)
        await press('ControlOrMeta+z')

        # ── Labels and sizes ──
        await arrange([[[[1], [2]], 3, 9], [4, 5, 6], [7, 8]])
        async def labels_at(n, side):   # 8 dragged over tile n's `side`: with Shift, for the edge of the row or stack it's part of, then without, for its own
            box = await tile(n).bounding_box(); grabbed = await tile(8).bounding_box(); seen = []
            await pg.mouse.move(grabbed['x'] + 60, grabbed['y'] + 60); await pg.mouse.down()
            point = (box['x'] + at_line, box['y'] + box['height'] / 2) if side == 'left' else (box['x'] + box['width'] / 2, box['y'] + at_line)
            for step in (with_shift, lambda label: label): await pg.mouse.move(*point, steps=3); seen.append(await step(pointer_label()))
            await pg.mouse.move(grabbed['x'] + 60, grabbed['y'] + 60, steps=3); await pg.mouse.up(); await settle(); return seen
        (stack, in_stack), (across, _), (beside, own), (row, above) = await labels_at(1, 'left'), await labels_at(3, 'left'), await labels_at(5, 'left'), await labels_at(5, 'top')
        check('dragged over a tile’s edges, with Shift or not, the label tells beside its stack (the same from the tile across the border) from beside the tile, and a new row from above it; in a plain row, beside is one thing',
              [across == stack != in_stack, in_stack == beside == own, row != above, all((stack, own, row, above))], [True] * 4)
        # A drop on a divider goes along all that dragging it would move, whatever the layout: a grid (1 twice, for its shape), one beside a tile, tiles interlocked, rows with nothing in line
        here, not_alike, tried = await layout(), [], []
        for spec in ([[1, 6], [8, 1], [7, 3]], [[1, 6, 8], [4]], [[[[1, 6], [8, 1]], 2], [3, 5]], [[[[1], [2]], 3, [[5], [4]]], [6, 7, 9]], [[1, 2, 3], [4, 5]]):
            await restore_to(here); await arrange(spec)   # (from all the photos: it keeps only those it has)
            tries, wrong = await pg.evaluate("""() => { const spots = spotsNow(), wrong = []; let tries = 0;
                for (const { id: at } of spots) for (const side of allSides) {
                  const edge = lineAt(at, side); if (!canResize(spots, edge) || isOuterEdge(spots, edge)) continue;
                  const resized = new Set(tileIdsOf(moveOf(spots, edge).resized)), of = collageNow().tiles.find(({ id }) => id === at), copy = newCopy(of), after = spotsOf(dropped(collageNow(), [copy], edge)), its = oneWith(after, copy.id), [start, end] = endsOf(side);
                  const beside = after.filter(spot => spot[start] < its[end] - toTheEye && spot[end] > its[start] + toTheEye && nearFar(isWide(side)).some(side => Math.abs(spot[side] - its[opposite[side]]) < toTheEye));
                  tries++; if (new Set(beside.map(({ id }) => id)).symmetricDifference(resized).size) wrong.push([tileName(of), side]) }
                return [tries, wrong] }""")
            tried.append(tries > 0); not_alike += wrong
        check('a tile dropped on a divider goes beside all the tiles that dragging the divider resizes, and no others, in any layout', [tried, not_alike], [[True] * 5, []])
        await restore_to(here); await arrange([[[[1, 6], [8, 1]], 2], [3, 5]]); await settle(); box = await tile(6).bounding_box(); x, y = box['x'] + at_line, box['y'] + box['height'] / 2
        laid_out = await layout(); seen = []
        for key in ('Control', 'Shift'):   # (Control: no key that changes anything here)
            await pg.keyboard.down(key); await pg.mouse.move(5, 5); await pg.mouse.move(x, y); bar = await marker(); beside = await drag(tile(2), x, y); await pg.keyboard.up(key)
            seen.append([beside == bar, (await rows())[0]]); await restore_to(laid_out); await settle()
        check('a tile dropped on a crossed divider: beside that tile only, or with Shift, beside all of it; its bar as long as the one to drag it', seen, [[True, [1, 2, 6]], [True, [[[1], [8]], 2, [[6], [1]]]]])
        await restore_to(here); await arrange([[4, 5], [6, 7, 8]]); await settle(); was = [await row_box(i) for i in (0, 1)]; await resize_row(1, -30); await settle(); now = [await row_box(i) for i in (0, 1)]
        check('the last row’s bottom edge dragged up: it’s that much lower, the collage too, and no spacer is left', [round(was[1]['height'] - now[1]['height']), same_box(was[0], now[0]), await aligned(),
              await pg.evaluate("collageNow().tiles.filter(isSpacer).length")], [30, True, True, 0])
        await restore_to(here); await settle()
        width_was = await pg.input_value('#collage-size-w'); await tile(1).hover(); label = await size_labels()
        await type_in('#collage-size-w', 4000); await pg.keyboard.press('Enter'); await shut_menus(); await settle(); wider = await size_labels()   # the pointer still on 1
        true_size = await tile(1).evaluate("tile => { const r = tile.getBoundingClientRect(), scale = collageNow().settings.size.width / collage.getBoundingClientRect().width; return `${Math.round(r.width * scale)} × ${Math.round(r.height * scale)} px` }")
        await type_in('#collage-size-w', width_was); await pg.keyboard.press('Enter'); await shut_menus()
        await arrange([[4, 5], [6, 7, 8, 9], [2, 3, 1]]); await pg.mouse.move(1, 1); await settle()
        check('the tile under the pointer gives its size, the new one when the JPEG’s width is changed; the collage laid out anew, the tile elsewhere: no size left on it',
              [list(label), wider == label, wider, await size_labels()], [keys(1), False, {'./photo 1.jpg': true_size}, {}])
        # ── A tile's own edge: pulled in, it leaves a spacer; pushed out, it spans ──
        await arrange([[1, 2, 3], [4, 5], [6, 7]]); await pg.evaluate("main.scrollTo(0, 0)"); await settle()
        async def places():   # each photo's [left, top, right, bottom] on the page, and the spacers'; whether they fill it
            return await pg.evaluate(f"""() => {{ const spots = spotsNow(), sides = list => list.map(({{ left, top, right, bottom }}) => [left, top, right, bottom].map(side => +side.toFixed(3)));
                const photos = spots.filter(spot => !spot.isSpacer); return [Object.fromEntries(photos.map(spot => [({NUMBER})(elements.get(spot.id).tile), sides([spot])[0]])), sides(spots.filter(spot => spot.isSpacer)), fills(spots)] }}""")
        async def own_edge_drag(n, side, dx, dy, steps=8):   # the label pointed at, and as it's let go; the sizes shown then
            await select_for_edges(n); x, y = await on_own_edge(n, side); await pg.mouse.move(5, 5); await pg.mouse.move(x, y); pointed = await pointer_label()
            await pg.mouse.down(); await pg.mouse.move(x + dx, y + dy, steps=steps); label, sizes = await pointer_label(), await pg.evaluate("collage.querySelectorAll('.resizing').length"); await pg.mouse.up(); await settle()
            return pointed, label, sizes
        async def saved_as_is(): return await pg.evaluate("savedTextOf(collageFrom(JSON.parse(layout()), photoNow)) === layout()")
        changed = lambda was, now: {int(n) for n in now if now[n] != was.get(n)}
        thin_spacers = await pg.evaluate('''() => { const text = layout(), got = [];   // the bottom edge of 2, then the right edge of 3, which is the collage's
            for (const [i, side] of [[1, 'bottom'], [2, 'right']]) for (const times of [.8, 1.2]) {
              moveEdge({ at: collageNow().tiles[i].id, side, ofTile: true, chosen: [] }, -times * minSpacer);
              const now = layout(), spacers = collageNow().tiles.filter(isSpacer).length, whole = fills(spotsNow()) && boundsOf(spotsNow()).right === 1; restore(JSON.parse(now)); got.push([spacers, whole, layout() === now]); restore(JSON.parse(text)) }
            return got }''')
        check('a spacer a little thinner than the least closes up, a little thicker stays; the collage as wide as it was; saved and opened, the same', thin_spacers, [[0, True, True], [1, True, True]] * 2)
        (was, _, _), labels = await places(), []
        async def pulled_in(seen):
            now, spacers, filled = await places(); labels.append(seen[:2]); left, top, right, bottom = was['2']
            return [changed(was, now), spacers == [[left, now['2'][3], right, bottom]], now['2'][:3] == [left, top, right], now['2'][3] < bottom, filled, seen[2], await saved_as_is()]
        await gesture('a tile’s own bottom edge pulled up: only it gets shorter, a spacer under it; its neighbors stay; saved and opened, the same', lambda: own_edge_drag(2, 'bottom', 0, -80), pulled_in, [{2}, True, True, True, True, 1, True], moves=False, selected=[2])
        with_spacer = (await places())[0]; spacer = pg.locator('#collage .spacer'); n_photos = (await readout())[0].split(', ')[0]
        async def spacer_drop(source, key=None):   # onto the first spacer's middle, with that key held; the marker seen
            box = await spacer.first.bounding_box()
            if key: await pg.keyboard.down(key)
            seen = await drag(source, box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
            if key: await pg.keyboard.up(key)
            return seen
        shapes = lambda: pg.evaluate(f"Object.fromEntries(collageNow().tiles.filter(tile => !isSpacer(tile)).map(tile => [({NUMBER})(tile), currentShapeNow(tile)]))"); shapes_were = await shapes()
        async def in_spacer(n, seen):   # under 2, where the spacer was; its crop all there; the others' shapes kept; how many spacers
            now, spacers, filled = await places(); return [seen, [now[str(n)][i] for i in (0, 1, 2)] == [now['2'][i] for i in (0, 3, 2)], await tile(n).evaluate("({ tile }) => !isTrimmedNow(tile)"),
                    all(abs(shape / shapes_were[k] - 1) < 1e-3 for k, shape in (await shapes()).items() if k != str(n)), len(spacers), filled, await saved_as_is()]
        async def filled_by(n, others):
            now, spacers, filled = await places(); return [spacers, now[str(n)] == [with_spacer['2'][0], with_spacer['2'][3], with_spacer['2'][2], was['2'][3]], changed(with_spacer, now) - {n} == others, filled]
        await gesture('a photo dropped on the spacer replaces it, as it would a tile: all its crop there, the others adjust, their shapes kept', lambda: spacer_drop(thumbnail(8)), lambda seen: in_spacer(8, seen), ['ring', True, True, True, 0, True, True], moves=True)
        await press('ControlOrMeta+z')
        await gesture('…with Option: it fills it, cropped to it', lambda: spacer_drop(thumbnail(8), 'Alt'), lambda seen: awaited(seen, filled_by(8, set())), ['ring', [[], True, True, True]], moves=True)
        await press('ControlOrMeta+z')
        await gesture('a tile of the collage dropped on it: the same, a spacer in its old place', lambda: spacer_drop(tile(7)), lambda seen: in_spacer(7, seen), ['ring', True, True, True, 1, True, True], moves=True)
        await press('ControlOrMeta+z')
        async def swapped_with_spacer(seen): now, spacers, filled = await places(); return [seen, spacers == [with_spacer['7']], (await filled_by(7, set()))[1], changed(with_spacer, now), filled]
        await gesture('…with Option: the two swap', lambda: spacer_drop(tile(7), 'Alt'), swapped_with_spacer, ['ring', True, True, {7}, True], moves=True)
        await press('ControlOrMeta+z')
        async def above_it(seen): now, spacers, filled = await places(); return [seen, len(spacers), spacers[0][3] == now['2'][1], abs((await shapes())['2'] / shapes_were['2'] - 1) < 1e-3, filled]
        await pg.evaluate("main.scrollTo(0, 0)")   # (⌘Z scrolled to 7)
        await gesture('the tile right beside it dropped on it: they swap too, its shape kept', lambda: spacer_drop(tile(2)), above_it, ['ring', 1, True, True, True], moves=True)
        await press('ControlOrMeta+z')
        await gesture('…let go just inside its own edge, by the spacer: nothing changes', lambda: drag_onto(2, 2, 'bottom'), lambda seen: awaited(seen, places()), ['', [with_spacer, [[with_spacer['2'][0], with_spacer['2'][3], with_spacer['2'][2], was['2'][3]]], True]], moves=False)
        await press('Escape'); tray_was = await in_tray()
        async def border_past_spacer(past):   # the border under 1 and the spacer, dragged up by the spacer's height and `past` px
            box, gap = await tile(1).bounding_box(), (await spacer.first.bounding_box())['height']; x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] - at_line
            await pg.mouse.move(x, y); await pg.mouse.down(); await pg.mouse.move(x, y - gap - past, steps=3); await pg.mouse.up(); await settle()
        async def spacer_gone(_): now, spacers, filled = await places(); return [spacers, now['1'][3] == now['2'][3], now['2'][3] < with_spacer['2'][3], filled]
        to_photo = await pg.evaluate("collageNow().settings.collageBorder * boxOf($('collage')).w")   # (between the spacer and the photo above it, the border)
        await gesture('a border dragged over a spacer, about as far as the photo above it: the spacer’s gone, the border level with that photo', lambda: border_past_spacer(to_photo + 2), spacer_gone, [[], True, False, True], moves=False)
        await press('ControlOrMeta+z')
        await gesture('…dragged on, it trims that photo', lambda: border_past_spacer(to_photo + 30), spacer_gone, [[], True, True, True], moves=False)
        await press('ControlOrMeta+z')
        # An edge under spacers of different depths, three photos over it or beside them: at the collage's bottom, then with a photo under it. Dragged
        # up past both photos over it: they're trimmed to it, the bar with it to the end; and down: only the spacers get taller
        for where, under in (('the collage’s bottom', False), ('an edge in a stack', True)):
            async def by_spacers(way):
                x, y, one = await pg.evaluate("""under => { const [a, b, c] = tileElements().map(({ tile }) => tile), spot = (tile, left, right, top, bottom) => ({ ...tile && spotOf(tile, collageNow().settings), left, right, top, bottom });
                  putSpots([spot(a, 0, .3, 0, .25), spot(null, 0, .4, .25, .3), spot(null, .3, .6, 0, .25), spot(null, .4, .6, .25, .3), spot(b, .6, 1, 0, .22), spot(null, .6, 1, .22, .3), ...under ? [spot(c, 0, 1, .3, .6)] : []], { added: [a, b, ...under ? [c] : []] });
                  main.scrollTo(0, 0); const { x, y, width } = collage.getBoundingClientRect(), spacer = shareBox(spotsNow().find(spot => spot.isSpacer && isLevel(spot.bottom, .3)), gapNow());
                  return [x + (spacer.x + spacer.w / 2) * width, y + (spacer.y + spacer.h) * width, width] }""", under)
                await settle(); y += await border_middle() if under else -1; start = await layout(); ends = "tileElements().map(({ tile: { sides } }) => allSides.map(side => +sides[side].toFixed(3)))"; were = await pg.evaluate(ends)
                await pg.mouse.move(5, 5); await pg.mouse.move(x, y); await pg.mouse.down(); await pg.mouse.move(x, y + way * .1 * one, steps=6)
                bars, now = await pg.evaluate("$('markers').children.length"), await pg.evaluate(ends); lowest = await pg.evaluate("Math.max(...spotsNow().filter(spot => spot.isSpacer).map(({ bottom }) => bottom)).toFixed(3)")
                await pg.mouse.move(x, y, steps=6); await pg.mouse.up(); await settle(); back = await layout() == start
                await press('ControlOrMeta+z'); trimmed = [[*sides[:3], float(lowest)] for sides in were[:2]]; return [bars, now[:2] == (trimmed if way < 0 else were[:2]), float(lowest), [now[2][2]] if under else [], back]
            seen = [await by_spacers(way) for way in (-1, 1)]
            check(f'{where} dragged up under spacers slides through them and trims the photos over them, dragged down it makes the spacers taller and no photo over it changes; dragged back, nothing has', [[*one[:2], one[2] < .22 if way < 0 else one[2] > .3, one[3] in ([], [one[2]]), one[4]] for way, one in zip((-1, 1), seen)], [[1, True, True, True, True]] * 2)
        # The collage's bottom dragged up over four spacers, to just past a line that's only between spacers: it's where the pointer is
        x, y, line = await pg.evaluate("""() => { const [a, b] = tileElements().map(({ tile }) => tile), spot = (tile, left, right, top, bottom) => ({ ...tile && spotOf(tile, collageNow().settings), left, right, top, bottom });
              putSpots([spot(a, 0, .5, 0, .2), spot(b, .5, 1, 0, .14), spot(null, .7, 1, .14, .3), spot(null, .5, .7, .14, .25), spot(null, .4, .5, .2, .25), spot(null, .4, .7, .25, .3), spot(null, 0, .4, .2, .3)], { added: [a, b] });
              main.scrollTo(0, 0); const spots = spotsNow(), line = spots.find(spot => isLevel(spot.bottom, .25)), { x, bottom, width } = collage.getBoundingClientRect();
              return [x + width / 5, bottom - 1, !!line && !spots.some(spot => !spot.isSpacer && (isLevel(spot.top, .25) || isLevel(spot.bottom, .25)))] }""")
        await settle(); past = 3 * await pg.evaluate("pxOnLayout()"); up = (.3 - .25 + past) / await pg.evaluate("pxOnLayout()")
        await pg.mouse.move(5, 5); await pg.mouse.move(x, y); await pg.mouse.down(); await pg.mouse.move(x, y - up, steps=6); await pg.mouse.up(); await settle()
        bottom = await pg.evaluate("boundsOf(spotsNow()).bottom"); caught = abs(bottom - .25) < past / 3
        check('an edge slid over a line that’s only between spacers doesn’t catch on it', [line, caught, abs(bottom - (.25 - past)) < past / 3], [True, False, True])
        await press('ControlOrMeta+z')
        await press('ControlOrMeta+z')   # and its layout
        async def close_spacer(): await press_x(spacer)
        async def closed(_): now, spacers, filled = await places(); return [spacers, sorted(now) == sorted(was), filled, (await in_tray())[1:] == tray_was, (await readout())[0] == n_photos]
        await gesture('× on a spacer: it goes to the tray, as any tile; every photo still there', close_spacer, closed, [[], True, True, True, True], moves=True, selected=['Spacer'])
        # A very low spacer
        await arrange([[1, 2, 3], [4, 5], [6, 7]]); await pg.evaluate("main.scrollTo(0, 0)"); await settle(); await own_edge_drag(2, 'bottom', 0, -12)
        await gesture('a photo dropped on a very low spacer: it replaces it, all its crop there', lambda: spacer_drop(thumbnail(8)), lambda seen: awaited(seen, spacer.count(), tile(8).evaluate("({ tile }) => !isTrimmedNow(tile)")), ['ring', 0, True], moves=True)
        await press('ControlOrMeta+z'); await press('Escape')
        # Spacers are neighbors as any other: they stay whatever's done to a tile beside them, and keep their shapes; Option-× leaves one
        await arrange([[1, 2, 3], [4, 5], [6, 7]]); await pg.evaluate("main.scrollTo(0, 0)"); await settle(); was = (await places())[0]
        spacer_shapes = lambda: pg.evaluate("spotsNow().filter(spot => spot.isSpacer).map(({ shape }) => shape)")
        async def after_x(_): now, spacers, filled = await places(); return [len(spacers), sorted(set(was) - set(now)), filled]
        await own_edge_drag(2, 'bottom', 0, -80); await own_edge_drag(2, 'right', -40, 0)   # pulled in from two sides: two spacers
        two_spacers = len((await places())[1])
        await gesture('× on a photo pulled in from two sides: only it goes; the two spacers, a rectangle now, are one', lambda: press_x(tile(2)), after_x, [1, ['2'], True], moves=True, selected=[2])
        await press('ControlOrMeta+z')
        async def can_restore(of): await point_at_x(of); return await of.locator('.restore-btn').is_enabled()
        shown = [await can_restore(tile(2)), await can_restore(tile(4))]
        shapes_kept = await spacer_shapes()
        async def whole_again(_): return [await tile(2).evaluate("({ tile }) => isTrimmedNow(tile)"), [abs(now / was - 1) < 1e-2 for now, was in zip(await spacer_shapes(), shapes_kept, strict=True)], await can_restore(tile(2))]
        await gesture('its ⤢, not grayed as it’s trimmed (on one that isn’t, it is): its whole crop again, both spacers still there, their shapes kept, and the ⤢ grayed', lambda: press_restore(2), whole_again, [False, [True, True], False], moves=False)
        await press('ControlOrMeta+z'); await press_x(tile(2)); shown.append(await can_restore(pg.locator('#tray > .tile >> nth=0'))); await press('ControlOrMeta+z')
        check('⤢ is grayed but on a trimmed tile in the collage: on one that isn’t, and in the tray', shown, [True, False, False])
        await gesture('moved to another row: the same', lambda: drag_onto(2, 7), after_x, [1, [], True], moves=True)
        await press('ControlOrMeta+z'); await press('ControlOrMeta+z'); await press('ControlOrMeta+z'); await press('Escape')
        # One is moved and copied as any tile: a photo in a row of its own, a spacer beside it, then on its other side, then on both; the photo cropped
        all_seven = await layout(); await arrange([[1, 2], [3]]); await pg.evaluate("main.scrollTo(0, 0)"); await settle()
        await pg.evaluate("place([newSpacer(collageNow().settings)], lineAt(collageNow().tiles[2].id, 'left'))"); await settle()
        spacer = pg.locator('#collage .spacer'); row = lambda: pg.evaluate("cut(spotsNow(), false).at(-1).map(spot => [!!spot.isSpacer, +(spot.right - spot.left).toFixed(3)])")
        row_was = await row()
        async def beside_3(source, side, key=None):
            box = await tile(3).bounding_box(); x = box['x'] + (at_line if side == 'left' else box['width'] - at_line)
            if key: await pg.keyboard.down(key)
            await drag(source, x, box['y'] + box['height'] / 2)
            if key: await pg.keyboard.up(key)
        async def row_now(_): return await row()
        async def drag_onto_spacer_edge(n): box = await spacer.bounding_box(); await drag(tile(n), box['x'] + box['width'] - at_line, box['y'] + box['height'] / 2)
        await gesture('a spacer dragged to the other side of the photo beside it: they trade sides, both the same size', lambda: beside_3(spacer, 'right'), row_now, row_was[::-1], moves=True)
        await gesture('…or the photo dragged to the other side of the spacer: the same', lambda: drag_onto_spacer_edge(3), row_now, row_was, moves=True)
        async def both_sides(_): now = await row(); return [[is_spacer for is_spacer, _ in now], abs(now[0][1] - now[2][1]) < .002]
        await gesture('⌘-dragged, a spacer is copied: one on each side of the photo, the same size', lambda: beside_3(spacer, 'right', 'ControlOrMeta'), both_sides, [[True, False, True], True], moves=True)
        async def crop_3(): await pg.evaluate("() => { const tile = tileCalled('./photo 3.jpg'); change(applied(collageNow(), withCrop(draftFrom(tile, collageNow().settings), { x: 0, y: 0, w: .5, h: 1 }))) }")
        await gesture('the photo between them cropped: both stay, one on each side', crop_3, both_sides, [[True, False, True], True], moves=False)
        async def one_wide(_): return [await row(), await in_tray()]
        await gesture('the photo between them taken out: they’re one, as wide as the row', lambda: press_x(tile(3)), one_wide, [[[True, 1]], [3, *await in_tray()]], moves=True, selected=[3])
        swapped = await pg.evaluate("""() => { const text = layout(), tile = collageNow().tiles[0], one = newSpacer(collageNow().settings), shapes = () => [tile.id, one.id].map(id => oneWith(spotsNow(), id).shape);   // one beside a photo, then dropped on it
            place([one], lineAt(tile.id, 'left')); const before = shapes(), order = () => idsOf(spotsNow()).filter(id => [tile.id, one.id].includes(id)); const was = order();
            place(tilesWith(collageNow(), [one.id]), { zone: 'middle', at: tile.id }); const now = [shapes().every((shape, i) => Math.abs(shape / before[i] - 1) < .01), order().join() === was.reverse().join()]; restore(JSON.parse(text)); return now }""")
        check('a spacer dropped on a photo: they swap, each keeping its shape', swapped, [True, True])
        by_place = await pg.evaluate("() => { const plan = JSON.parse(layout()), bare = plan.tiles.every(({ type, place, group, ...rest }) => type !== 'spacer' || !Object.keys(rest).length), { tiles } = collageFrom(plan, photoNow); return [bare, tiles.filter(isSpacer).length, fills(spotsNow())] }")
        check('a spacer in the file is only its type and its place; opened, it’s a spacer, and the layout’s full', by_place, [True, 1, True])
        await pg.evaluate("() => { change({ ...collageNow(), tiles: [], tray: [newSpacer(collageNow().settings)] }) }"); await settle(); middle = await pg.evaluate("(() => { const { x, y, w, h } = boxOf($('main')); return [x + w / 2, y + h / 2] })()")
        refused_as = await drag(pg.locator('#tray > .tile'), *middle, during=lambda: pg.evaluate("[!!$('pointer-label')?.matches('.why-not'), collage.childElementCount]"))
        check('a spacer dragged onto an empty collage: a label says why it can’t be, and it stays in the tray', [refused_as, await pg.evaluate("[collage.childElementCount, tray.childElementCount]")], [[True, 0], [0, 1]])
        await restore_to(all_seven); await settle(); await arrange([[1, 2, 3], [4, 5], [6, 7]]); await pg.evaluate("main.scrollTo(0, 0)"); await settle()
        async def shut_by_its_side():   # with ⌘, from the spacer's side of the border, all the way in one move, then a little more
            box = await spacer.first.bounding_box(); x, y = box['x'] + box['width'] / 2, box['y'] + at_line
            await pg.keyboard.down('ControlOrMeta'); await pg.mouse.move(x, y); label = await pointer_label()
            await pg.mouse.down(); await pg.mouse.move(x, y + box['height'] + 30); await pg.mouse.move(x, y + box['height'] + 40); same = await pointer_label() == label
            await pg.mouse.up(); await pg.keyboard.up('ControlOrMeta'); return same
        await tile(6).scroll_into_view_if_needed(); await own_edge_drag(6, 'bottom', 0, -80); await press('Escape')
        async def shut(same): now, spacers, filled = await places(); left, top, right, bottom = spacers[0]; return [same, len(spacers), bottom == now['6'][3] > top == now['7'][3], filled]
        await gesture('a spacer in the last row closed up by its own side with ⌘ held, and dragged on: the photo over it goes past the collage’s bottom, a spacer under the one beside it; the label kept', shut_by_its_side, shut, [True, 1, True, True], moves=False)
        await press('ControlOrMeta+z'); await press('ControlOrMeta+z'); await pg.evaluate("main.scrollTo(0, 0)")
        async def spacer_left(_): now, spacers, filled = await places(); return [two_spacers, spacers == [was['5']], changed(was, now) == set() and sorted(set(was) - set(now)) == ['5'], filled]
        await gesture('Option-× on a photo leaves a spacer in its place; nothing else moves', lambda: press_x(tile(5), 'Alt'), spacer_left, [2, True, True, True], moves=True, selected=[5])

        await arrange([[1, 2, 3], [4, 5], [6, 7]]); await pg.evaluate("main.scrollTo(0, 0)"); await settle(); was = (await places())[0]
        async def spanned(seen):
            now, spacers, filled = await places(); labels.append(seen[:2]); [left, top, right, bottom] = now['4']
            clear = all(place[2] <= left + .001 or place[0] >= right - .001 or place[3] <= top + .001 or place[1] >= bottom - .001 for n, place in now.items() if n != '4')
            return [top < was['4'][1], [left, right, bottom] == [was['4'][i] for i in (0, 2, 3)], clear, changed(was, now) - {4} == {int(n) for n, place in was.items() if n != '4' and place[0] < right and place[2] > left and place[3] > top and place[1] < bottom}, len(spacers) > 0, filled, await saved_as_is()]
        await gesture('a tile’s own top edge pushed up over the row above: it spans to there, the tiles in the way make room, with spacers; all others stay', lambda: own_edge_drag(4, 'top', 0, -90), spanned, [True] * 7, moves=False, selected=[4])
        own_labels = {label for pair in labels for label in pair}; border_label = await pg.evaluate("edgeLabel(lineAt(collageNow().tiles[0].id, 'bottom', { whole: false }))")
        check('a tile’s own edge has one label, pointed at, pulled in and pushed out, and not the border’s', [len(own_labels), border_label in own_labels], [1, False])
        async def followed():   # how far the edge has gone from the press, dragged to within edgeCatch of where it was, then just past it; let go back there
            await select_for_edges(4); x, y = await on_own_edge(4, 'bottom'); catch = await pg.evaluate("edgeCatch"); start, seen = (await tile(4).bounding_box()), []
            await pg.mouse.move(x, y); await pg.mouse.down()
            for by in (catch - 2, catch + 2): await pg.mouse.move(x, y - by); seen.append(round(start['height'] - (await tile(4).bounding_box())['height']) - by)
            await pg.mouse.move(x, y); await pg.mouse.up(); return seen, catch
        seen, catch = await followed()
        check('a tile’s own edge catches where it was for a few px; past them it’s where the pointer is', seen, [2 - catch, 0])
        async def whole_crop_back(_): return [await tile(4).evaluate("({ tile }) => [isTrimmedNow(tile), Math.abs(shownCropNow(tile).w - tile.crop.w) < 1e-3]"), (await places())[2]]
        await gesture('its ⤢: that tile’s whole crop again, the others adjust', lambda: press_restore(4), whole_crop_back, [[False, True], True], moves=False)
        # A tile's corner: it gets bigger or smaller in proportion
        await arrange([[1, 2, 3], [4, 5], [6, 7]]); await pg.evaluate("main.scrollTo(0, 0)"); await settle(); was = (await places())[0]
        look = lambda n: tile(n).evaluate("({ tile }) => ({ shape: spotShape(tile.sides), crop: JSON.stringify(Object.values(shownCropNow(tile)).map(n => Math.round(n * 1000))) })")
        async def corner_drag(n, down, across, dx, dy, end=pg.mouse.up):   # the bars and the label, pointed at; its shape and crop before
            await select_for_edges(n); before, x, y = await look(n), (await on_own_edge(n, across))[0], (await on_own_edge(n, down))[1]
            await pg.mouse.move(5, 5); await pg.mouse.move(x, y); lit = await pg.evaluate("$('markers').children.length"), await pg.evaluate(CURSOR)
            await pg.mouse.down(); await pg.mouse.move(x + dx, y + dy, steps=8); await end(); await settle(); return lit, before
        def resized(n, down, across, bigger, cursor, others=None):   # that tile bigger or smaller, the same shape and crop, its opposite corner where it was
            async def seen(dragged):
                lit, before = dragged; now, spacers, filled = await places(); after, sides = await look(n), ['left', 'top', 'right', 'bottom']
                still = [i for i, side in enumerate(sides) if side not in (down, across)]; width = lambda place: place[2] - place[0]
                return [lit == (2, cursor), abs(after['shape'] / before['shape'] - 1) < .005, after['crop'] == before['crop'], [now[str(n)][i] for i in still] == [was[str(n)][i] for i in still],
                        (width(now[str(n)]) > width(was[str(n)])) == bigger, now[str(n)][0] >= 0 and now[str(n)][1] >= 0 and now[str(n)][2] <= 1, others is None or changed(was, now) - {n} == others, len(spacers) > 0, filled, await saved_as_is()]
            return seen
        await gesture('a tile’s corner dragged in: it lights up; it gets smaller, the same shape and crop, its opposite corner staying; nothing else moves', lambda: corner_drag(2, 'bottom', 'right', -60, -60),
                      resized(2, 'bottom', 'right', False, 'nwse-resize', set()), [True] * 10, moves=False, selected=[2])
        await press('ControlOrMeta+z')
        await gesture('its top right corner, beside the ×, dragged out over the row above: bigger, the tiles in the way make room', lambda: corner_drag(4, 'top', 'right', 60, -60),
                      resized(4, 'top', 'right', True, 'nesw-resize'), [True] * 10, moves=False, selected=[4])
        await press('ControlOrMeta+z')
        async def in_place_of_5(dragged): seen = await resized(4, 'bottom', 'right', True, 'nwse-resize')(dragged); return seen[:7] + seen[8:], (await places())[0].get('5')
        await gesture('dragged far past the collage’s side: it stops inside, the shape kept, in the place of the tile beside it too, that goes to the tray', lambda: corner_drag(4, 'bottom', 'right', 3000, 3000), in_place_of_5, ([True] * 9, None), moves=True, selected=[5])
        await press('ControlOrMeta+z')
        async def called_off(): await press('Escape'); await pg.mouse.up()
        before = await layout(); await corner_drag(4, 'bottom', 'right', 60, 60, end=called_off)
        check('Esc calls off a corner’s drag', await layout() == before, True)
        await tile(1).click(); await tile(2).click(modifiers=['ControlOrMeta'])
        await gesture('two selected, a corner of one dragged in: only that one gets smaller', lambda: corner_drag(2, 'bottom', 'left', 60, -60), resized(2, 'bottom', 'left', False, 'nesw-resize', set()), [True] * 10, moves=False, selected=[1, 2])
        await press('ControlOrMeta+z')
        as_it_was = await layout()
        async def behind():   # the most px a very narrow tile's corner is behind the pointer, dragged out along its diagonal
            await arrange([[1, 4, 2, 3], [5, 6, 7]]); await tile(4).evaluate("({ tile }) => change(restored(withTiles(collageNow(), [tile.id], () => showingAll({ x: .4, y: 0, w: .08, h: 1 })), [tile.id]))"); await pg.evaluate("main.scrollTo(0, 0)"); await settle(); await select_for_edges(4)
            box = await tile(4).bounding_box(); inset = await tile(4).evaluate("tile => (lineBand + bandOf(tile)) / 2"); x, y = box['x'] + box['width'] - inset, box['y'] + box['height'] - inset; far = (box['width'] ** 2 + box['height'] ** 2) ** .5; lag = []
            await pg.mouse.move(x, y); await pg.mouse.down()
            for d in range(4, 80, 4):
                await pg.mouse.move(x + d * box['width'] / far, y + d * box['height'] / far); now = await tile(4).bounding_box(); lag.append(d - ((now['width'] - box['width']) ** 2 + (now['height'] - box['height']) ** 2) ** .5)
            await press('Escape'); await pg.mouse.up(); return max(lag), box['height'] / box['width'] > 4
        lag, narrow = await behind()
        check('the corner of a very narrow tile is never further behind the pointer than a catch', [narrow, lag <= await pg.evaluate("edgeCatch") + .5], [True, True])
        # Dividers of two rows made level: one from then on, with Shift
        await arrange([[1, 2], [6, 7], [3, 4, 5]]); await pg.evaluate("main.scrollTo(0, 0); restoreImages(collageNow().tiles)"); await settle()
        rights = lambda: pg.evaluate("[1, 6].map(n => tileCalled(`./photo ${n}.jpg`).sides.right)")
        LONG = "$('markers').firstChild.offsetHeight"
        async def divider_drag(px, key=None):   # the one right of 6; the bar's length, pointed at, as the drag starts and at its end
            box = await tile(6).bounding_box(); x, y = box['x'] + box['width'] - at_line, box['y'] + box['height'] / 2
            if key: await pg.keyboard.down(key)
            await pg.mouse.move(5, 5); await pg.mouse.move(x, y); long = [await pg.evaluate(LONG)]; await pg.mouse.down(); await pg.mouse.move(x + 1, y); long.append(await pg.evaluate(LONG)); await pg.mouse.move(x + px, y, steps=4); long.append(await pg.evaluate(LONG)); await pg.mouse.up(); await settle()
            if key: await pg.keyboard.up(key)
            return long
        apart = await pg.evaluate("(([a, b]) => (a - b) / pxOnLayout())", await rights())
        async def level(long): a, b = await rights(); return [abs(apart) > 10, a == b, len(set(long)), (await places())[2]]
        await gesture('a divider let go a few px from the one in the row above: exactly level; till then only it is lit', lambda: divider_drag(apart - 3), level, [True, True, 1, True], moves=False)
        level_at, both_rows = (await rights())[0], await pg.evaluate("Math.round(screenBox(boundsOf(cut(spotsNow(), false).slice(0, 2).flat())).h)")
        async def as_one(long): a, b = await rights(); return [all(abs(each - both_rows) <= 1 for each in long), a == b != level_at]
        await gesture('…then with Shift they’re one: lit whole, dragged whole', lambda: divider_drag(-40, 'Shift'), as_one, [True, True], moves=False)
        await press('ControlOrMeta+z')
        async def lit_whole():   # the line under the first row, pointed at: whether the bar is as long as the collage
            box = await tile(1).bounding_box(); await pg.mouse.move(5, 5); await pg.mouse.move(box['x'] + box['width'] / 2, box['y'] + box['height'] - at_line)
            return await pg.evaluate("Math.abs($('markers').firstChild.offsetWidth - screenBox(boundsOf(spotsNow())).w) <= 1")
        only_part = await lit_whole(); await pg.keyboard.down('ControlOrMeta'); all_below = await lit_whole(); await pg.keyboard.up('ControlOrMeta')
        check('the line under the first row, crossed by that divider: a bar under that part, with ⌘ under the whole row, as it all changes', [only_part, all_below], [False, True])
        async def part(long): a, b = await rights(); return [len(set(long)) == 1 and long[0] < both_rows, a == level_at != b]
        await gesture('…with no key, only the part pointed at, lit so all through the drag', lambda: divider_drag(-40), part, [True, True], moves=False)
        await restore_to(as_it_was)
        # Several selected: just inside, their own edges in line go together; on the border, the whole line as ever
        await arrange([[1, 2, 3], [4, 5], [6, 7]]); await pg.evaluate("main.scrollTo(0, 0)"); await settle(); was = (await places())[0]
        async def select(*numbers):
            await press('Escape')
            for i, n in enumerate(numbers): await tile(n).click(modifiers=['ControlOrMeta'] if i else [])
        bars = lambda: pg.evaluate(f'''() => [...$('markers').children].map(marker => {{ const m = marker.getBoundingClientRect(), middle = m.y + m.height / 2;   // each: the tiles over it, and whether it's inside them
            const over = tileElements().filter(el => {{ const r = el.getBoundingClientRect(); return r.x < m.right - 5 && r.right > m.x + 5 && r.y < middle && r.bottom > middle - 15 }});
            return [over.map(({{ tile }}) => ({NUMBER})(tile)), over.every(el => el.getBoundingClientRect().bottom > middle)] }})''')
        async def bars_at(n, d): box = await tile(n).bounding_box(); await pg.mouse.move(5, 5); await pg.mouse.move(box['x'] + box['width'] / 2, box['y'] + box['height'] - d); return await bars()
        with_ring = lambda: pg.evaluate(f"[...document.querySelectorAll('.selected')].filter(el => getComputedStyle(el, '::after').content !== 'none').map(({{ tile }}) => ({NUMBER})(tile))")
        await select(1, 2, 4)
        got = [await bars_at(2, at_own_edge), await with_ring(), await bars_at(3, at_own_edge), await bars_at(2, at_line), await with_ring()]
        await select(1, 3); got.append(await bars_at(3, at_own_edge))
        check('three selected, two of them in line: pointed at just inside, one bar inside those two, their rings gone, the third’s kept; inside one not selected, none; on the border, a bar under the whole row, not in it; two apart, a bar in each',
              got, [[[[1, 2], True]], [4], [], [[[1, 2, 3], False]], [1, 2, 4], [[[1], True], [[3], True]]])
        await pg.evaluate("main.scrollTo(0, main.scrollHeight)"); await settle()
        check('the collage’s bottom edge: a bar under the whole last row, as it all changes', await bars_at(6, at_line), [[[6, 7], False]])
        await pg.evaluate("main.scrollTo(0, 0)")
        def spacer_under(now, *numbers): places_of = [now[str(n)] for n in numbers]; return [min(p[0] for p in places_of), places_of[0][3], max(p[2] for p in places_of), was['1'][3]]
        async def two_up(_): now, spacers, filled = await places(); return [changed(was, now), now['1'][3] == now['2'][3] < was['1'][3], spacers == [spacer_under(now, 1, 2)], filled, await saved_as_is()]
        await select(1, 2); await gesture('two selected, the bottom of one pulled up: both get shorter, one spacer under them; they stay selected', lambda: own_edge_drag(2, 'bottom', 0, -80), two_up, [{1, 2}, True, True, True, True], moves=False, selected=[1, 2])
        await select(1, 2)
        async def whole_crops(_): return [await pg.evaluate("tileElements().some(({ tile }) => isTrimmedNow(tile))"), len((await places())[1])]
        await gesture('⤢ on one of them, both selected: their whole crops again, the spacer under them still there', lambda: press_restore(1), whole_crops, [False, 1], moves=False)
        await press('ControlOrMeta+z'); await press('ControlOrMeta+z')
        async def apart_up(_): now, spacers, filled = await places(); return [changed(was, now), sorted(spacers) == [spacer_under(now, 1), spacer_under(now, 3)], filled]
        await select(1, 3); await gesture('two selected with another between: a spacer under each', lambda: own_edge_drag(1, 'bottom', 0, -80), apart_up, [{1, 3}, True, True], moves=False, selected=[1, 3])
        await press('ControlOrMeta+z')
        async def two_down(_):
            now, spacers, filled = await places(); clear = all(now[n][3] <= now['1'][3] + .001 or now[n][1] >= now['1'][3] - .001 or now[n][0] >= now['2'][2] - .001 for n in ('4', '5', '6', '7'))
            return [now['1'][3] == now['2'][3] > was['1'][3], now['3'] == was['3'], clear, filled, await saved_as_is()]
        await select(1, 2); await gesture('two selected pushed down over the row below: they go over it as one', lambda: own_edge_drag(1, 'bottom', 0, 70), two_down, [True] * 5, moves=False, selected=[1, 2])
        await press('ControlOrMeta+z')
        async def only_1(_): return [changed(was, (await places())[0])]
        await select(1, 4); await gesture('two selected, not in line, the bottom of one pulled up: only it gets shorter', lambda: own_edge_drag(1, 'bottom', 0, -80), only_1, [{1}], moves=False, selected=[1, 4])
        await press('ControlOrMeta+z')
        # …and another dropped at their edge goes along those next to each other: where the bar is when it's pointed at
        bar = lambda: pg.evaluate("$('markers').innerHTML"); await select(1, 4)
        async def bars_along():   # on the border left of each, on its edge there and just inside
            seen = []
            for n in (1, 4):
                box = await tile(n).bounding_box()
                for d in (-await border_middle(), at_line, at_own_edge): await pg.mouse.move(box['x'] + d, box['y'] + box['height'] / 2); seen.append(await bar())
            return seen
        async def both_ways():   # pointed at, and with 7 dragged there
            pointed_at = await bars_along(); box = await tile(7).bounding_box()
            await pg.mouse.move(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2); await pg.mouse.down(); dragged_there = await bars_along(); await press('Escape'); await pg.mouse.up()
            return pointed_at, dragged_there
        long_of = lambda bars: pg.evaluate("html => { const div = document.createElement('div'); div.innerHTML = html; return div.firstChild.style.height }", bars[0])
        pointed_at, dragged_there = await both_ways()
        check('two selected in different rows, their left pointed at: inside them, one bar for both; on the border, one for each row; with another dragged there, one as long as both', [len({pointed_at[2], pointed_at[5]}), len(set(pointed_at)), len(set(dragged_there)), await long_of(dragged_there)], [1, 3, 1, await long_of(pointed_at[2:])])
        await press('Escape'); pointed_at, dragged_there = await both_ways()
        check('…none selected: a bar for each on the border; just inside, the same with another dragged there, but none pointed at', [dragged_there == [pointed_at[0]] * 3 + [pointed_at[3]] * 3, len(set(pointed_at)), pointed_at[2], pointed_at[5]], [True, 3, '', ''])
        await drag_onto(2, 1, 'bottom'); await settle(); await pg.evaluate("main.scrollTo(0, 0)"); stacked = (await places())[0]   # 2 below 1: a stack, beside 3
        async def outer_edge_in():
            box, out = await tile(2).bounding_box(), await border_middle(); x, y = box['x'] - out, box['y'] + box['height'] / 2
            await pg.mouse.move(x, y); await pg.mouse.down(); await pg.mouse.move(x + 60, y, steps=6); await pg.mouse.up()
        async def stack_in(_): now, spacers, filled = await places(); return [changed(stacked, now), now['1'][0] == now['2'][0] > 0, len(spacers), filled, await saved_as_is()]
        await gesture('the collage’s left edge beside a stack dragged in: the whole stack gets narrower, one spacer beside it; the row below stays', outer_edge_in, stack_in, [{1, 2}, True, 1, True, True], moves=False)
        await press('ControlOrMeta+z'); await tile(3).click(); await pg.evaluate("main.scrollTo(0, 0)")
        async def shared_in(_): now, spacers, filled = await places(); narrower = {n: stacked[n][2] - stacked[n][0] - now[n][2] + now[n][0] for n in ('1', '3')}; return [abs(narrower['1']) < 1e-4, narrower['3'] > .01, len(spacers), filled]
        await gesture('…with the tile after it selected, that one gives way, and the stack only slides over', outer_edge_in, shared_in, [True, True, 1, True], moves=False, selected=[3])
        await arrange([[1, 2, 3], [4, 5], [6, 7]]); await pg.evaluate("main.scrollTo(0, 0)"); await settle(); was = (await places())[0]
        async def held_over(): return await selection(), await marker()
        async def beside_two(seen): now = (await places())[0]; new = now['7']; return [seen, [new[1], new[3]] == [now['1'][1], now['4'][3]], new[2] == now['1'][0] == now['4'][0]]
        first, fourth = await tile(1).bounding_box(), await tile(4).bounding_box()
        await select(1, 4); await gesture('two selected in different rows, another dropped just inside the left of one: they stay selected while it’s dragged, a bar along both; it goes beside both, as tall as they are',
                                          lambda: drag_onto(7, 4, 'left', during=held_over), beside_two, [([1, 4], f"down {round(fourth['y'] + fourth['height'] - first['y'])}"), True, True], moves=True)
        await press('ControlOrMeta+z')
        await select(1, 4); await gesture('…on the border there, the collage’s own: the same', lambda: drag(tile(7), fourth['x'] + at_line, fourth['y'] + fourth['height'] / 2, during=held_over),
                                          beside_two, [([1, 4], f"down {round(fourth['y'] + fourth['height'] - first['y'])}"), True, True], moves=True)
        await press('ControlOrMeta+z')
        await select(1, 2); await gesture('…but the two selected dragged to the border above them, with Shift: a new row', lambda: with_shift(drag(tile(1), first['x'] + first['width'] / 2, first['y'] + at_line)),
                                          lambda _: rows(), [[1, 2], [3], [4, 5], [6, 7]], moves=True)
        await press('ControlOrMeta+z'); await pg.evaluate("main.scrollTo(0, 0)"); await settle()
        # A very wide tile there, with a wide border, would leave no room for one of those around
        plain = await layout(); await pg.evaluate("({ tile }) => change(restored(withTiles(withSettings(collageNow(), { collageBorder: .04 }), [tile.id], () => showingAll({ x: 0, y: .4, w: 1, h: .04 })), [tile.id]))", await tile(7).element_handle()); await settle(); wide = await layout()
        await pg.evaluate("setViewZoom(0)"); await select(1, 4); box = await tile(4).bounding_box()   # (all in view)
        async def refused():   # (7 pressed off its middle, where its × is, as it's so low)
            low = await tile(7).bounding_box(); await pg.mouse.move(low['x'] + low['width'] / 4, low['y'] + low['height'] / 2); await pg.mouse.down()
            await pg.mouse.move(box['x'] + at_own_edge, box['y'] + box['height'] / 2, steps=8); seen = [await pointer_label(), await says_why(), await marker()]; await pg.mouse.up(); return seen
        await gesture('one too wide to go beside them: while it’s dragged there, a label says there’s no room, no bar; let go, nothing changes', refused,
                      lambda seen: awaited(seen, layout()), [['No room for that', True, ''], wide], moves=False, selected=[1, 4])
        await press('Escape'); await restore_to(plain); await pg.evaluate("setViewZoom(1), main.scrollTo(0, 0)"); await settle()
        async def below_1(seen): now = (await places())[0]; return [seen, [now['7'][0], now['7'][2]] == [now['1'][0], now['1'][2]]]
        await select(1, 3); await gesture('two selected with another between, one dropped just inside the bottom of one: only below that one',
                                          lambda: drag_onto(7, 1, 'bottom', during=bars), below_1, [[[[1], False]], True], moves=True)
        await press('ControlOrMeta+z'); await press('Escape')
        async def over_2(_): now, spacers, filled = await places(); return [now['1'][2] > was['1'][2], now['3'] == was['3'], spacers, filled, 2 in await in_tray()]
        to_smallest = await tile(2).evaluate("({ tile }) => (shareBox(tile.sides, gapNow()).w - minExtent) * collage.getBoundingClientRect().width")   # px till it's as small as a tile can be
        await gesture('a tile’s own edge pushed over its neighbor in one move, till that’s nearly as small as a tile can be: it’s still there', lambda: own_edge_drag(1, 'right', to_smallest - 3, 0, steps=1), over_2, [True, True, [], True, False], moves=False, selected=[1])
        await press('ControlOrMeta+z')
        async def instead_of_2(seen):
            now, spacers, filled = await places(); return ['2' in now, now['1'][2] > was['1'][2], spacers == [[now['1'][2], *was['2'][1:]]], changed(was, now), filled, 2 in await in_tray()]
        await gesture('…a few px further: the neighbor goes to the tray, selected there, and leaves a spacer; nothing else moves', lambda: own_edge_drag(1, 'right', to_smallest + 3, 0, steps=1), instead_of_2, [False, True, True, {1}, True, True], moves=True, selected=[2])
        await press('ControlOrMeta+z')
        async def over_and(then):   # over 2 and past it, then how the drag ends; whether 2 went, and is still in the tray
            await select_for_edges(1); x, y = await on_own_edge(1, 'right'); far = was['2'][2] - was['1'][2]; far_px = far * await pg.evaluate("collage.getBoundingClientRect().width"); await pg.mouse.move(x, y); await pg.mouse.down(); await pg.mouse.move(x + far_px, y, steps=4); await settle()
            closed = (await places())[1]; went = 2 in await in_tray(); await then(x, y); await settle(); await pg.mouse.up(); await settle(); return [closed, went, 2 in await in_tray()]
        before = await layout(); got = await over_and(pg.mouse.move); now, spacers, _ = await places()
        check('…to its far side: the spacer’s closed; dragged back: the edge is where it was, the spacer there again, the tile still in the tray', [got, now['1'], spacers], [[[], True, True], was['1'], [was['2']]])
        await press('ControlOrMeta+z'); await settle(); check('…one undo brings it all back', await layout() == before, True)
        got = await over_and(lambda x, y: pg.keyboard.press('Escape')); check('…called off with Esc: all is as it was, what was selected too', [got, await layout() == before, await selection()], [[[], True, False], True, [1]])
        async def leaves_spacer(_): now, spacers, filled = await places(); return ['2' in now, spacers == [was['2']], changed(was, now), filled, 2 in await in_tray()]
        await gesture('a tile’s own edge pulled in to nothing: it goes to the tray and leaves a spacer, nothing else moves', lambda: own_edge_drag(2, 'right', -2000, 0), leaves_spacer, [False, True, set(), True, True], moves=True, selected=[2])
        await press('ControlOrMeta+z'); await press('Escape')
        too_small = await pg.evaluate("""() => {   // A | B | C over D | E | F, the divider after A and D dragged; each time a hair before the largest that goes is too small, then a hair after: what's left
            const gap = gapNow(), row = (names, top, ...lines) => names.map((id, i) => ({ id, shape: id && 1, left: lines[i], right: lines[i + 1], top, bottom: top + .3 }));
            const go = (spots, sharing, d) => [-1e-3, 1e-3].map(more => edgeMoved(spots, lineAt('A', 'right', { chosen: sharing ?? [] }), d + more, gap).filter(spot => !spot.isSpacer).map(({ id }) => id).sort().join('')), top = row(['A', 'B', 'C'], 0, 0, .4, .6, 1), least = leastSize(gap);
            return [go([...top, ...row(['D', undefined, 'F'], .3, 0, .4, .6, 1)], [], .2 - least), go([...top, ...row(['D', 'E', 'F'], .3, 0, .4, .59, 1)], [], .2 - least), go(top, ['B', 'C'], .6 - least * .6 / .4)] }""")
        check('a divider over a tile, with a spacer as wide in the other row, or a tile hardly narrower: each goes once it’s too small; sharing it too', too_small, [['ABCDF', 'ACDF'], ['ABCDF', 'ACDF'], ['AC', 'A']])
        squeezed = await pg.evaluate("""() => {   // A | B | C | D, all after A sharing; C hardly larger than the smallest there can be
            const gap = gapNow(), lines = [0, .4, .7, .7 + leastSize(gap) * 1.1, 1], spots = ['A', 'B', 'C', 'D'].map((id, i) => ({ id, shape: 1, left: lines[i], right: lines[i + 1], top: 0, bottom: .3 }));
            return [.1, .2, .3, .4].map(d => { const after = edgeMoved(spots, lineAt('A', 'right', { chosen: ['B', 'C', 'D'] }), d, gap); return [isLevel(oneWith(after, 'A').right, .4 + d), !!oneWith(after, 'B'), !!oneWith(after, 'D'), fills(after)] }) }""")
        check('shared with one that’s nearly too small: the edge stays with the pointer all the way, the others still there', squeezed, [[True] * 4] * 4)
        gone_over = await pg.evaluate("""() => {   // A over B | a spacer | C over D over E, the line under B dragged up nearly to A's top: with Cmd/Ctrl, then with E sharing it
            const whole = (id, top) => ({ id, shape: 1, left: 0, right: 1, top, bottom: top + .3 }), spacer = spacerSpot({ left: .4, right: .6, top: .3, bottom: .6 });
            const spots = [whole('A', 0), { ...whole('B', .3), right: .4 }, spacer, { ...whole('C', .3), left: .6 }, whole('D', .6), whole('E', .9)];
            return [{ pushes: true }, { chosen: ['E'] }].map(how => { const after = edgeMoved(spots, lineAt('B', 'bottom', how), -.59, gapNow()); return [after.filter(spot => !spot.isSpacer).map(({ id }) => id).sort().join(''), isLevel(oneWith(after, 'A')?.bottom, .3), fills(after)] }) }""")
        check('a line dragged up over a row with a spacer in it: that row goes, the one above it stays as it is; with Cmd/Ctrl, or shared', gone_over, [['ADE', True, True]] * 2)
        behind = await pg.evaluate("""() => {   // A | B | a spacer, selected | C, the divider after A dragged further than the spacer's width
            const lines = [0, .4, .6, .7, 1], spots = ['A', 'B', 'S', 'C'].map((id, i) => ({ id, shape: 1, isSpacer: id === 'S', left: lines[i], right: lines[i + 1], top: 0, bottom: .3 }));
            const after = edgeMoved(spots, lineAt('A', 'right', { chosen: ['S'] }), .2, gapNow()), b = oneWith(after, 'B'); return [isLevel(oneWith(after, 'A').right, .5), isLevel(b.right - b.left, .2), fills(after)] }""")
        check('a spacer selected behind a tile gives way, the tile sliding over, and the edge stops once it’s used up', behind, [True] * 3)
        again_and_again = await pg.evaluate("""() => {   // A | B | C, the divider after A dragged over B as far as B stays, twice; with B twice as large as the smallest there can be, then hardly larger
            const gap = gapNow(), sizeOf = spot => spot.right - spot.left;
            return [2, 1.1].map(times => { const least = leastSize(gap), lines = [0, .4, .4 + least * times, 1]; let spots = ['A', 'B', 'C'].map((id, i) => ({ id, shape: 1, left: lines[i], right: lines[i + 1], top: 0, bottom: .3 }));
                const sizes = [1, 2].map(() => { const from = spots, size = sizeOf(oneWith(from, 'B')); for (let d = 0; d < size; d += size / 500) { const after = edgeMoved(from, lineAt('A', 'right'), d, gap); if (oneWith(after, 'B')) spots = after } return sizeOf(oneWith(spots, 'B')) / least });
                return [sizes.every(size => size > .999 && size < 1.01), spots.every(spot => smallerSide(spot, gap) > minShown)] }) }""")
        check('a tile made as small as it can be, then again: it’s no smaller, and there’s room for it to show', again_and_again, [[True, True]] * 2)
        thin_spacer = await pg.evaluate("""() => {   // two side by side, a spacer thinner than a tile can be under one; and the same with a tile there
            const text = layout(), [a, b, c] = collageNow().tiles, thin = minExtent / 2, spotFrom = tile => spotOf(tile, collageNow().settings), fits = under => {
                putSpots([{ ...spotFrom(a), left: 0, right: .5, top: 0, bottom: .5 }, { ...spotFrom(b), left: .5, right: 1, top: 0, bottom: .5 - thin }, { ...under, left: .5, right: 1, top: .5 - thin, bottom: .5 }], { added: [c] });
                const { size } = collageNow().settings; return !!fitted(withSettings(collageNow(), { size: { ...size, height: Math.round(jpegHeight(collageNow()) * .9) } })) };
            const got = [collage.childElementCount > 2 && fits({}), fits(spotFrom(c))]; restore(JSON.parse(text)); return got }""")
        check('Fit, a little lower: a thin spacer doesn’t stop it, a tile as thin does', thin_spacer, [True, False])
        zoomed_from = await layout(); await pg.evaluate("() => { const tile = collageNow().tiles[1], { w, h } = shownCropNow(tile); setTile(tile, { zoom: Math.min(w, h) / minCrop }) }")   # as far in as it goes
        in_px = "tile => tile.getBoundingClientRect().width"; await select_for_edges(2); width = await tile(2).evaluate(in_px); x, y = await on_own_edge(2, 'right'); half = width / 2
        await pg.mouse.move(x, y); await pg.mouse.down(); await pg.mouse.move(x - half, y, steps=4); narrowed = await tile(2).evaluate(in_px); await pg.mouse.up(); await settle()
        zoom_out = await pg.evaluate("() => { const el = tileElements()[1], { x, y, width, height } = el.getBoundingClientRect(), was = el.tile.zoom; zoomInTile(el, .9, { timeStamp: 1e9, clientX: x + width / 2, clientY: y + height / 2 }); collageHistory.keep(); return el.tile.zoom < was }")
        check('a tile zoomed in as far as it goes: its edge still follows the pointer, and it zooms out from there', [abs(narrowed - (width - half)) < 2, zoom_out], [True, True])
        await restore_to(zoomed_from); await settle()
        # The only row pulled up to nothing, as × on all its tiles would; and undone
        all_there = await layout(); await pg.evaluate("putRows([collageNow().tiles.slice(0, 2)])"); await settle(); only_row = await layout()
        x, y = (await tile(1).bounding_box())['x'] + 40, (lambda box: box['y'] + box['height'] + 2)(await tile(1).bounding_box()); await pg.mouse.move(x, y); await pg.mouse.down(); await pg.mouse.move(x, y - 2000); await settle(); await pg.mouse.move(x, y - 100, steps=4); await settle(); await pg.mouse.up(); await settle()   # (and dragged on, with nothing left)
        seen = [await pg.evaluate("collage.childElementCount")]; await press('ControlOrMeta+z'); await settle(); check('the only row pulled up to nothing: the collage is empty; undone, it’s as it was', [*seen, await layout() == only_row], [0, True])
        await pg.evaluate("setSelection([tileElements()[1].key]); draw()"); corner = await pg.evaluate("(() => { const { x, y, w, h } = boxOf(tileElements()[1]), d = (lineBand + edgeBand) / 2; return [x + w - d, y + h - d, w, h] })()"); x, y, w, h = corner; await pg.mouse.move(x, y); await pg.mouse.down(); await pg.mouse.move(x - w, y - h, steps=6); await settle(); await pg.mouse.up(); await settle()
        check('a tile’s corner pulled in to nothing: it goes to the tray, a spacer in its place', await pg.evaluate("[[...collage.children].map(el => el.matches('.spacer')), tray.contains(document.querySelector('.selected'))]"), [[False, True], True])
        await restore_to(all_there); await settle()
        await select(6, 7); await tile(6).scroll_into_view_if_needed(); await own_edge_drag(6, 'bottom', 0, -80); await press('Escape')   # a spacer under the last row, as wide as the collage
        async def spacer_squeezed():   # with Option, from the border over it till it's closed up, then a little more
            box = await tile(6).bounding_box(); x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] - at_line; seen = []
            await pg.keyboard.down('Alt'); await pg.mouse.move(x, y); await pg.mouse.down()
            for d in (20, 110, 120): await pg.mouse.move(x, y + d); seen.append(await pointer_label())
            await pg.mouse.up(); plain = await pg.evaluate("edgeLabel(lineAt(collageNow().tiles[0].id, 'bottom', { whole: false }))"); await pg.keyboard.up('Alt')
            return len(set(seen)), plain in seen
        async def squeezed(seen): return [*seen, (await places())[1]]
        await gesture('a spacer under the last row closed up with Option held: the label stays Option’s', spacer_squeezed, squeezed, [1, False, []], moves=False)
        await press('ControlOrMeta+z'); await press('ControlOrMeta+z'); await press('Escape'); await pg.evaluate("main.scrollTo(0, 0)")
        async def border_down(): x, y = (await tile(1).bounding_box())['x'] + 40, (await row_edge(0))[1]; await drag_by(x, y, 0, 30)
        async def row_moved(_): now, spacers, filled = await places(); return [now['1'][3] == now['2'][3] == now['3'][3] > was['1'][3], spacers, filled]
        await select(1, 2); await gesture('two selected, the border under them dragged: the whole row, as ever', border_down, row_moved, [True, [], True], moves=False, selected=[1, 2])
        await press('ControlOrMeta+z'); await press('Escape')
        await own_edge_drag(2, 'bottom', 0, -80)
        await gesture('Shuffle: the spacers go', lambda: collage_menu('shuffle'), lambda _: awaited(spacer.count(), pg.evaluate("collageNow().tiles.length")), [0, len(was)], moves=True)

        await begin([[1, 2, 3], [4, 5], [6, 7, 8], [9, 10]])
        # Four photos round a spacer, one given crops of many shapes: the spacer gets squeezed past nothing, and the others stretch
        inside_out, torn, squashed = await pg.evaluate("""() => { const tiles = collageNow().tiles.slice(0, 4), before = JSON.parse(layout());
            const places = [[0, .6, 0, .4], [.6, 1, 0, .6], [.4, 1, .6, 1], [0, .4, .4, 1]].map(([left, right, top, bottom]) => ({ left, right, top, bottom }));
            let insideOut = 0, torn = 0, squashed = 0;
            for (let w = .1; w <= 1; w += .1) for (let h = .1; h <= 1; h += .1) {
              putSpots([...places.map((place, i) => ({ ...spotOf(tiles[i], collageNow().settings), ...place })), { left: .4, right: .6, top: .4, bottom: .6 }], { added: tiles });
              const edges = withJoints(spotsNow()); edges.find(({ id }) => id === tiles[0].id).shape = cropShape(tiles[0], { x: 0, y: 0, w, h });
              const after = settled(edges, gapNow()); if (after.some(spot => spot.isSpacer && spot.right < spot.left)) insideOut++;
              putSpots(after);
              if (!fills(spotsNow(), boundsOf(spotsNow())) || spotsNow().some(({ left, right, top, bottom }) => right <= left || bottom <= top)) torn++;
              if (collageNow().tiles.some(tile => Math.abs(currentShapeNow(tile) / spotShape(tile.sides) - 1) > .01)) squashed++; }
            restore(before); return [insideOut > 0, torn, squashed] }""")
        check('photos round a spacer, one of them another shape: the spacer can be squeezed past nothing; no gaps, no image squashed', [inside_out, torn, squashed], [True, 0, 0])
        # ── Interlocked: tiles no line goes right across. 4 over 9 and a stack (3 beside 7, over 1 beside 6), 2 beside 4 and the stack's first row, then 5 and 8 ──
        await arrange_between([[4, 0, 11, 2, 21], [2, 11, 1, 2, 22], [9, 0, 10, 21, 23], [3, 10, 12, 21, 22], [7, 12, 11, 21, 22], [1, 10, 13, 22, 23], [6, 13, 1, 22, 23], [5, 0, 14, 23, 3], [8, 14, 1, 23, 3]])
        interlocked = await rows()
        opened = await pg.evaluate("text => { restore(JSON.parse(text)); return layout() === text }", await layout())
        boxes = lambda *numbers: awaited(*[tile(n).bounding_box() for n in numbers])
        before = await boxes(4, 2, 9, 3, 1)
        async def inner_edge():   # between 9 and what's right of it: 3 and 7 over 1 and 6
            box = before[2]; await drag_by(box['x'] + box['width'] + await border_middle(), box['y'] + box['height'] / 2, 20, 0)
        async def one_edge(_):
            after = await boxes(4, 2, 9, 3, 1); return [interlocked, opened, same_box(before[0], after[0]), same_box(before[1], after[1]), *[round(now['x'] + now['width'] * (i == 0) - was['x'] - was['width'] * (i == 0)) for i, (was, now) in enumerate(zip(before[2:], after[2:]))]]
        await gesture('saved and opened: the same; the edge beside it dragged 20 px: its right side and the left sides of both rows across from it move, 4 and 2 stay as they were',
                      inner_edge, one_edge, [[[{'interlocked': [4, 2, 9, 3, 7, 1, 6]}], [5, 8]], True, True, True, 20, 20, 20], moves=False)
        await arrange_between([[4, 0, 11, 2, 21], [9, 11, 1, 2, 22], [2, 0, 10, 21, 23], [7, 10, 11, 21, 22], [1, 10, 1, 22, 23], [3, 0, 12, 23, 3], [5, 12, 13, 23, 3], [6, 13, 14, 23, 3], [8, 14, 1, 23, 3]]); before = await boxes(4, 9, 2, 1); kept = await layout()
        await gesture('a crop that leaves interlocked tiles no room to show: not made, and it says so', lambda: tile(9).evaluate(
                          "({ tile }) => change(restored(withTiles(collageNow(), [tile.id], () => showingAll({ x: 0, y: .4, w: 1, h: .03 })), [tile.id]))"),
                      lambda _: awaited(layout(), said()), [kept, 'No room for that'], moves=False)
        async def growth(): return [now['width'] / was['width'] for was, now in zip(before, await boxes(4, 9, 2, 1))]
        spread = lambda ratios: max(ratios) / min(ratios)
        await arrange([[4, 9], [2, 1], [3, 5, 6, 8]]); other_way = await growth(); await restore_to(kept)
        async def shared(_): ratios = await growth(); return [all(abs(ratio - 1) > 0.01 for ratio in ratios), spread(ratios) < spread(other_way), (await rows())[0]]
        await gesture('the middle one of interlocked tiles taken out: those around it share its place, the more even of the two ways',
                      lambda: remove(7), shared, [True, True, [[[4], [2]], [[9], [1]]]], moves=True, selected=[7])

        # ── Several moved together ── a rectangle of them stays as it is
        start, square = [[1, 2, 3], [4, 5], [6, 7]], [[4, 5], [6, 7]]
        await begin(start, tray=[8, 9]); await pg.evaluate("setViewZoom(0)")
        async def moved(name, numbers, action, want):   # and taken back
            await select(*numbers)
            await gesture(name, action, lambda _: rows(), want, moves=True)
            await press('ControlOrMeta+z'); await pg.evaluate("setViewZoom(0)")   # (a short collage had gone to full width)
        await moved('tiles selected that form a rectangle, dragged beside another, stay as they were', [4, 5, 6, 7], lambda: drag_onto(5, 3), [[1, 2, 3, square]])
        await moved('above another, too', [4, 5, 6, 7], lambda: drag_onto(5, 2, 'top'), [[1, [square[0], square[1], [2]], 3]])
        await moved('⌘-dragged, a copy of them as they are', [4, 5, 6, 7], lambda: copy_drag(drag_onto(5, 3)), [[1, 2, 3, square], *square])
        await moved('those that don’t form one go side by side', [1, 5], lambda: drag_onto(5, 7), [[2, 3], [4], [6, 7, 1, 5]])
        await select(4, 5, 6, 7); await press('Delete'); await settle(); await press('Escape')
        await moved('from the tray, side by side', [4, 5, 6, 7], lambda: drag_onto(5, 3), [[1, 2, 3, 4, 5, 6, 7]])

    async def pointer_checks():
        await begin([[2, 3], [4], [5, 1], [6, 7, 8], [9, 10]]); plain = await layout()
        # ── A photo that can't be read ── its thumbnail's file isn't there
        await pg.evaluate("picks.append(newThumbnail('./unreadable.jpg'))"); unreadable = pg.locator('.thumbnail[data-name="./unreadable.jpg"]')
        async def dropped_everywhere():
            for place in ('middle', 'bottom'):   # on a tile, and on its own edge
                await unreadable.scroll_into_view_if_needed(); box = await tile(2).bounding_box()
                await drag(unreadable, box['x'] + box['width'] / 2, box['y'] + (box['height'] / 2 if place == 'middle' else box['height'] - at_own_edge))
            return await pg.is_visible('#notice')
        await gesture('a photo that can’t be read, dropped on a tile, then on its edge: a notice says so, nothing placed', dropped_everywhere, lambda noticed: awaited(noticed, layout()), [True, plain], moves=False)
        await pg.evaluate("clearNotice(), picks.lastChild.remove()"); await press('Escape')

        # ── Esc while something's dragged ──
        async def esc_mid_drag(start, end):   # pressed, moved, Esc, moved on, let go; whether something was marked, then what's left on screen
            await pg.mouse.move(*start); await pg.mouse.down(); await pg.mouse.move(*end, steps=8); marked = await marker() != ''
            await pg.keyboard.press('Escape'); await pg.wait_for_timeout(50); cleared = await pg.evaluate("!document.querySelector('#ghost, #badge, #pointer-label, .dragging') && !trackedMove")
            await pg.mouse.move(end[0] + 5, end[1], steps=2); await pg.mouse.up()
            return [marked, cleared]
        middle_of = lambda n: on_own_edge(n, None)
        for name, start, end in [('a tile', await middle_of(2), await middle_of(3)), ('a thumbnail', None, await middle_of(3)),
                                 *[(edge, (x, y), (x, y - 60)) for edge, (x, y) in (('the edge under a row', await row_edge(0)), ('a tile’s own edge', await on_own_edge(2, 'bottom')))]]:
            if not start: await thumbnail(6).scroll_into_view_if_needed(); box = await thumbnail(6).bounding_box(); start = (box['x'] + 20, box['y'] + 20)
            if 'own edge' in name: await select_for_edges(2)
            await gesture(f'Esc while {name} is dragged: called off, nothing changed on letting go', lambda: esc_mid_drag(start, end), lambda seen: awaited(seen, layout()), [[True, True], plain], moves=False, selected=[2] if 'own edge' in name else [])
        await press('Escape')

        # ── The pointer rules ── in every zone, with no key, Space, Option and ⌘: what the cursor promises, and what a press there then does
        before_rules = await layout()
        await pg.evaluate("""() => { const zoomed = n => photoEntry(`./photo ${n}.jpg`, { zoom: 2 });   // zoomed in: there's room to pan
            restore({ ...inPlaces({ ...JSON.parse(layout()), rows: [[1, 2], [3, 6], [4, 5]].map(row => row.map(zoomed)) }), settings: { ...collageNow().settings, size: collageDefaults.size }, tray: [zoomed(7)], zapped: ['./photo 8.jpg'] }) }""")
        await pg.evaluate("main.scrollTo(0, 0)"); await pg.click('#show-zapped'); await settle()
        async def point(of, dx=None, dy=None):   # px in from its left (below 0: from its right) and top; none: its middle
            await of.scroll_into_view_if_needed(); box = await of.bounding_box()
            return box['x'] + (box['width'] / 2 if dx is None else dx if dx > 0 else box['width'] + dx), box['y'] + (box['height'] / 2 if dy is None else dy)
        under = lambda x, y: pg.evaluate("([x, y]) => getComputedStyle(document.elementFromPoint(x, y)).cursor", [x, y])
        shown_now = lambda: pg.evaluate("(tiles => JSON.stringify([tiles.length, tiles.map(tile => shownCropNow(tile)), tiles.map(tile => tile.sides), tray.children.length]))(allTiles(collageNow()))")
        tray_middle = await point(pg.locator('#tray'))
        async def promise_and_press(x, y, key, by=6):
            await pg.mouse.move(5, 5)
            if key: await pg.keyboard.down(key)
            await pg.mouse.move(x, y + 1); await pg.mouse.move(x, y); promise = {'auto': 'default'}.get(await under(x, y), await under(x, y)); start = json.loads(await shown_now())
            if bool(await pointer_label()) != bool(await marker()): promise += ', its label not with its light'
            await pg.mouse.down(); await pg.mouse.move(x + by, y + by, steps=2)
            grabbed = await pg.evaluate("!!$('ghost')")
            if grabbed: await pg.mouse.move(*tray_middle, steps=2)
            await pg.mouse.up(); await pg.wait_for_function("$('readout').dataset.said !== 'Adding…'")
            await settle()   # (a × clicked slides its tile to the tray)
            end = json.loads(await shown_now())
            does = ('copies' if end[0] > start[0] else 'moves') if grabbed else 'clicks ×' if end[3] > start[3] else 'resizes' if end[2] != start[2] else 'pans' if end[1] != start[1] else 'nothing'
            if key: await pg.keyboard.up(key)
            if end != start or does == 'moves': await restore_to(rules_layout); await settle()
            return [promise, does]
        rules_layout = await layout()
        async def own_edge(): await select_for_edges(3); return await point(tile(3), None, at_own_edge)   # the same, once the tile's selected
        points = {'×': lambda: point_at_x(tile(6)), 'row edge': lambda: point(tile(3), None, at_line), 'tile edge': lambda: point(tile(3), None, at_own_edge), 'own edge': own_edge,
                 'middle': lambda: point(tile(3)), 'tray': lambda: point(tile(7)), 'thumbnail': lambda: point(thumbnail(10)), 'hidden thumbnail': lambda: point(thumbnail(8)),
                 'outside': lambda: point(pg.locator('main'), 4, 60)}   # each found just before it's used: finding one can scroll
        on_a_tile = {'Space': ['move', 'pans'], 'ControlOrMeta': ['copy', 'copies']}   # whichever zone it's in (but ⌘ on a row's edge)
        want = {('×', key): ['pointer', 'clicks ×'] for key in (None, 'Space')} | {
            ('row edge', None): ['ns-resize', 'resizes'], ('tile edge', None): ['grab', 'moves'], ('own edge', None): ['ns-resize', 'resizes'], ('own edge', 'Alt'): ['ns-resize', 'resizes'], ('row edge', 'Alt'): ['ns-resize', 'resizes'], ('middle', 'Alt'): ['grab', 'moves'], ('middle', None): ['grab', 'moves'], ('tray', None): ['grab', 'moves'],
            ('thumbnail', None): ['grab', 'copies'], ('thumbnail', 'ControlOrMeta'): ['grab', 'copies'],
            ('hidden thumbnail', None): ['default', 'nothing'], ('outside', None): ['default', 'nothing']} | {
            (zone, key): does for zone in ('row edge', 'tile edge', 'own edge', 'middle', 'tray') for key, does in on_a_tile.items()} | {
            ('row edge', 'ControlOrMeta'): ['ns-resize', 'resizes']}
        got = {(zone, key): await promise_and_press(*await points[zone](), key, 50 if zone == 'own edge' else 6) for zone, key in want}   # (a tile's own edge catches where it was, for a way)
        check('in every zone, with no key, Space, Option and ⌘: the cursor says what a press does, and it does that; an edge that lights up has its label', {spot: got[spot] for spot in want if got[spot] != want[spot]}, {})

        async def double_click(spot):   # each click slipping 1 px, as a hand's can
            x, y = await points[spot]()
            for n in (1, 2): await pg.mouse.move(x, y); await pg.mouse.down(click_count=n); await pg.mouse.move(x + 1, y); await pg.mouse.up(click_count=n)
            await settle(); opened = await pg.is_visible('#crop-editor'); await press('Escape'); return opened
        check('a double-click on a tile opens the crop editor, near its edge too, selected or not, even if the mouse slips a little', [await double_click(spot) for spot in ('middle', 'tile edge', 'row edge', 'own edge')], [True] * 4)

        # What's under the pointer is looked at again after a click, a key or a scroll: the cursor stays meanwhile
        await pg.mouse.move(*await points['row edge']()); await settle()
        await pg.evaluate("() => { window.cursorGone = 0; new MutationObserver(() => document.body.matches('.cursor-set') || cursorGone++).observe(document.body, { attributeFilter: ['class'] }) }")
        async def times_gone(step): await pg.evaluate("cursorGone = 0"); await step; await settle(); return await pg.evaluate("cursorGone")
        async def click_here(): await pg.mouse.down(); await pg.mouse.up()
        check('on an edge, the cursor never goes, even for a moment, as it’s clicked, a key is pressed or it’s scrolled',
              [await times_gone(click_here()), await times_gone(pg.keyboard.press('Shift')), await times_gone(pg.mouse.wheel(0, 1))], [0, 0, 0])

        # Where a tile's let go: what's highlighted is what changes; where it's already there, neither; where it can't go, no-entry
        async def let_go(place):
            x, y = await place(); from_x, from_y = await points['middle']()
            await pg.mouse.move(from_x, from_y); await pg.mouse.down(); await pg.mouse.move(from_x + 6, from_y + 6, steps=2)
            await pg.mouse.move(x, y, steps=2); seen = [bool(await marker()), await under(x, y) == 'not-allowed', 'why' if await says_why() else 'what' if await pointer_label() else '']
            await pg.mouse.up(); await settle(); changed = await layout() != rules_layout
            if changed: await restore_to(rules_layout); await settle()
            return [*seen, changed]
        goes, stays, refused, refused_why = [True, False, 'what', True], [False, False, '', False], [False, True, '', False], [False, True, 'why', False]
        places = {'itself': (lambda: point(tile(3), at_middle, at_middle), stays), 'its own top edge': (points['tile edge'], stays), 'its own left edge': (lambda: point(tile(3), at_line), stays),
                  'between it and the next': (lambda: point(tile(6), at_line), stays), 'a tile': (lambda: point(tile(6)), goes), 'a tile’s top edge': (lambda: point(tile(6), None, at_own_edge), goes),
                  'a row’s edge': (lambda: point(tile(1), None, at_line), goes), 'outside': (points['outside'], goes), 'the tray': (lambda: point(pg.locator('#tray')), [True, False, '', True]),
                  'the toolbar': (lambda: point(pg.locator('#collage-btn')), refused), 'the sidebar': (lambda: point(pg.locator('#picker-count')), refused_why)}
        got = {place: await let_go(at) for place, (at, _) in places.items()}
        check('a tile let go anywhere: [highlighted, no-entry, a label (what it does, or why not), changed] agree', {place: got[place] for place, (_, want) in places.items() if got[place] != want}, {})
        await pg.click('#show-zapped'); await restore_to(before_rules); await settle()

    async def crop_checks():
        await begin([[2, 3], [4], [5, 1], [6, 7, 8], [9, 10]])
        # ── Zooming in a tile ──
        await tile(3).click()   # selected: it stays so, as with anything dragged or scrolled
        box = await tile(3).bounding_box(); shape = await tile_shape(3)
        async def zoom_in():
            await pg.mouse.move(box['x'] + box['width'] * 0.3, box['y'] + box['height'] * 0.3)
            await pg.keyboard.down('Space'); await pg.mouse.wheel(0, -300); await pg.keyboard.up('Space')
        zoomed = {}
        async def zoomed_in(_): zoomed.update(await shown_crop(3)); return [zoomed['w'] < 0.6, abs(await tile_shape(3) - shape) < .001]
        await gesture('Space-scroll zooms in; the tile keeps its shape, and stays selected', zoom_in, zoomed_in, [True, True], moves=False, selected=[3])
        # Space is the app's, but for a box to type in
        await pg.click('#show-used'); await pg.evaluate("main.scrollTo(0, 0)"); ticks = lambda: pg.evaluate("[$('show-used').checked, $('show-zapped').checked, main.scrollTop]")
        ticked = await ticks(); await pg.keyboard.press('Space'); after_click = await ticks() == ticked
        await pg.click('#show-used'); await pg.keyboard.down('Space'); held = [await pg.evaluate("spaceHeld"), await pg.evaluate("dispatchEvent(new Event('blur')), spaceHeld")]; await pg.keyboard.up('Space')
        check('Space neither scrolls nor presses what was last clicked; forgotten when the window’s left', [after_click, held], [True, [True, False]])
        # Tapped on a tile: pan and zoom with no key, until tapped again, Esc, or the pointer's off the tile
        before_tap = await layout(); box = await tile(3).bounding_box(); x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
        async def cursor_now(): await pg.wait_for_timeout(50); return await pg.evaluate(CURSOR)
        await pg.evaluate("addEventListener('wheel', e => window.wheelStopped = e.defaultPrevented)")
        async def pinch(): was = await shown_crop(3); await pg.keyboard.down('Control'); await pg.mouse.wheel(0, -10); await pg.keyboard.up('Control'); return [(await shown_crop(3))['w'] < was['w'], await pg.evaluate("wheelStopped")]
        await pg.mouse.move(x, y); pinched = [await pinch()]; await pg.keyboard.press('Space'); tapped = [await cursor_now()]; pinched.append(await pinch())
        was = await shown_crop(3); await pg.mouse.wheel(0, -100); zoomed_more = await shown_crop(3); await drag_by(x, y, -30, 0); moved = await shown_crop(3)
        tapped += [zoomed_more['w'] < was['w'], moved['x'] > zoomed_more['x'], await cursor_now()]
        await pg.mouse.move(5, 5); await pg.mouse.move(x, y); left_it = await cursor_now()
        await pg.keyboard.press('Space'); await pg.keyboard.press('Space'); twice = await cursor_now()
        await pg.keyboard.press('Space'); await pg.keyboard.press('Escape'); escaped = await cursor_now()
        await pg.keyboard.down('Space'); await pg.mouse.wheel(0, -100); await pg.keyboard.up('Space'); held = await cursor_now()
        check('Space tapped on a tile: scrolling or a pinch zooms and dragging pans with no key held (a pinch without Space leaves the image as it is, nor zooms the page); off once the pointer leaves, tapped again, or Esc; held to zoom, off when let go',
              [pinched, tapped, left_it, twice, escaped, held], [[[False, True], [True, True]], ['move', True, True, 'move'], 'grab', 'grab', 'grab', 'grab'])
        async def tap_works(): await pg.mouse.move(x, y); await pg.keyboard.press('Space'); works = await cursor_now(); await pg.keyboard.press('Escape'); return works
        await type_in('#tile-shape-w', ''); from_box = await tap_works()   # (its menu's clear of the tile)
        await pg.click('#special-tile-btn'); await pg.click('#new-html-tile'); await pg.wait_for_selector('#crop-editor[open]'); await close_editor()
        check('on a tile Space is always the image’s: with the focus in a number box, or back on the Special tile button after Esc (not pressed again)',
              [from_box, await tap_works(), await pg.evaluate("$('crop-editor').open")], ['move', 'move', False])
        await restore_to(before_tap)
        was = await shown_crop(3); as_it_was = await layout()
        async def esc_mid_pan():   # panned, Esc, moved on, let go; whether it had moved
            await pg.mouse.move(x, y); await pg.keyboard.down('Space'); await pg.mouse.down(); await pg.mouse.move(x - 30, y, steps=3); moved = await shown_crop(3) != was
            await pg.keyboard.press('Escape'); await pg.mouse.move(x - 60, y, steps=2); await pg.mouse.up(); await pg.keyboard.up('Space'); return moved
        await gesture('Esc while an image is panned: called off, it’s where it was', esc_mid_pan, lambda moved: awaited(moved, layout()), [True, as_it_was], moves=False)
        rows_were = await rows()
        async def panned(lit):
            x = (await shown_crop(3))['x']; w = (await shown_crop(3))['w']
            await pg.mouse.wheel(0, 100)   # plain scrolling
            return [lit, x > zoomed['x'], await rows() == rows_were, (await shown_crop(3))['w'] == w]
        await tile(3).click()
        await gesture('Space-drag pans the image, from the row’s edge too (no edge lit with Space held; with ⌘, still lit); the tile stays put; plain scrolling doesn’t zoom; it stays selected', lambda: pan(3, -60, 0), panned, [[True, True, False], True, True, True], moves=False, selected=[3])

        # ── Crop editor: square photo 7 to a 2.5:1 strip, with the bottom and top grips ──
        async def crop_7():
            await open_editor(tile(7))
            for edge, dy in (('s', -0.3), ('n', 0.3)):
                grip = await pg.locator(f'#crop-box [data-grip={edge}]').bounding_box(); photo = await pg.locator('#crop-image').bounding_box()
                x, y = grip['x'] + grip['width'] / 2, grip['y'] + grip['height'] / 2
                await pg.mouse.move(x, y); await pg.mouse.down(); await pg.mouse.move(x, y + dy * photo['height'], steps=5); await pg.mouse.up()
            await pg.click('#apply')
        await gesture('the crop editor: the tile takes the crop’s shape; not left selected by the double-click', crop_7, shape_7, 2.5, moves=False)
        async def reset_then_close():
            await open_editor(tile(7))
            name = await pg.text_content('#crop-name')
            await pg.mouse.click(5, 5); still_open = await pg.locator('#crop-editor[open]').count()
            await pg.click('#reset-crop'); await pg.click('#close-btn')
            return [name, still_open]
        await gesture('the crop editor shows the tile’s name; a click outside doesn’t close it; Reset, then ×: nothing changed',
                      reset_then_close, lambda opened: awaited(*opened, shape_7(None)), ['./photo 7.jpg', 1, 2.5], moves=False)
        await open_editor(thumbnail(7), '.preview')
        previewed = [await pg.evaluate("$('crop-image').src") == await tile(7).evaluate("tile => tile.image.src"), await pg.text_content('#crop-name'),
                     await pg.evaluate("[...$('crop-editor').querySelectorAll('button')].filter(b => b.checkVisibility()).map(b => b.id)")]
        await pg.mouse.click(5, 5); closed_outside = await pg.locator('#crop-editor[open]').count()
        await open_editor(thumbnail(7), '.preview'); await pg.click('#close-btn')
        check('thumbnail 7 double-clicked: its screen copy, its name, only ×; a click outside closes it; previewed again, × closes it; not left selected',
              [*previewed, closed_outside, await pg.locator('#crop-editor[open]').count(), await selection()], [True, './photo 7.jpg', ['close-btn'], 0, 0, []])
        await press('Escape')

        # ── HTML tiles: one made, into the collage, stretched, written in and cropped; Export, Save, reopen, ↻ ──
        await save_as('Take 1')
        html = tile_named('HTML 1'); sample = await pg.evaluate("samples.styled")
        async def choose_sample(name): await pg.click('#samples-btn'); await pg.click(f'[data-sample={name}]')
        async def new_html_tile(): await pg.click('#special-tile-btn'); await pg.click('#new-html-tile'); await pg.wait_for_selector('#crop-editor.html-tile[open]')
        await new_html_tile(); await pg.keyboard.type('Hi'); typed = await pg.input_value('#html-text'); await close_editor()
        check('Special tile ▸ HTML: typing goes into the HTML text box at once', typed, 'Hi')
        spacer = tile_named('Spacer')
        async def new_spacer(): await pg.click('#special-tile-btn'); await pg.click('#new-spacer'); await settle()
        async def spacer_made(_): return [await pg.evaluate("tileName(tray.firstChild.tile)"), await spacer.evaluate("({ tile }) => [tile.html, JSON.stringify(tile.page) === JSON.stringify({ ...newPage(collageNow().settings), color: 'collage', shadow: false })]"), await pg.is_visible('#crop-editor')]
        await gesture('Special tile ▸ Spacer: an empty tile at the front of the tray, selected, a new page’s size, the collage’s color, no shadow; the crop editor stays shut', new_spacer, spacer_made, ['Spacer', ['', True], False], moves=True, selected=['Spacer'])
        await press('ControlOrMeta+z'); await settle()
        draft_look = lambda: pg.evaluate("[draftNow().page.color, draftNow().page.shadow, $('page-color').value === collageNow().settings.collageColor]"); match, shadow = 'label:has(#match-collage-on)', 'label:has(#page-shadow-on)'
        await new_html_tile(); await pg.click(match); both = await draft_look(); await pg.click(match); own = await draft_look(); await pg.click(match); await pg.click(shadow)
        await pg.fill('#page-color', '#123456'); picked = [*await draft_look(), await pg.is_checked('#match-collage-on')]; await pg.click('#page-size-btn'); await pg.click('#page-size-menu [data-height="50"]'); sized = await draft_look(); await pg.click('#close-btn')
        check('Collage color ticked: the collage’s, with a shadow; unticked: the color it showed, its own; a color picked unticks it; another size keeps the color and no shadow',
              [both, own, picked, sized], [['collage', True, True], [await pg.evaluate("collageNow().settings.collageColor"), True, True], ['#123456', False, False, False], ['#123456', False, False]])
        await new_html_tile(); await type_in('#page-w', ''); await pg.focus('#page-h'); filled = "+$('page-w').value === newPage(collageNow().settings).width"; emptied = [await pg.evaluate(filled)]   # the size it has already, then another
        await type_in('#page-h', 80); await press('Escape'); emptied += await pg.evaluate(f"[{filled}, $('page-h').value]"); await pg.click('#close-btn')
        check('an HTML tile’s size with the width left empty: a new page’s width', emptied, [True, True, '80'])
        await new_html_tile(); await pg.evaluate("$('page-color').value = '#123456'; $('page-color').oninput()"); page_set = "[+$('page-w').value, +$('page-h').value, $('page-color').value, draftNow().crop]"; choices = pg.locator('#page-size-menu button'); as_shown, already = [], []
        for i in range(await choices.count()):   # the crop box made smaller, then a size chosen: the numbers on it or in its tooltip; undone
            await pg.evaluate("setCropBox({ x: 0.2, y: 0.2, w: 0.5, h: 0.5 })"); before = await pg.evaluate(page_set); image_was = await pg.get_attribute('#crop-image', 'src')
            await pg.click('#page-size-btn'); shown = await choices.nth(i).evaluate("choice => (choice.textContent ? choice.title : getComputedStyle(choice, '::after').content).match(/[0-9]+/g).map(Number)")
            await choices.nth(i).click(); after = await pg.evaluate(page_set); drawn = await pg.get_attribute('#crop-image', 'src') != image_was
            await pg.click('#page-size-btn'); blue = await pg.evaluate("[...document.querySelectorAll('#page-size-menu .current')].length") == 1 and await choices.nth(i).evaluate("choice => choice.matches('.current')"); await press('Escape')
            if shown == before[:2]: already.append([after == before, not drawn, blue]); continue   # the size it has: nothing changes
            await press('ControlOrMeta+z'); undone = await pg.evaluate(page_set)
            as_shown.append([after == [*shown, '#123456', await pg.evaluate("wholeCrop")], drawn, blue, undone == before])
        await pg.click('#close-btn')
        check('an HTML tile’s Size menu: each choice sets the size it shows, drawn at once, its color kept and the crop box the whole page; it alone is blue; one undo step; the size it has already changes nothing', [len(as_shown) > 1, [seen for seen in as_shown if not all(seen)], already], [True, [], [[True] * 3]])
        async def made_and_closed(): tiles = await pg.evaluate("allTiles(collageNow()).length"); await new_html_tile(); await pg.click('#close-btn'); return tiles
        async def none_made(tiles): return [await pg.evaluate("allTiles(collageNow()).length") - tiles, await pg.is_visible('#crop-editor')]
        await gesture('Special tile ▸ HTML, then ×: no tile made (nor an undo step)', made_and_closed, none_made, [0, False], moves=False)
        # A spacer in a tile's place: it's the size of that, whatever that is, till it's written on
        collage_was = await layout(); await pg.evaluate("setSettings({ shadowStrength: 0.5 }); putSpots(spacersLeft(spotsNow(), [collageNow().tiles[0].id]))"); await settle(); await pg.evaluate("main.scrollTo(0, 0)")
        fits = lambda of: of.evaluate("({ tile }) => [isLevel(round(tile.page.width / tile.page.height), round(spotShape(tile.sides))), showsPartNow(tile) || canRestoreNow(tile), JSON.stringify(tile.crop) === JSON.stringify(wholeCrop)]")
        async def pointed_at(of):   # outlined or not, pointed at and then not; and whether what it says there is its size
            await of.hover(); look = "el => getComputedStyle(el).outlineStyle !== 'none'"; seen = [await of.evaluate(look), await of.evaluate("el => /[0-9]/.test(getComputedStyle(el, '::before').content)")]
            await pg.mouse.move(5, 5); return [*seen, await of.evaluate(look)]
        spacer_pointed_at = await pointed_at(spacer)
        counted = lambda: pg.evaluate("""() => { const { tiles } = collageNow(), photos = tiles.filter(isPhoto).length, spacers = tiles.filter(isSpacer).length;   // what the readout counts, and what there is
            const said = $('readout').firstChild.textContent, count = word => +(said.match(new RegExp(`([0-9]+) ${word}`))?.[1] ?? 0); return [[count('photo'), count('HTML tile'), count('spacer')], [photos, tiles.length - photos - spacers, spacers]] }""")
        counts = [await counted()]
        by_neighbor = await pg.evaluate("""() => { const [{ id }] = spotsNow(), rightNow = () => oneWith(spotsNow(), id).right, width = rightNow();   // the divider beside it pushed in, as a drag does
            moveEdge(lineAt(id, 'right'), -.1); const narrower = rightNow() < width - .05; restoreImages([{ id }]); return [narrower, rightNow() < width - .05] }""")
        check('the divider beside a spacer pushed in: it’s only narrower, all of it shown, and Restore images leaves it so', [by_neighbor, await fits(spacer)], [[True, True], [True, False, True]])
        kept_shape = await pg.evaluate("() => { const text = layout(), [tile] = collageNow().tiles, shape = spotShape(tile.sides); place([tile], { zone: 'tray' }); const inTray = defaultShapeNow(collageNow().tray[0]); restore(JSON.parse(text)); return Math.abs(inTray / shape - 1) < .001 }")
        right, middle, width = await spacer.evaluate("({ tile }) => { const { x, y, w, h } = screenBox(tile.sides); return [x + w, y + h / 2, w] }")
        in_tray_were = await pg.evaluate("tray.childElementCount"); off = await border_middle()
        await pg.mouse.move(right + off, middle); await pg.mouse.down(); await pg.mouse.move(right - width / 2, middle); await pg.mouse.move(right - width * 2, middle); await pg.mouse.up(); await settle()
        covered = [await spacer.count(), await pg.evaluate("tray.childElementCount") - in_tray_were]; await press('ControlOrMeta+z'); await settle()
        check('a spacer in the tray keeps the shape it had; an edge dragged over one closes it, nothing to the tray', [kept_shape, covered], [True, [0, 0]])
        sized = await pg.evaluate("""() => { const text = layout(), { settings } = collageNow(), was = collageNow().tiles.find(isSpacer);   // given another page size, as Apply does
            change(applied(collageNow(), withPage(draftFrom(was, settings), { ...was.page, width: 900, height: 300 }, settings))); const shape = spotShape(oneWith(collageNow().tiles, was.id).sides); restore(JSON.parse(text)); return Math.abs(shape / 3 - 1) < .01 }""")
        there_and_back = await pg.evaluate("""() => { const text = layout(), one = collageNow().tiles.find(isSpacer), next = collageNow().tiles.find(tile => !isSpacer(tile));   // to the tray, and back beside the one it was beside
            place([one], { zone: 'tray' }); place([collageNow().tray[0]], lineAt(next.id, 'left')); const { sides } = oneWith(collageNow().tiles, one.id); restore(JSON.parse(text)); return isSameSize(one.sides, sides) }""")
        check('a spacer given another Size: that shape, in the collage; sent to the tray and put back: the size it was', [sized, there_and_back], [True, True])
        text_sizes = await pg.evaluate('''() => { const text = layout();   // of a tall one and a low one, across the top: how large a px of their page is
            return [.5, .05].map(height => { putSpots([{ left: 0, right: 1, top: 0, bottom: height }, ...spotsNow().map(spot => withSides(spot, side => spot[side] + height, ['top', 'bottom']))]);
              const { sides, page } = collageNow().tiles[0]; restore(JSON.parse(text)); return shareBox(sides, gapNow()).w / page.width }) }''')
        check('a tall spacer and a low one: text is as large on both', abs(text_sizes[0] / text_sizes[1] - 1) < .01, True)
        shape_was = await spacer.evaluate("({ tile }) => JSON.stringify([tile.sides, tile.page.width])")
        await spacer.dblclick(); await pg.wait_for_selector('#crop-editor[open]'); await pg.fill('#html-text', 'Our trip'); await pg.click('#apply')
        check('a spacer is outlined while it’s pointed at, with no size; written on, it has its size and no outline', [spacer_pointed_at, await pointed_at(html)], [[True, False, False], [False, True, False]])
        counts.append(await counted()); check('the readout counts the photos, HTML tiles and spacers: a spacer, then written on', [[said == there for said, there in counts], [there[2] for _, there in counts]], [[True] * 2, [1, 0]])
        same_size = await html.evaluate("({ tile }) => JSON.stringify([tile.sides, tile.page.width])") == shape_was
        await pg.evaluate("moveEdge(lineAt(spotsNow()[0].id, 'right'), .08)"); written_on = await fits(html)
        await html.dblclick(); await pg.wait_for_selector('#crop-editor[open]'); await pg.fill('#html-text', ''); await pg.click('#apply')
        check('a title written on a spacer: the size it was; then resized, it’s trimmed as any HTML tile, with a ⤢; its text deleted, it’s a spacer, the size of its place again', [same_size, written_on[1], await spacer.count() == 1, await fits(spacer)], [True, True, True, [True, False, True]])
        joined, cropped = await pg.evaluate('''() => { const text = layout(), { settings } = collageNow();
            const blanked = draft => change(applied(collageNow(), { ...draft, html: '', page: { ...draft.page, ...spacerPage } })), spacers = () => collageNow().tiles.filter(isSpacer).length;
            restore(inPlaces({ rows: [[newHtmlTile(collageNow()), { type: 'spacer' }, photoEntry('./photo 1.jpg')]] })); blanked(draftFrom(collageNow().tiles[0], settings)); const joined = spacers();
            blanked(withCrop(draftFrom(newHtmlTile(collageNow()), settings), { x: 0, y: 0, w: .5, h: 1 })); const cropped = currentShapeNow(collageNow().tray[0]) / cropShape(newHtmlTile(collageNow())); restore(JSON.parse(text)); return [joined, cropped] }''')
        check('an HTML tile blanked beside a spacer: they’re one; a cropped one blanked: a spacer the size of its crop', [joined, round(cropped, 2)], [1, .5])
        # Each kind of tile, in the collage, in the tray and new, edited each way in the crop editor, then saved and opened again. Not covered: texts, and a zoom
        not_as_saved = await pg.evaluate('''() => { const html = name => ({ type: 'html', name, html: 'x' }), spacer = { type: 'spacer' }, photo = n => photoEntry(`./photo ${n}.jpg`), wrong = [];
            const start = collageFrom({ ...inPlaces({ rows: [[photo(1), html('A'), spacer]] }), tray: [photo(2), html('B'), spacer] }, photoNow), { settings } = start;
            const cropped = draft => withCrop(draft, { x: .1, y: .1, w: .5, h: .8 }), blanked = draft => isPhoto(draft) ? draft : { ...draft, html: '', page: { ...draft.page, ...spacerPage } };
            const edits = { 'left as it was': draft => draft, cropped, 'written on': draft => ({ ...draft, html: 'Our trip' }), blanked, 'cropped and blanked': draft => blanked(cropped(draft)) };
            const shown = collage => JSON.stringify(allTiles(collage).map(tile => [tileName(tile), tile.sides && placeOf(tile.sides), round(currentShape(tile, settings)), rounded(shownCrop(tile, settings)), canRestore(tile, settings)]));
            for (const [edit, edited] of Object.entries(edits)) for (const tile of [...allTiles(start), newHtmlTile(start)]) {
              const collage = applied(start, edited(draftFrom(tile, settings))), text = collage && savedTextOf(collage), opened = collage && collageFrom(JSON.parse(text), photoNow);
              if (!collage || savedTextOf(opened) !== text || shown(opened) !== shown(collage)) wrong.push(`${tileName(tile)}, ${tile.sides ? 'in the collage' : 'not in it'}: ${edit}`); }
            return wrong }''')
        check('every kind of tile, edited each way in the crop editor, then saved and opened again: as it was', not_as_saved, [])
        looks = lambda of=spacer: of.evaluate("el => [el.image.src === colorImage(collageNow().settings.collageColor, el.tile.page), getComputedStyle(el).boxShadow === 'none']")
        followed = [await looks()]; await pg.evaluate("setSettings({ collageColor: '#224466' })"); followed.append(await looks())
        await pg.evaluate("restore(JSON.parse(layout()))"); followed.append(await looks())
        await spacer.dblclick(); await pg.wait_for_selector('#crop-editor[open]'); await pg.fill('#page-color', '#cc8844'); await pg.click('#apply'); picked = await looks(html)
        check('it’s in the collage’s color, with no shadow, also once that changes and the collage is opened again; with a color picked, that, still with no shadow, and a name', [followed, picked], [[[True, True]] * 3, [False, True]])
        await restore_to(collage_was); await settle()
        async def make_styled(): await new_html_tile(); await choose_sample('styled'); await pg.click('#apply'); await settle()
        await gesture('Special tile ▸ HTML, Samples ▸ Styled text, Apply: a tile at the front of the tray, with that HTML on its page', make_styled,
                      lambda _: awaited(pg.evaluate("tray.firstChild.tile.name"), html.evaluate("({ tile }) => [tile.html, tile.page.width, tile.page.height]")),
                      ['HTML 1', [sample, *await pg.evaluate("[newPage(collageNow().settings).width, newPage(collageNow().settings).height]")]], moves=True)
        k = await pg.evaluate(f"({NUMBER})(collageNow().tiles[0])"); await pg.evaluate("main.scrollTo(0, 0)")
        box = await tile(k).bounding_box(); await drag(html, box['x'] + box['width'] - at_own_edge, box['y'] + box['height'] / 2)
        box = await html.bounding_box()
        async def stretched(_):
            now = await html.bounding_box()
            return [await html.evaluate("tile => !!tile.closest('#collage')"), round(now['height'] - box['height']), round(now['width'] - box['width'])]
        under_it = await border_middle()
        await gesture('into the collage beside a tile; the edge under it dragged 300 px: 300 taller, as wide',
                      lambda: drag_by(box['x'] + box['width'] / 2, box['y'] + box['height'] + under_it, 0, 300), stretched, [True, 300, 0], moves=False)
        w = await html.evaluate("({ tile }) => tile.crop.w")
        drawn = lambda: pg.evaluate("$('crop-layer').src")
        async def write_in_html():
            await open_editor(html, '.html-tile'); was = await drawn()
            await pg.fill('#html-text', '<p style="font-size: 60px">Merry Christmas</p>'); typed = await drawn()
            await pg.click('#redraw'); refreshed = await drawn()
            await pg.evaluate("$('page-color').value = '#f6efe0'; $('page-color').oninput()")
            grip = await pg.locator('#crop-box [data-grip=e]').bounding_box(); photo = await pg.locator('#crop-image').bounding_box()
            await drag_by(grip['x'] + grip['width'] / 2, grip['y'] + grip['height'] / 2, -0.2 * photo['width'], 0)
            await pg.click('#apply')
            return [typed == was, refreshed != was]
        async def written(drawing): return [*drawing, *await html.evaluate("({ tile }) => [tile.html, tile.page.color]"), round(w - await html.evaluate("({ tile }) => tile.crop.w"), 2)]
        await gesture('double-click: the crop editor with the HTML text box and color; written in (drawn on ↻, not as typed), a color chosen, cropped 20% narrower, Apply',
                      write_in_html, written, [True, True, '<p style="font-size: 60px">Merry Christmas</p>', '#f6efe0', 0.2], moves=False)
        await press('Escape')
        async def crop_box_moved():
            await open_editor(html); was = await pg.evaluate("draftNow().crop"); photo = await pg.locator('#crop-image').bounding_box()
            box = await pg.locator('#crop-box').bounding_box(); await drag_by(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2, 0.1 * photo['width'], 0); moved = await pg.evaluate("draftNow().crop")
            grip = await pg.locator('#crop-box [data-grip=w]').bounding_box(); await drag_by(grip['x'] + grip['width'] / 2, grip['y'] + grip['height'] / 2, 0.1 * photo['width'], 0); narrowed = await pg.evaluate("draftNow().crop")
            await pg.click('#close-btn')
            return [[round(b['x'] - a['x'], 2), round(b['w'] - a['w'], 2), b['y'] == a['y'], b['h'] == a['h']] for a, b in ((was, moved), (moved, narrowed))]
        check('the crop box dragged by its inside: it moves, the same size; by its left edge: its right side stays; closed, nothing kept', await crop_box_moved(), [[0.1, 0, True, True], [0.1, -0.1, True, True]])
        pane = lambda: pg.is_visible('#html-text')
        await pg.evaluate("navigator.clipboard.writeText = text => Promise.resolve(window.copied = text)")
        async def write_on_photo():
            await open_editor(tile(k), ':not(.html-tile)')
            closed = await pane(); await pg.click('#html-toggle'); await settle(); opened = await pane()
            copy_hidden = await pg.is_hidden('#copy-ai-prompt')
            await pg.fill('#html-text', 'Summer'); await pg.click('#apply')
            return [closed, opened, copy_hidden]
        async def written_on(seen):
            on_photo = await tile(k).evaluate("el => [el.tile.html, !!el.layer.getAttribute('src')]")
            await open_editor(tile(k)); open_again = await pane(); await pg.click('#close-btn')
            return [*seen, on_photo, open_again]
        await gesture('a photo tile: its editor with the HTML pane closed, the HTML button opens it; Copy AI prompt hidden, with no request; '
                      'written on, its text over it, and the pane open next time', write_on_photo, written_on,
                      [False, True, True, ['Summer', True], True], moves=False)
        await press('Escape')
        async def sample_on_photo():
            await open_editor(tile(k), ':not(.html-tile)')
            before = await pg.evaluate("[$('page-w').value, JSON.stringify(draftNow().crop), $('crop-layer').src]")
            await choose_sample('styled')
            after = await pg.evaluate("[$('page-w').value, JSON.stringify(draftNow().crop), $('crop-layer').src, $('html-text').value == samples.styled]")
            await pg.click('#apply')
            return [after[0] == before[0], after[1] == before[1], after[2] != before[2], after[3]]
        async def sample_written(seen): return [*seen, await tile(k).evaluate("({ tile }) => tile.html") == await pg.evaluate("samples.styled")]
        await gesture('a photo tile: Samples ▸ Styled text replaces its HTML and is drawn at once, its page and crop box kept; Apply',
                      sample_on_photo, sample_written, [True, True, True, True, True], moves=False)
        # What's drawn in a layer fills just this part of it, with Pattern (its stripes reach every side): how far off, at most, as shares of it
        await pg.evaluate('''() => { window.sidesOfDrawn = async layer => {
          await layer.decode();
          const n = 400, ctx = new OffscreenCanvas(n, n).getContext('2d'); ctx.drawImage(layer, 0, 0, n, n);
          const { data } = ctx.getImageData(0, 0, n, n), across = [], down = [];
          for (let i = 0; i < n * n; i++) if (data[i * 4 + 3]) across.push(i % n), down.push(Math.floor(i / n));
          return [across, down].map(list => list.reduce((least, one) => Math.min(least, one))).concat([across, down].map(list => list.reduce((most, one) => Math.max(most, one)) + 1)).map(px => px / n);
        }; window.offFrom = async (layer, { x, y, w, h }) => {
          const [left, top, right, bottom] = await sidesOfDrawn(layer);
          return Math.max(...[left - x, top - y, right - x - w, bottom - y - h].map(Math.abs));
        } }''')
        in_editor = lambda: pg.evaluate("async () => await offFrom($('crop-layer'), draftNow().crop) < 0.02")
        on_tile = lambda: tile(k).evaluate("async el => await offFrom(el.layer, shownCropNow(el.tile)) < 0.02")
        before = await layout()
        await open_editor(tile(k), ':not(.html-tile)')
        await pg.evaluate("setCropBox({ x: 0.3, y: 0.2, w: 0.4, h: 0.5 })"); await choose_sample('pattern'); filled = [await in_editor()]
        await pg.evaluate("setCropBox({ x: 0.1, y: 0.3, w: 0.6, h: 0.6 })"); filled.append(await in_editor())
        await choose_sample('prompt'); await pg.click('#copy-ai-prompt'); says = await pg.text_content('#copy-ai-prompt')
        wide, tall = map(int, re.search(r'(\d+) px wide and (\d+) px tall', await pg.evaluate("copied")).groups()); shape = await pg.evaluate("cropShape(draftNow())")
        await pg.evaluate("setCropBox({ x: 0.1, y: 0.2, w: 0.5, h: 0.7 })"); says_then = await pg.text_content('#copy-ai-prompt')
        check('Copy AI prompt on a cropped photo gives the crop’s shape; the crop changed, the button is ready to copy again', [abs(wide / tall / shape - 1) < 0.01, says != says_then], [True, True])
        await choose_sample('pattern'); await pg.click('#apply'); await settle(); filled.append(await on_tile())
        await tile(k).evaluate("({ tile }) => setTile(tile, { zoom: 2, centeredOn: { x: 0.4, y: 0.4 } })"); filled.append(await on_tile())   # panned
        await pg.evaluate("trimAll()"); filled.append(await on_tile())   # another shape in the layout
        await press('ControlOrMeta+z'); await settle(); filled.append(await on_tile())
        await restore_to(await layout()); filled.append(await on_tile())
        check('HTML on a photo is laid out on what the tile shows: in the crop editor, and as the crop box changes; applied, panned, resized, undone, and opened again', filled, [True] * 7)
        # A text turned into HTML: where it's drawn, as shares of the crop, as a text, then as HTML, then with another crop
        in_crop = lambda: pg.evaluate("async () => { const [left, top, right, bottom] = await sidesOfDrawn($('crop-layer')), { x, y, w, h } = draftNow().crop; return [(left - x) / w, (top - y) / h, (right - x) / w, (bottom - y) / h] }")
        await open_editor(tile(k), ':not(.html-tile)')
        await pg.fill('#html-text', ''); await pg.evaluate("setCropBox({ x: 0.2, y: 0.2, w: 0.6, h: 0.6 })")
        box = await pg.locator('#crop-box').bounding_box(); await pg.mouse.click(box['x'] + 0.1 * box['width'], box['y'] + 0.8 * box['height']); await pg.keyboard.type('Tom & Ann')
        await pg.evaluate("$('crop-layer').src = layerImage({ ...draftNow(), html: '', texts: textsKept(draftNow()) }, cropToShow())"); places = [await in_crop()]
        text_was = await pg.evaluate("JSON.stringify(textsKept(draftNow()))"); await pg.click('#text-to-html'); places.append(await in_crop())
        turned_into = await pg.evaluate("[textsKept(draftNow()) ?? null, $('html-text').value.includes('Tom &amp; Ann')]")
        await press('ControlOrMeta+z'); undone = await pg.evaluate("[JSON.stringify(textsKept(draftNow())), $('html-text').value]"); await press('ControlOrMeta+Shift+z')
        await pg.evaluate("setCropBox({ x: 0.4, y: 0.1, w: 0.4, h: 0.4 })"); places.append(await in_crop()); await pg.click('#close-btn')
        check('a text turned into HTML: drawn where it was, and in the same place with another crop; one undo step',
              [turned_into, undone == [text_was, ''], [max(abs(a - b) for a, b in zip(places[0], place)) < 0.02 for place in places[1:]]], [[None, True], True, [True, True]])
        await restore_to(before); await settle()

        # ── Texts: written on a photo tile, moved, widened; Export, Save and reopen below ──
        async def on_image(x, y): box = await pg.locator('#crop-image').bounding_box(); return box['x'] + x * box['width'], box['y'] + y * box['height']
        texts = lambda: tile(k).evaluate("({ tile }) => tile.texts ?? null")
        pick_color = lambda color: pg.evaluate("color => { $('text-color').value = color; $('text-color').dispatchEvent(new Event('input', { bubbles: true })) }", color)   # the text's, in the popup
        async def write_text():
            await open_editor(tile(k))
            hint = [await pg.is_visible('#type-hint')]; box_was = await pg.evaluate("JSON.stringify(draftNow().crop)")
            await pg.mouse.click(*await on_image(0.3, 0.3)); hint.append(await pg.is_visible('#type-hint')); started = await pg.evaluate("[textWritten().text.w, textWritten().text.size]")
            await pg.keyboard.type('Tom & a'); await press('Enter'); await pg.keyboard.type('x'); await press('Backspace'); await press('ControlOrMeta+b'); await pg.keyboard.type('b')
            await pick_color('#ff00ff')
            await pg.click('#text-size'); await press('ArrowUp'); await press('Enter'); await pg.keyboard.type('c')
            frame = await pg.locator('#text-frame').bounding_box(); await drag_by(frame['x'] + 30, frame['y'] + 1, 40, 30)
            frame = await pg.locator('#text-frame').bounding_box(); await drag_by(frame['x'] + frame['width'] - 3, frame['y'] + 20, 50, 0)
            await press('Escape'); still_open = await pg.is_visible('#crop-editor')
            same_box = await pg.evaluate("JSON.stringify(draftNow().crop)") == box_was
            await pg.click('#apply')
            return [hint, still_open, same_box, started]
        async def text_written(seen):
            *seen, (w_started, size_started) = seen
            text = (await texts() or [{}])[0]
            return [*seen, text.get('content'), text.get('color'), text.get('size', 0) > size_started, text.get('x', 0) > 0.3, text.get('w', 0) > w_started]
        await gesture('a photo tile: a click on its image writes there, Enter and ⌘B too, the hint gone; its color and size set, typing goes on; dragged by its frame, and wider by its right edge, '
                      'the crop box left alone; Esc: done writing, the editor open; Apply', write_text, text_written,
                      [[True, False], True, True, 'Tom &amp; a\n<b>bc</b>', '#ff00ff', True, True, True], moves=False)
        async def text_again():
            was = await texts(); await open_editor(tile(k)); hint = await pg.is_visible('#type-hint')
            shown = await pg.evaluate("textsKept(draftNow())"); box = await pg.locator('.text-box').bounding_box()
            await pg.mouse.click(box['x'] + 10, box['y'] + 10); writing = await pg.evaluate("!!textWritten()"); await pg.mouse.click(*await on_image(0.9, 0.9)); done = await pg.evaluate("!textWritten()")
            await close_editor()
            return [hint, shown == was, writing, done, await texts() == was]
        check('opened again: no hint, its text as it was; a click on it writes in it, one off it only finishes; Esc closes the editor, nothing changed', await text_again(), [False, True, True, True, True])
        await open_editor(tile(k))
        await pg.mouse.click(*await on_image(0.3, 0.6)); await pg.keyboard.type('one '); await press('ControlOrMeta+b'); await pg.keyboard.type('bold'); await pg.click('label:has(#text-center)')
        await press('Escape'); box = await pg.locator('.text-box >> nth=-1').bounding_box(); await pg.mouse.click(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
        await press('Enter'); await pg.keyboard.type('two')
        lines = await pg.evaluate("""() => { const box = textWritten(), middle = r => (r.left + r.right) / 2, words = document.createRange(); words.selectNodeContents(box);
          const lines = Map.groupBy([...words.getClientRects()].filter(r => r.width > 1), r => Math.round(r.bottom / 5));
          return [box.textContent.trim(), lines.size, [...lines.values()].every(rects => Math.abs((Math.min(...rects.map(r => r.left)) + Math.max(...rects.map(r => r.right))) / 2 - middle(box.getBoundingClientRect())) < 4)] }""")
        await press('Escape'); await close_editor()
        check('a line with a bold word, centered; done, then written in again: Enter and more go at its end; two lines, each in the middle of the box', lines, ['one bold\ntwo', 2, True])
        async def start_text(across):   # in the editor opened, a new text that far across the crop
            await open_editor(tile(k))
            await pg.mouse.click(*await on_image(*await pg.evaluate("across => [draftNow().crop.x + draftNow().crop.w * across, draftNow().crop.y + draftNow().crop.h * .3]", across)))
        async def text_grown():
            box_now = lambda: pg.evaluate("(textBox => { const { x, w } = textBox.text; return [w, Math.round(textBox.offsetHeight / cssPx('line-height', textBox)), x >= draftNow().crop.x && x + w <= draftNow().crop.x + draftNow().crop.w] })($('text-boxes').lastChild)")   # its width and lines, and whether it's in the crop
            await start_text(.9)
            sizes = [await box_now()]
            for words in ('Happy', ' birthday', '\n', 'to you'):
                await (press('Enter') if words == '\n' else pg.keyboard.type(words)); sizes.append(await box_now())
            await press('Escape'); done = await box_now()
            async def write_more(words):   # in the same text, once it's applied and the editor opened again
                await pg.click('#apply'); await open_editor(tile(k))
                inside = await pg.locator('.text-box >> nth=-1').bounding_box(); await pg.mouse.click(inside['x'] + 10, inside['y'] + 10); await pg.keyboard.type(words)
            await write_more(' and all of you'); more = await box_now()
            frame = await pg.locator('#text-frame').bounding_box(); await drag_by(frame['x'] + frame['width'] - 3, frame['y'] + 20, -40, 0)
            await press('Escape'); dragged = await box_now(); await write_more(' and you and you'); kept = await box_now()
            await press('Escape'); await close_editor()
            (empty, *_), (happy, *_), (birthday, *_), (entered, *_), (to_you, *_) = sizes
            return [empty < happy < birthday, birthday == entered == to_you == done[0], [lines for _, lines, _ in sizes], all(in_crop for *_, in_crop in [*sizes, more]),
                    [more[0] > done[0], more[1]], [dragged[0] < more[0], kept[0] == dragged[0], kept[1] > dragged[1]]]
        check('a new text, clicked near the right edge: its box grows with its longest line, in the crop, no word broken; written in again, still so; its right edge dragged, it keeps that width: more words wrap', await text_grown(),
              [True, True, [1, 1, 1, 2, 2], True, [True, 2], [True, True, True]])
        async def text_in_place():
            await start_text(.3)
            await pg.keyboard.type('Rome'); await press('Escape')
            async def write_at(changes): await pg.evaluate(f"(textBox => {{ setText(textBox.text.id, ({changes})(textBox.text)); writeText(textBox) }})($('text-boxes').lastChild)")   # the text put there, and written in
            left_right = lambda: pg.evaluate("(({ x, w }) => [x, x + w])($('text-boxes').lastChild.text)")
            await write_at("({ w }) => ({ x: round(draftNow().crop.x + draftNow().crop.w - w / 2) })"); at_edge = await left_right()
            await pick_color(await pg.input_value('#text-color')); await press('Escape'); left_alone = await left_right()
            await write_at("() => ({})"); await pg.keyboard.type(' again'); longer = await left_right(); await press('Escape')
            await write_at("({ w }) => ({ x: round(draftNow().crop.x + (draftNow().crop.w - w) / 2), center: true })"); await pg.keyboard.type(' too'); centered = await left_right()
            middle = await pg.evaluate("draftNow().crop.x + draftNow().crop.w / 2")
            await press('Escape'); await close_editor()
            return [left_alone == at_edge, longer[0] < at_edge[0], abs(longer[1] - at_edge[1]) < .001, abs(sum(centered) / 2 - middle) < .001]
        check('a text put past the right edge: written in, or its color set, it isn’t moved; more words, it grows to the left; a centered one grows both ways', await text_in_place(), [True] * 4)
        async def text_tools():
            all_texts = lambda: pg.evaluate("textsKept(draftNow()).map(({ content, x, y, shadow }) => ({ content, x, y, shadow }))")
            async def drag_frame(dy): frame = await pg.locator('#text-frame').bounding_box(); return await drag_by(frame['x'] + 30, frame['y'] + 1, 0, dy)
            shadow_drawn = lambda: pg.evaluate("getComputedStyle(textWritten()).textShadow")
            await start_text(.2); before = len(await all_texts())   # (not the new one, still empty)
            await pg.keyboard.type('Os'); await pg.evaluate("$('text-center').checked && $('text-center').click()"); await pg.click('#center-across')
            centered = await pg.evaluate("(({ x, w, center }) => [Math.abs(x + w / 2 - draftNow().crop.x - draftNow().crop.w / 2) < .001, center])(textWritten().text)"); await pg.click('#center-down')
            centered.append(await pg.evaluate("(([text, crop]) => Math.abs(text - crop) < 1)([textWritten(), $('crop-box')].map(el => { const { top, height } = el.getBoundingClientRect(); return top + height / 2; }))")); await pg.keyboard.type('lo')
            none = await shadow_drawn(); await pg.click('label:has(#text-shadow-on)'); shadows = [none]
            for color in ('#ffffff', '#000000'):
                await pick_color(color); shadows.append(await shadow_drawn())
            await copy_drag(drag_frame(60)); await press('Escape'); left, dragged = (await all_texts())[before:]
            drawn = await pg.evaluate("textsDrawn(textsKept(draftNow()), pageOf(draftNow())).split('text-shadow').length - 1")
            box = await pg.locator('.text-box >> nth=-1').bounding_box(); await copy_drag(drag_by(box['x'] + 10, box['y'] + 10, 0, 40)); three = len(await all_texts()) - before
            box = await pg.locator('.text-box >> nth=-1').bounding_box(); await pg.mouse.move(box['x'] + 10, box['y'] + 10); x_btn = pg.locator('#text-layer .round-btn'); x_shown = [await x_btn.is_visible()]
            await pg.mouse.click(box['x'] + 10, box['y'] + 10); x_shown.append(await x_btn.is_visible()); await press('Escape'); await pg.mouse.move(box['x'] + 12, box['y'] + 10); await x_btn.click(); await pg.mouse.move(5, 5); x_shown.append(await x_btn.is_visible())
            after = [len(await all_texts()) - before, await pg.evaluate("!textWritten()"), await pg.is_visible('#text-look'), await pg.is_visible('#crop-editor')]
            await close_editor()
            return [centered, len(set(shadows)) == 3 and none == 'none', [left['content'], dragged['content']], left['shadow'] and dragged['shadow'], left['x'] == dragged['x'] and left['y'] < dragged['y'], drawn, three, x_shown, after]
        check('a text: ↔ and ↕ put it in the middle of the crop, its lines not centered, and typing goes on; its shadow on, another behind light letters than behind dark ones, in the tile’s picture too; '
              '⌘-dragged, as it’s written or not, it leaves a copy where it was; its ×, there with the pointer on it but not as it’s written, takes out only it, the editor still open', await text_tools(),
              [[True, False, True], True, ['Oslo', 'Oslo'], True, True, 2, 3, [True, False, False], [2, True, False, True]])
        async def text_tilted():
            box = pg.locator('.text-box >> nth=-1'); drawn_at = lambda: box.evaluate("box => getComputedStyle(box).rotate"); kept = lambda: pg.evaluate("textsKept(draftNow()).at(-1).angle")
            await start_text(.3); before = await pg.evaluate("textsKept(draftNow())?.length ?? 0"); await pg.keyboard.type('Tilted'); await pg.click('#text-angle'); await pg.keyboard.type('-30'); seen = [await drawn_at()]
            await press('Enter'); await pg.keyboard.type('!'); seen.append(await drawn_at()); await press('Escape'); seen += [await drawn_at(), await kept()]
            seen.append(await pg.evaluate("textsDrawn(textsKept(draftNow()), pageOf(draftNow())).includes('rotate: -30deg')"))
            at = await box.bounding_box(); middle = at['x'] + at['width'] / 2, at['y'] + at['height'] / 2
            await pg.mouse.click(*middle); await pg.click('#text-to-html'); seen.append(await pg.evaluate("$('html-text').value.includes('rotate: -30deg')")); await press('ControlOrMeta+z')
            await pg.mouse.move(*middle); await pg.locator('#text-layer .round-btn').hover(); await pg.mouse.down(); await pg.mouse.up(); seen.append(await pg.evaluate("textsKept(draftNow())?.length ?? 0") == before)
            await close_editor()
            return seen
        check('a text’s angle: tilted as it’s set, upright as it’s written in, tilted again once done, in the tile’s picture and as HTML too; its × takes it out', await text_tilted(),
              ['-30deg', 'none', '-30deg', -30, True, True, True])
        async def text_turned():
            box = pg.locator('.text-box >> nth=-1'); near = lambda one, other: all(abs(a - b) < 1 for a, b in zip(one, other))
            start = lambda: box.evaluate("box => { const { right, top } = box.getBoundingClientRect(); return [right, top] }")   # its top left, a quarter turn clockwise
            middles = lambda: pg.evaluate("[$('text-boxes').lastChild, $('crop-box')].map(el => { const { x, y, width, height } = el.getBoundingClientRect(); return [x + width / 2, y + height / 2] })")
            async def write_again(): at = await box.bounding_box(); await pg.mouse.click(at['x'] + at['width'] / 2, at['y'] + at['height'] / 2)
            async def handle_in(): at = await pg.locator('#text-frame i').bounding_box(); await drag_by(at['x'] + at['width'] / 2, at['y'] + at['height'] / 2, -at['width'], 0)
            await start_text(.3); await pg.keyboard.type('Skating'); await pg.fill('#text-angle', '90'); await pg.click('#center-down'); await pg.click('#center-across'); await press('Escape')
            centered = near(*await middles()); was = await start(); stays = []
            for change in (lambda: pg.keyboard.type(' on ice'), lambda: pg.fill('#text-size', '30'), handle_in):
                await write_again(); await change(); await press('Escape'); stays.append(near(await start(), was))
            await close_editor()
            return centered, stays
        centered, stays = await text_turned()
        check('a text turned, ↕ and ↔ clicked straight from its angle box: it’s in the middle of the crop as it’s seen', centered, True)
        check('a text turned: more words, another size, its right edge dragged: its start stays where it was', stays, [True] * 3)
        async def colors_started():   # on an HTML tile, white but for what its HTML draws: its left half dark
            await new_html_tile(); await pg.fill('#html-text', '<div style="width: 50%; height: 100%; background: #123"></div>'); await pg.click('#redraw'); await pg.evaluate("$('crop-layer').decode()")
            async def color_at(x, y): await pg.mouse.click(*await on_image(x, y)); await pg.keyboard.type('Hi'); return await pg.evaluate("textWritten().text.color")
            colors = [await color_at(.1, .2)]; await press('Escape'); colors.append(await color_at(.6, .2))
            await pick_color('#ff00ff'); await press('Escape')
            colors.append(await color_at(.1, .6)); await press('Escape'); await close_editor()
            return colors
        check('a new text is white where the image is dark, its HTML’s part too, and black where it’s light; once another color’s picked, the next one has that', await colors_started(), ['#ffffff', '#000000', '#ff00ff'])
        async def crop_smaller(): grip = await pg.locator('#crop-box [data-grip=se]').bounding_box(); await drag_by(grip['x'] + 5, grip['y'] + 5, -60, -40)   # in the crop editor
        async def editor_undone():
            now = lambda: pg.evaluate("JSON.stringify([textsKept(draftNow()), draftNow().crop])"); steps = await pg.evaluate("undoSteps()")
            async def text_at(): box = await pg.locator('.text-box >> nth=-1').bounding_box(); return box['x'] + 10, box['y'] + 10
            async def move(): await drag_by(*await text_at(), 30, 30)
            async def write(): await pg.mouse.click(*await text_at()); await pg.keyboard.type(' more'); await pg.click('label:has(#text-shadow-on)'); await press('Escape')
            async def take_out(): await pg.mouse.move(*await text_at()); await pg.click('#text-layer .round-btn')
            await start_text(.3); await pg.keyboard.type('Rome'); await press('Escape'); been = [await now()]
            for do in (move, write, crop_smaller, lambda: pg.click('#reset-crop'), take_out):
                await do(); been.append(await now())
            await pg.mouse.click(*await text_at()); await press('Escape'); back, again = [], []   # (a click in a text that changes nothing: no step)
            for _ in been[1:]: await press('ControlOrMeta+z'); back.append(await now())
            for _ in been[1:]: await press('ControlOrMeta+Shift+z'); again.append(await now())
            await press('ControlOrMeta+z'); await pg.mouse.click(*await text_at()); await pg.keyboard.type('x'); await press('ControlOrMeta+z'); typing = await pg.evaluate("[!!textWritten(), textWritten()?.textContent.endsWith('x')]")
            await press('Escape'); await close_editor(); await pg.wait_for_function("!editorHistory.canUndo()")   # (`close` comes just after)
            return [len(set(been)), back == been[-2::-1], again == been[1:], typing, await pg.evaluate("undoSteps()") == steps]
        check('in the crop editor, ⌘Z takes back one by one a text moved, written in (its words and look one step), the crop box resized and reset, and a text deleted, and ⇧⌘Z does them again; while a text is written in, only the typing; '
              'closed, its steps are gone and the collage has none', await editor_undone(), [5, True, True, [True, False], True])   # (Reset: the whole image, as it opened)
        async def crop_zoomed():
            crop = lambda: pg.evaluate("JSON.stringify(draftNow().crop)")
            async def seen(): image, box = await pg.locator('#crop-image').bounding_box(), await pg.locator('#crop-box').bounding_box(); return image['width'], box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
            await open_editor(tile(k)); was = await crop()
            await crop_smaller(); cropped = await crop(); width, _, _ = await seen(); grips = '#crop-box [data-grip=se]'
            await pg.click('#crop-zoom'); zoomed_width, x, y = await seen(); zoomed = [zoomed_width > width, await pg.is_visible(grips)]
            await drag_by(x, y, 40, 30); kept = await crop() == cropped
            await pg.click('#crop-zoom'); back = [(await seen())[0] == width, await pg.is_visible(grips)]
            await press('ControlOrMeta+z'); undone = await crop() == was   # (the focus on the checkbox)
            await crop_smaller(); await pg.click('#crop-zoom'); await pg.click('#reset-crop'); reset = [await crop() == await pg.evaluate("JSON.stringify(wholeCrop)"), (await seen())[0] == width]
            await close_editor()
            await open_editor(tile(k)); ticked = await pg.is_checked('#crop-zoom')
            await close_editor()
            return [cropped != was, zoomed, kept, back, undone, reset, ticked]
        check('Crop zoom: the image larger, no grips, a drag leaves the crop as it is; unticked, as before, and ⌘Z right after undoes the crop; Reset with it ticked shows the whole image; the editor opened again, not ticked',
              await crop_zoomed(), [True, [True, False], True, [True, True], True, [True, True], False])
        async def tile_view():   # the collage 10% lower, all trimmed
            before = await layout(); tag = lambda: pg.is_visible('#adopt-tile-view')
            now = lambda: tile(k).evaluate("({ tile }) => JSON.stringify([tile.crop, tile.sides])")
            untrimmed = await tile(k).evaluate("el => { restoreImages(collageNow().tiles); return isTrimmedNow(el.tile) }"); await open_editor(tile(k)); tags = [await tag()]; await close_editor()
            trimmed = await tile(k).evaluate("el => { trimAll(); return isTrimmedNow(el.tile) }")
            was = await now(); await open_editor(tile(k)); tags.append(await tag()); await close_editor()
            await start_text(.5); await pg.keyboard.type('Oslo'); await press('Escape'); await pg.click('#apply'); await settle(); text_only = [await now() == was, await tile(k).evaluate("({ tile }) => tile.texts.at(-1).content")]
            shown = await tile(k).evaluate("({ tile }) => JSON.stringify(shownCropNow(tile))"); sides = await tile(k).evaluate("({ tile }) => JSON.stringify(tile.sides)")
            await open_editor(tile(k)); await pg.click('#crop-zoom'); tags.append(await tag()); await pg.click('#crop-zoom'); await crop_smaller(); tags.append(await tag()); await press('ControlOrMeta+z')
            await pg.click('#adopt-tile-view'); tags.append(await tag()); taken = [await pg.evaluate("JSON.stringify(draftNow().crop)") == shown]
            await press('ControlOrMeta+z'); tags.append(await tag()); await pg.click('#adopt-tile-view'); await pg.click('#apply'); await settle()
            taken += [await tile(k).evaluate("({ tile }) => JSON.stringify(tile.crop)") == shown, await tile(k).evaluate("({ tile }) => JSON.stringify(tile.sides)") == sides, await tile(k).evaluate("({ tile }) => !isTrimmedNow(tile)")]
            await press('ControlOrMeta+z'); await settle(); again = await now()   # (trimmed again)
            await open_editor(tile(k)); await pg.click('#discard-tile-view'); dropped = [await tag(), await pg.evaluate("JSON.stringify(cropToShow()) === JSON.stringify(draftNow().crop)")]
            await press('ControlOrMeta+z'); dropped.append(await tag()); await pg.click('#discard-tile-view'); await pg.click('#apply'); await settle()
            dropped += [await tile(k).evaluate("({ tile }, was) => JSON.stringify(tile.crop) === JSON.stringify(JSON.parse(was)[0])", again), await tile(k).evaluate("({ tile }) => isTrimmedNow(tile)")]
            await restore_to(before); return [untrimmed, trimmed, tags, text_only, taken, dropped]
        check('the crop editor on a trimmed tile: what shows is marked, with the crop icon and ×, in Crop zoom too, but not with the crop box changed; a text written: Apply leaves the crop and the place; the crop icon makes it the crop and nothing moves; '
              '× drops it, and the tile shows its whole crop; ⌘Z takes either back', await tile_view(), [False, True, [False, True, True, False, False, True], [True, 'Oslo'], [True] * 4, [False, True, True, True, False]])
        copied = await tile(k).evaluate("""el => { const before = layout();
            const drawnRight = ({ tile, image }) => { const { x, y, w, h } = shownCropNow(tile), at = side => parseFloat(image.style[side]);
              return Math.abs(at('width') - 100 / w) < .01 && Math.abs(at('height') - 100 / h) < .01 && Math.abs(at('left') + 100 * x / w) < .01 && Math.abs(at('top') + 100 * y / h) < .01 };
            restoreImages(collageNow().tiles); trimAll(); const bottom = boundsOf(spotsNow()).bottom, shape = currentShapeNow(el.tile), [copy] = newTilesOf([el.key]);
            putSpots([...spotsNow(), { left: 0, right: 1, top: bottom, bottom: bottom + 2 }]);   // a spacer under it all
            place([copy], { zone: 'middle', at: collageNow().tiles.find(isSpacer).id });
            const its = elements.get(copy.id), seen = [isTrimmedNow(its.tile), Math.abs(currentShapeNow(its.tile) / shape - 1) < 1e-3, drawnRight(its)];
            restore(JSON.parse(before)); return seen }""")
        check('a copy of a trimmed tile put on a spacer, the same shape: drawn as the tile is, not squashed', copied, [True] * 3)
        centered_on = await pg.evaluate("""() => { const before = layout(), seen = [], photo = n => photoEntry(`./photo ${n}.jpg`);
            for (const wide of [false, true]) {
              restore(inPlaces({ rows: [[photo(1), photo(2), photo(3)]] }));
              const start = collageNow(), [first, next, to] = start.tiles, spots = spotsNow(), by = (first.sides.right - first.sides.left) / 4;
              const el = elements.get(first.id), nowShown = () => shownCropNow(el.tile);   // the first tile's, whatever's been done to it
              const drawnRight = () => { const { x, w } = nowShown(), { width, left } = el.image.style; return Math.abs(parseFloat(width) - 100 / w) < .01 && Math.abs(parseFloat(left) + 100 * x / w) < .01 };
              const narrowed = spots.map(spot => spot.id === first.id ? { ...spot, right: spot.right - by } : spot.id === next.id ? { ...spot, left: spot.left - by } : spot);
              putSpots(narrowed, { centered: true }); const inMiddle = nowShown().x;
              change(start); putSpots(narrowed, { centered: false }); seen.push(inMiddle > nowShown().x, drawnRight());   // as with Shift let go, the mouse still
              const { left, right, top, bottom } = to.sides, across = left + (right - left) / 4, down = top + (right - left) / 4, was = middleOf(nowShown());
              putSpots(spotsNow().flatMap(spot => spot.id !== to.id ? spot : wide ? [{ ...spot, bottom: down }, { left, right, top: down, bottom }] : [{ ...spot, right: across }, { left: across, right, top, bottom }]));
              const there = oneWith(spotsNow(), to.id); place([el.tile], { zone: 'middle', at: to.id, fitToPlace: true }); const now = middleOf(nowShown()), own = middleOf(el.tile.crop), same = (a, b) => Math.abs(a - b) < 1e-3;
              seen.push(isSamePlace(el.tile.sides, there), isTrimmedNow(el.tile), drawnRight(), ...(wide ? [same(now.x, own.x), same(now.y, own.y)] : [same(now.x, was.x), !same(now.x, own.x)])); }
            restore(JSON.parse(before)); return seen }"""); await settle()
        check('a photo resized, its left side staying: drawn again as Shift changes that; Option-dropped on a narrower tile, it is centered on the same point; on a lower one, on its middle', centered_on, [True] * 14)
        page_changed = await pg.evaluate("""async () => { const before = layout(), seen = [];
            restore(inPlaces({ rows: [[{ type: 'html', name: 'HTML 1', html: 'x' }, photoEntry('./photo 1.jpg')]] }));
            trimAll(); const [tile] = collageNow().tiles, el = elements.get(tile.id);
            const now = () => [!$('tile-view').hidden, JSON.stringify(cropToShow()) === JSON.stringify(draftNow().crop)];
            openCropEditor(tile); while (!$('crop-editor').open) await new Promise(done => setTimeout(done, 10));
            seen.push(isTrimmedNow(el.tile), ...now());
            $('page-w').value = tile.page.width / 2; $('page-w').onchange(); seen.push(...now()); $('apply').click(); seen.push(isTrimmedNow(el.tile));
            restore(JSON.parse(before)); return seen }"""); await settle()
        check('a trimmed HTML tile given another page size in the crop editor: it will show the whole crop, as it does with Apply', page_changed, [True, True, False, False, True, False])
        async def apply_grayed():
            on = lambda button='#apply': pg.is_enabled(button)
            html_shown = lambda: pg.evaluate("[$('html-text').value, $('crop-layer').src]")
            await open_editor(tile(k)); opened = await on(); was = await html_shown()
            await crop_smaller(); cropped = [await on(), await on('#reset-crop')]; await press('ControlOrMeta+z'); cropped.append(await on())
            await crop_smaller(); await pg.click('#reset-crop'); reset = await on('#reset-crop'); await press('ControlOrMeta+z'); await press('ControlOrMeta+z')
            await pg.click('#crop-zoom'); await pg.click('#crop-zoom'); looked = await on()
            texts_were = await pg.evaluate("$('text-boxes').childElementCount"); await pg.mouse.click(*await on_image(*await pg.evaluate("[draftNow().crop.x + draftNow().crop.w * .5, draftNow().crop.y + draftNow().crop.h * .9]"))); empty = [await pg.evaluate("$('text-boxes').childElementCount") - texts_were, await on()]
            await pg.keyboard.type('A'); lettered = await on(); await press('Backspace'); await press('Escape'); emptied = await on()
            await choose_sample('edge'); sample = [await html_shown() != was, await on()]; await press('ControlOrMeta+z'); sample += [await html_shown() == was, await on()]
            await pg.locator('#html-text').press_sequentially('x'); typed = await on(); await close_editor()
            await new_html_tile(); new = await on(); await close_editor()
            return [opened, cropped, reset, looked, empty, [lettered, emptied], sample, typed, new]
        async def new_tile_undone():
            page_color = lambda: pg.input_value('#page-color')
            await new_html_tile(); await pg.keyboard.type('Hi'); typed = await pg.input_value('#html-text'); await crop_smaller()
            await press('ControlOrMeta+z'); await press('ControlOrMeta+z'); html = [typed, await pg.input_value('#html-text')]; await close_editor()
            await new_html_tile(); was = await page_color(); await pg.fill('#page-color', '#112233'); color = [await page_color() != was]
            await press('ControlOrMeta+z'); color.append(await page_color() == was); await close_editor()
            return [html, color]
        check('⌘Z takes back HTML typed as soon as the editor opened, once the crop after it is undone; and a color just picked', await new_tile_undone(), [['Hi', ''], [True, True]])
        check('Apply is grayed with nothing to apply: as the editor opens, after ⌘Z, Crop zoom, or a text left empty; not once cropped, written on or its HTML changed, nor for a new HTML tile; Reset, while the crop is the whole image; '
              '⌘Z after a sample brings back the HTML, drawn', await apply_grayed(), [False, [True, True, False], False, False, [1, False], [True, False], [True, True, True, False], True, True])
        async def undone_after_typing():   # with the focus last in a box to type in
            await start_text(.3); await pg.keyboard.type('Rome'); await pg.click('#text-size'); await press('Escape'); written = await pg.evaluate("textsKept(draftNow()).length")
            await press('ControlOrMeta+z'); taken_back = written - await pg.evaluate("(textsKept(draftNow()) ?? []).length")
            if not await pg.is_visible('#html-text'): await pg.click('#html-toggle'); await settle()
            await pg.click('#html-text'); await pg.keyboard.type('Hi'); typed = await pg.input_value('#html-text'); box_was = await pg.evaluate("JSON.stringify(draftNow().crop)")
            await crop_smaller(); cropped = await pg.evaluate("JSON.stringify(draftNow().crop)")
            await press('ControlOrMeta+z'); after = [cropped != box_was, await pg.evaluate("JSON.stringify(draftNow().crop)") == box_was, await pg.input_value('#html-text') == typed]
            await close_editor()
            return [taken_back, after]
        check('⌘Z just after a text’s size was typed takes back the text; and after the crop box is dragged with the HTML text box typed in last, the crop, not the typing', await undone_after_typing(), [1, [True, True, True]])
        check('a text’s HTML from a file: only bold, italic and underline kept', await pg.evaluate("textBoxFrom(tileFrom(photoEntry('./a.jpg', { texts: [{ ...newText, content: '<b>a</b><img src=x onerror=alert()><i onclick=alert()>b</i>' }] }), collageNow().settings).texts[0]).innerHTML"), '<b>a</b>b')
        # ── What HTML allows and SVG doesn't ── each still drawn, as is every sample: a comment with "--" in it, a stray quote, names with ":" or "@", a tag missing its ">", control characters
        drawn = await pg.evaluate("""async () => {
          const draws = (html, texts) => { const img = new Image(); img.src = htmlImage(html, newPage(collageNow().settings), wholeCrop, texts); return img.decode().then(() => true, () => false) };
          const faulty = ['<!-- -- a -- --><p>a</p>', '<p style="color: red"">a</p>', '<p v-on:click="b" @click="b">a</p>', '<p>a<o:p>b</o:p></p>', '<b<p>a</p>', '<p>a\\u000bb</p>', 'a\\u000bb', 'a\\ud83db'];
          return Promise.all([...faulty.map(html => draws(html)), ...Object.values(samples).map(html => draws(html)), draws('', [{ ...newText, content: 'a\\u000bb' }])]) }""")
        check('HTML and texts with what SVG doesn’t allow in them are drawn', drawn, [True] * len(drawn))
        await start_text(.3); await pg.evaluate("""() => { const dataTransfer = new DataTransfer(); dataTransfer.setData('text/plain', 'one\\u000btwo');
          textWritten().dispatchEvent(new InputEvent('beforeinput', { inputType: 'insertFromPaste', dataTransfer, bubbles: true, cancelable: true })) }""")
        pasted = await pg.evaluate("textsKept(draftNow()).at(-1).content"); await press('Escape'); await close_editor()
        check('a word processor’s line break pasted in a text is a line break', pasted, 'one\ntwo')
        # ── Apply with no room for the new shape: refused, the editor still open; then one there's room for ──
        async def refused_apply():
            was = await layout(); await pg.evaluate("window.alert = text => window.refusal = text"); await begin([[1, 2]])
            await pg.evaluate("""() => { putRows([['A', 'B'].map(name => newTile({ type: 'html', name }))]); openCropEditor(collageNow().tiles[0]) }"""); await pg.wait_for_selector('#crop-editor[open]')
            before, steps, seen = await layout(), await pg.evaluate("undoSteps()"), []
            await pg.fill('#html-text', 'typed')
            for times in (10000, 2):
                await pg.evaluate("times => { const { settings } = collageNow(); showDraft(withPage(draftNow(), { height: newPage(settings).height * times }, settings)) }", times); await pg.click('#apply'); await settle()
                seen.append([await pg.is_visible('#crop-editor'), await pg.input_value('#html-text'), await layout() == before, await pg.evaluate("undoSteps()") - steps, await pg.evaluate("collageNow().tiles[0].html")])
            told = await pg.evaluate("!!window.refusal"); await restore_to(was); return [told, *seen]
        check('Apply with no room for the new shape: it says so, the collage as it was, the editor open with what was typed; once there’s room, it’s applied, one undo step',
              await refused_apply(), [True, [True, 'typed', True, 0, ''], [False, 'typed', False, 1, 'typed']])
        await press('Escape'); await html.scroll_into_view_if_needed()
        async def copied_html(_):
            pair = await pg.evaluate("[tray.firstChild.tile, collageNow().tiles.find(tile => tile.name)].map(tile => JSON.stringify([tile.name, tile.html, tile.page, tile.crop, tile.centeredOn]))")
            return [pair[0] == pair[1], json.loads(pair[0])[0]]
        await gesture('an HTML tile ⌘-dragged to the tray: a copy, by the same name, with its HTML, page and crop', lambda: copy_drag(to_tray(html)), copied_html,
                      [True, 'HTML 1'], moves=True)
        jpeg_name, jpeg = await exported_jpeg()
        check('the text is in the JPEG, in its color', await pg.evaluate("""async jpeg => {
          const image = await createImageBitmap(new Blob([Uint8Array.fromBase64(jpeg)])), ctx = new OffscreenCanvas(image.width, image.height).getContext('2d'); ctx.drawImage(image, 0, 0);
          const { data } = ctx.getImageData(0, 0, image.width, image.height); let count = 0;
          for (let i = 0; i < data.length; i += 4) count += data[i] > 230 && data[i + 1] < 40 && data[i + 2] > 230;
          return count > 100 }""", jpeg), True)
        await press('ControlOrMeta+s'); await pg.wait_for_function("!isUnsaved()"); text = await layout()
        no_dialog = not await pg.is_visible('#collage-dialog')
        await file_menu('open-folder'); await open_collage('Take 1.pz.json')
        reopened = await layout() == text
        await pg.click('#refresh'); await pg.wait_for_function("$('readout').dataset.said?.startsWith('Read')"); await settle()
        check('Export downloads it, named for the collage; ⌘S saves it (no dialog); reopened (the HTML tile’s copy too), and ↻: just as it was',
              [jpeg_name, no_dialog, reopened, await layout() == text], ['Take 1.jpg', True, True, True])
        await new_html_tile(); await choose_sample('prompt'); opened = await pane()
        await pg.evaluate("$('html-text').value = $('html-text').value.replace(/(\\*\\* REQUEST \\*\\*)[^]*?-->/, '$1\\n\\nA test wish\\n\\n-->')")
        copy_button = lambda: pg.evaluate("[$('copy-ai-prompt').textContent, $('copy-ai-prompt').offsetWidth, $('copy-ai-prompt').disabled]")
        ready = await copy_button(); await pg.click('#copy-ai-prompt'); copied = await pg.evaluate("copied"); says = await copy_button()
        written = await pg.input_value('#html-text'); await pg.fill('#html-text', written + ' '); edited = await copy_button()
        await pg.fill('#html-text', '<!-- ** REQUEST ** -->'); emptied = [await pg.is_visible('#copy-ai-prompt'), await pg.is_disabled('#copy-ai-prompt')]
        await pg.fill('#html-text', '<!-- ** REQUEST ** A test wish'); await pg.click('#copy-ai-prompt'); unclosed = (await pg.evaluate("copied")).endswith('\nA test wish')
        await pg.fill('#html-text', ''); no_request = await pg.is_hidden('#copy-ai-prompt'); await pg.fill('#html-text', written)
        await pg.click('#apply'); await settle()
        check('Special tile ▸ HTML, Samples ▸ AI Prompt: the pane open; Copy AI prompt ends with what’s written under "** REQUEST **"; the button says so, as wide, '
              'until the HTML is edited; grayed with the request emptied, still there with the comment’s end deleted, hidden with no request',
              [opened, copied.rstrip().endswith('A test wish'), says[0] != ready[0], says[1:] == ready[1:], edited == ready, ready[2], emptied, unclosed, no_request],
              [True, True, True, True, True, False, [True, True], True, True])

        # ── An HTML tile's size: set in the crop editor ──
        first = pg.locator('#tray > .tile >> nth=0')
        async def page_size():
            await open_editor(first)
            grip = await pg.locator('#crop-box [data-grip=e]').bounding_box(); photo = await pg.locator('#crop-image').bounding_box()
            await drag_by(grip['x'] + grip['width'] / 2, grip['y'] + grip['height'] / 2, -0.2 * photo['width'], 0)
            await type_in('#page-w', 800); await type_in('#page-h', 200); await press('Escape'); await pg.click('#copy-ai-prompt'); copied = await pg.evaluate("copied")
            await pg.click('#apply')
            return all(size in copied.splitlines()[0] for size in ('800', '200'))
        async def page_set(says):
            return [says, await first.evaluate("({ tile }) => [tile.page.width, tile.page.height, Math.round(tile.crop.w * 10) / 10]"), '"width": 800' in await layout()]
        await gesture('Size 800 × 200 in the crop editor: Copy AI prompt says so; Apply: the tile that shape, the crop (20% narrower) the whole page again, in the layout',
                      page_size, page_set, [True, [800, 200, 1], True], moves=False)

    async def sizes_checks():
        whole_crop = lambda n: tile(n).evaluate("({ tile }) => !isTrimmedNow(tile)")
        border_share = lambda: pg.evaluate("+((collage.firstChild.getBoundingClientRect().left - collage.getBoundingClientRect().left) / collage.offsetWidth).toFixed(3)")
        await begin([[2, 3], [5, 1], [6, 7, 8], [9, 10]], tray=[4], crops={7: {'x': 0, 'y': 0.3, 'w': 1, 'h': 0.4}})   # 7, square: a 2.5:1 strip
        # ── A single tile ──
        start = await layout(); said_why = []
        for tile_rows in ([[2]], [[2, 1]], [[1]]): await begin(tile_rows); said_why.append(await pg.is_visible('#single-tile'))
        check('a collage of one tile says why it’s so wide; not with two; again back to one', said_why, [True, False, True])
        await restore_to(start); await settle()

        # ── Border, corners and shadow ──
        await tile(1).click()
        await gesture('border 20 = 2% of the collage’s width; what’s selected stays so', lambda: pg.fill('#collage-border', '20'), lambda _: border_share(), 0.02, moves=False, selected=[1]); await press('Escape')
        corners = lambda: pg.evaluate("[...new Set([...collage.querySelectorAll('.tile')].map(tile => +(parseFloat(getComputedStyle(tile).borderTopLeftRadius) / collage.offsetWidth).toFixed(4)))]")
        await gesture('Corners 6.1: every collage tile’s corners 0.61% of the collage’s width', lambda: pg.fill('#corner-radius', '6.1'),
                      lambda _: awaited(corners(), pg.evaluate("JSON.parse(layout()).settings.cornerRadius")), [[0.0061], 0.0061], moves=False)
        await gesture('Shadow 4 of 10: 0.4 in the file, and its number', lambda: pg.fill('#shadow-strength', '400'),
                      lambda _: awaited(pg.evaluate("JSON.parse(layout()).settings.shadowStrength"), pg.text_content('#shadow-number')), [0.4, '4'], moves=False)

        # ── The collage's width, and the same layout at any window width ──
        proportions = lambda: pg.evaluate("(box => [+(parseFloat(getComputedStyle(collage).paddingTop) / box.width).toFixed(4), box.height / box.width])(collage.getBoundingClientRect())")
        at_first = await proportions(); widths = []
        beside_space = window_size['width'] - await pg.evaluate("$('collage-space').clientWidth")   # the window's width not in the space: the picker, main's padding, its scrollbar
        for space in (1050, 1600):   # within each part of the rule
            await pg.set_viewport_size({**window_size, 'width': beside_space + space}); await settle()
            widths.append(await pg.evaluate("[collage.offsetWidth, +(collage.getBoundingClientRect().width / $('collage-space').clientWidth).toFixed(3)]"))
        await pg.set_viewport_size({**window_size, 'width': 640}); await settle(); narrow = await proportions()
        await pg.set_viewport_size(window_size); await settle()
        check('collage width: 1000 px while the space is 1000–1111 px, then 90% of it; a narrow window: the same border share and proportions',
              [widths[0][0], widths[1][1], narrow[0] == at_first[0], abs(narrow[1] - at_first[1]) < 0.003], [1000, 0.9, True, True])

        # ── Row height: the row with 6 (the whole photo) and 7 (the strip) ──
        await tile(7).scroll_into_view_if_needed()
        i = next(i for i, row in enumerate(await rows()) if 7 in row)
        sizes = lambda: pg.evaluate(f"""i => Object.fromEntries({ROWS}[i].map(({{ id }}) => {{
            const {{ tile }} = elements.get(id), box = elements.get(id).getBoundingClientRect(); return [({NUMBER})(tile), {{ w: box.width, h: box.height, shownCrop: shownCropNow(tile) }}] }}))""", i)
        start, next_row = await sizes(), (await rows())[i + 1]
        async def row_taller():
            x, y = await row_edge(i); await pg.mouse.move(x, y); await pg.mouse.down(); await pg.mouse.move(x, y + 80, steps=5)
            labels = await size_labels()
            await pg.mouse.up(); return labels
        async def taller_row(labels):
            taller = await sizes(); await tile(7).hover()
            return [sorted(labels), await size_labels() == {'./photo 7.jpg': labels['./photo 7.jpg']},
                    [round(taller[k]['h'] - start[k]['h']) for k in start], all(abs(taller[k]['w'] - start[k]['w']) < 1 for k in start),
                    await whole_crop(6), await whole_crop(7)]
        await gesture('the edge under a row, dragged down: every tile 80 px taller, same widths; while it’s dragged, every tile in the row and the next gives its size '
                      '(only those); after, only the one under the pointer, the same size; both trimmed', row_taller, taller_row,
                      [sorted(f'./photo {k}.jpg' for k in [*start, *next_row]), True, [80] * len(start), True, False, False], moves=False)
        taller = await sizes(); strip, taller_strip, whole = start['7']['shownCrop'], taller['7']['shownCrop'], taller['6']['shownCrop']
        async def shorter_row(_):
            shorter = (await sizes())['6']['shownCrop']
            return [round(taller_strip['h'], 4) == round(strip['h'], 4), round(taller_strip['y'], 4) == round(strip['y'], 4), taller_strip['w'] < strip['w'],
                    round(whole['h'], 4), whole['w'] < 1, shorter['h'] < 1, round(shorter['y'], 4), round(shorter['w'], 4) == round(whole['w'], 4)]
        await gesture('…taller, both are trimmed at the sides, the strip showing nothing outside its crop; dragged up: shorter, 6 showing as much of its width, its image the same size, trimmed at the bottom, its top kept',
                      lambda: resize_row(i, -80 - start['7']['h'] / 2), shorter_row, [True, True, True, 1, True, True, 0, True], moves=False)
        await resize_row(i, 40 + start['7']['h'] / 2); await pan(6, 0, -30)
        await pg.evaluate("setSelection(spotsNow().map(({ id }) => id)); draw()"); await gesture('⤢ on 7, all selected: the tiles’ whole crops again (6 too, panned)', lambda: press_restore(7),
                      lambda _: awaited(whole_crop(7), shape_7(None), whole_crop(6)), [True, 2.5, True], moves=False)
        is_off = lambda: pg.is_disabled('#restore-images'); restored = [await layout(), await is_off()]
        await press('ControlOrMeta+z'); was_off = await is_off(); await pg.evaluate("setSelection([spotsNow()[0].id]); draw()")
        await gesture('Collage ▸ Restore images: the same, whatever’s selected; the item off, until a tile is trimmed', lambda: collage_menu('restore-images'),
                      lambda _: awaited(layout(), is_off()), restored, moves=False)
        check('…it was on before that', [restored[1], was_off], [True, False])
        # ── Zoom and pan: what's shown of the crop, never the crop ──
        async def zoom_and_pan():
            before = await layout(); shown = lambda: tile(6).evaluate("({ tile }) => JSON.stringify(rounded(shownCropNow(tile)))"); crop = lambda: tile(6).evaluate("({ tile }) => JSON.stringify(tile.crop)")
            async def zoom(by): await tile(6).hover(); await pg.keyboard.down('Space'); await pg.mouse.wheel(0, by); await pg.keyboard.up('Space'); await settle()
            await pg.evaluate("setViewZoom(1)"); was_crop = await crop(); await resize_row(i, 120); trimmed = await layout(); await zoom(300); seen = [await layout() == trimmed]   # out: all that fits shows already
            was = await shown(); await pan(6, -30, 0); panned = await shown(); await zoom(-200); zoomed = await shown(); seen += [was != panned, panned != zoomed, await crop() == was_crop]
            await tile(6).evaluate("({ tile }) => { for (const d of [.05, -.05]) moveEdge(lineAt(tile.id, 'bottom'), d) }"); seen.append(await shown() == zoomed)
            await restore_to(await layout()); seen.append(await shown() == zoomed); await pg.evaluate("$('shuffle').click()"); await settle(); seen.append(await tile(6).evaluate("({ tile }) => tile.zoom > 1 && !isTrimmedNow(tile)"))
            await press_restore(6); seen.append(await tile(6).evaluate("({ tile }) => !showsPartNow(tile)")); await zoom(-200); await to_tray(tile(6)); await settle(); in_tray_6 = pg.locator('#tray .tile[data-name="./photo 6.jpg"]')
            await in_tray_6.hover(); seen.append(await in_tray_6.evaluate("({ tile }) => showsPartNow(tile)"))
            await in_tray_6.locator('.restore-btn').click(); await settle(); seen.append(await in_tray_6.evaluate("({ tile }) => !showsPartNow(tile)"))
            await restore_to(before); await tile(6).evaluate("({ tile }) => setTile(tile, { ...showingAll({ x: .2, y: .2, w: .5, h: .5 }), zoom: 2 })")   # cropped, and zoomed in
            await tile(6).scroll_into_view_if_needed(); await pan(6, 200, 200); seen.append(json.loads(await shown())['x'] == .2); await pan(6, 20, 0); stamped = await tile(6).evaluate("({ tile }) => [JSON.stringify(shownCropNow(tile), (_, n) => n.toFixed ? +n.toFixed(4) : n), JSON.stringify(tile.sides)]")
            await open_editor(tile(6))
            await pg.click('#adopt-tile-view'); await pg.click('#apply'); await settle(); seen.append(await tile(6).evaluate("({ tile }) => [JSON.stringify(tile.crop, (_, n) => n.toFixed ? +n.toFixed(4) : n), JSON.stringify(tile.sides)]") == stamped); seen.append(await tile(6).evaluate("({ tile }) => tile.zoom"))
            await restore_to(before); await tile(7).scroll_into_view_if_needed(); return seen
        check('zooming out on a trimmed tile with no more to show: no change; panned and zoomed: the crop is as it was; an edge moved and back, or saved and opened: the same view; Shuffle keeps the zoom; ⤢ shows the whole crop, in the tray too; '
              'panned no further than the crop; the crop icon in the crop editor makes what shows the crop, and nothing moves', await zoom_and_pan(), [True] * 12 + [1])
        # An edge leaves the image the size it is (larger only to fill the tile), whatever the tile's shape, zoomed in or not. (A corner, that scales it: see 'a tile’s corner')
        kept = await pg.evaluate("""() => {
          const start = layout(), seen = [], now = id => oneWith(allTiles(collageNow()), id);
          const drawn = tile => tileBox(tile, collageNow().settings).w / shownCropNow(tile).w, same = (a, b) => Math.abs(a / b - 1) < 3e-3, view = id => JSON.stringify(Object.values(shownCropNow(now(id))).map(n => +n.toFixed(4)));
          for (const zoom of [1, 1.4]) {
            restore(JSON.parse(start)); restoreImages(collageNow().tiles);
            const { id } = tileCalled('./photo 6.jpg'), line = side => lineAt(id, side), side = allSides.find(side => isWide(side) && !isOuterEdge(spotsNow(), line(side)));
            setTile(now(id), { zoom }); const whole = view(id);
            moveEdge(line(side), -.05); const narrow = drawn(now(id)), narrowView = view(id);
            moveEdge(line('bottom'), -.03); seen.push(same(drawn(now(id)), narrow), canRestoreNow(now(id)));
            const pulledIn = layout(); restore(JSON.parse(pulledIn)); seen.push(layout() === pulledIn);
            const again = tileCalled('./photo 6.jpg').id, lineAgain = side => ({ ...line(side), at: again });
            moveEdge(lineAgain('bottom'), .03); seen.push(view(again) === narrowView); moveEdge(lineAgain(side), .05); seen.push(view(again) === whole);
            moveEdge(lineAgain('bottom'), .1); const filled = drawn(now(again)); moveEdge(lineAgain('bottom'), -.1); seen.push(same(drawn(now(again)), filled));
            moveEdge(lineAgain(side), -.05); moveEdge(lineAgain('bottom'), -.03); change(sentToTray(collageNow(), [again])); seen.push(zoomShown(now(again)) === zoom);
          }
          restore(JSON.parse(start)); return seen }""")
        check('an edge dragged leaves the image the size it is, on a narrow tile too, zoomed in or not; saved and opened as it was; dragged in and back, the same view; made larger to fill the tile, it stays so as the tile’s made smaller again; in the tray, only its own zoom', kept, [True] * 14)
        inside = await pg.evaluate("""() => {   // every edge between tiles dragged each way, and back: what shows is never outside the crop, nor squashed; then the whole crop again
            const start = layout(), seen = [];
            for (const at of collageNow().tiles) for (const side of allSides) for (const d of [-.08, .08]) {
              restore(JSON.parse(start)); restoreImages(collageNow().tiles);
              const edge = lineAt(tileCalled(tileName(at)).id, side), spots = spotsNow();
              if (!canResize(spots, edge) || side !== 'bottom' && isOuterEdge(spots, edge)) continue;
              moveEdge(edge, d);
              const trimmed = collageNow().tiles.some(isTrimmedNow), fits = collageNow().tiles.every(tile => { const { x, y, w, h } = tile.crop, shown = shownCropNow(tile), least = -1e-9;
                return shown.x - x > least && shown.y - y > least && x + w - shown.x - shown.w > least && y + h - shown.y - shown.h > least && Math.abs(cropShape(tile, shown) / spotShape(tile.sides) - 1) < 1e-9 });
              moveEdge(edge, -d);
              seen.push([trimmed, fits, !collageNow().tiles.some(isTrimmedNow)]); }
            restore(JSON.parse(start)); return [seen.length > 0, ...[0, 1, 2].map(i => seen.every(each => each[i]))] }""")
        check('an edge between tiles dragged, whichever it is: tiles are trimmed, never showing what’s outside their crops, nor squashed; dragged back: their whole crops again', inside, [True] * 4)
        before = await layout()
        main_box = await pg.locator('main').bounding_box(); low = main_box['y'] + main_box['height'] - scroll_band / 2
        view = await pg.evaluate("main.scrollTop"); await pg.evaluate("main.scrollTo(0, 0)"); x, y = await row_edge(0)
        async def edge_to_bottom():
            await pg.mouse.move(x, y); await pg.mouse.down(); await pg.mouse.move(x, low, steps=10)
            off = await pg.wait_for_function("""low => main.scrollTop > 0   // as soon as it has scrolled (held on, it goes over the next row), and how far the edge pressed is from the pointer then
              && [Math.abs(screenBox(spotsNow()[0]).y + screenBox(spotsNow()[0]).h + boxOf(collage).w * collageNow().settings.collageBorder / 2 - low)]""", arg=low, timeout=5000)
            await pg.mouse.up(); return (await off.json_value())[0] <= 3
        await gesture('an edge dragged to the bottom of the collage and held still there scrolls it, the edge staying under the pointer', edge_to_bottom, lambda seen: seen, True, moves=False)
        await press('ControlOrMeta+z')
        await pg.evaluate("main.scrollTo(0, main.scrollHeight)"); await settle()   # the last row's bottom edge, with the page scrolled to its end, dragged up by a third of the last tile, a little at a time
        last_edge = "(() => { const r = boxOf(collage.lastChild); return [r.x + r.w / 2, r.y + r.h, r.h / 3] })()"; x, y, third = await pg.evaluate(last_edge); at_end = await pg.evaluate("main.scrollTop > 0 && main.scrollTop + main.clientHeight >= main.scrollHeight - 1")
        await pg.mouse.move(x, y + 1); await pg.mouse.down(); await pg.mouse.move(x, y + 1 - third, steps=20); off = (await pg.evaluate(last_edge))[1] - (y - third); await pg.mouse.up(); await settle()
        check('scrolled to the end, the last row made lower: the edge stays under the pointer', [at_end, abs(off) <= 3], [True, True])
        await press('ControlOrMeta+z'); await pg.evaluate("v => main.scrollTo(0, v)", view); await settle()   # (a hover straight after a scroll can miss the edge)

        # ── The edge between the first two in that row: dragged right, the first wider, the second narrower ──
        a, b = (await rows())[i][:2]
        box = await tile(a).bounding_box(); x, y = box['x'] + box['width'] + await border_middle(), box['y'] + box['height'] / 2
        await pg.mouse.move(x, y); lit = [await marker(), await pg.evaluate(CURSOR + " === 'ew-resize'")]
        start, tall = await sizes(), await pg.evaluate("collage.offsetHeight")
        left, right = lambda c: round(c['x'], 4), lambda c: round(c['x'] + c['w'], 4)
        middle = lambda c: round(c['x'] + c['w'] / 2, 4)
        after = {}
        async def wider(_):
            after.update(await sizes())
            return [lit[0].startswith('down'), lit[1], round(after[str(a)]['w'] - start[str(a)]['w']), round(after[str(b)]['w'] - start[str(b)]['w']),
                    all(abs(after[k]['h'] - start[k]['h']) < 0.5 for k in start), await pg.evaluate("collage.offsetHeight") == tall,
                    left(after[str(a)]['shownCrop']) == left(start[str(a)]['shownCrop']), right(after[str(b)]['shownCrop']) == right(start[str(b)]['shownCrop'])]
        await gesture('the edge between two side by side: lit, ↔; dragged 40 px: one 40 wider, the other 40 narrower; heights and the collage’s kept; '
                      'it slides over them: the first’s left side kept, the second’s right side', lambda: drag_by(x, y, 40, 0), wider,
                      [True, True, 40, -40, True, True, True, True], moves=False)
        crops = [after[str(n)]['shownCrop'] for n in (a, b)]
        async def centered_drag(): await with_alt(drag_by(x + 40, y, -20, 0))
        async def centered(_):
            now = await sizes(); grew = now[str(b)]['shownCrop']
            return [middle(now[str(a)]['shownCrop']) == middle(crops[0]), middle(grew) == middle(crops[1]) or left(grew) == 0 or right(grew) == 1]
        await gesture('…with Option held: both keep their centers (unless the image has no more on one side)', centered_drag, centered, [True, True], moves=False)

        # ── An edge dragged with tiles selected to share it, or a key held: which tiles change, and the collage's height. 1, 5 over 6 is a stack, beside 3 ──
        before_keys = await layout(); photo = lambda n: {'type': 'photo', 'photo': {'key': f'./photo {n}.jpg'}}
        cropped_2 = {**photo(2), 'crop': {'x': 0.2, 'y': 0, 'w': 0.6, 'h': 1}}   # more of it to show on both sides
        with_stack = await pg.evaluate("plan => JSON.stringify(inPlaces(plan))", {'rows': [[cropped_2, photo(3), {'stack': [[photo(1), photo(5)], [photo(6)]]}], [photo(7), photo(8)], [photo(9), photo(10)]]})
        async def measured():   # each tile's width and height, in px, its crop's middle, and the collage's height
            return await pg.evaluate(f"""() => ({{ height: collage.getBoundingClientRect().height, tiles: Object.fromEntries(tileElements().map(el => {{
                const r = el.getBoundingClientRect(), {{ x, y, w, h }} = shownCropNow(el.tile); return [({NUMBER})(el.tile), {{ w: r.width, h: r.height, middle: [x + w / 2, y + h / 2] }}] }})) }})""")
        async def edge_between(a, b=None):   # a point on the edge after tile a in its row, or with no b under the first row
            box = await tile(a).bounding_box()
            return (box['x'] + box['width'] + await border_middle(), box['y'] + box['height'] / 2) if b else await row_edge(0)
        select = lambda *numbers: pg.evaluate(f"numbers => {{ setSelection(tileElements().filter(({{ tile }}) => numbers.includes(({NUMBER})(tile))).map(({{ key }}) => key)); draw() }}", list(numbers))
        async def edge_gesture(name, held, edge, dx, dy, result, want, sharing=()):   # what `result` says of the px each tile grew (those that did), the collage too, and the tiles then
            await restore_to(with_stack); await settle(); await pg.evaluate("main.scrollTo(0, 0)"); was = await measured(); x, y = await edge_between(*edge); way = 'w' if dx else 'h'; await select(*sharing)
            async def held_drag():
                for key in held: await pg.keyboard.down(key)
                await drag_by(x, y, dx, dy)
                for key in held: await pg.keyboard.up(key)
            async def changed(_):
                now = await measured(); other = 'h' if dx else 'w'
                grew = {int(n): now['tiles'][n][way] - size[way] for n, size in was['tiles'].items() if abs(now['tiles'][n][way] - size[way]) > 0.5}
                kept = all(abs(now['tiles'][n][other] - size[other]) < 0.5 for n, size in was['tiles'].items())
                kept_center = {int(n) for n, size in was['tiles'].items() if int(n) in grew and all(abs(a - b) < 0.001 for a, b in zip(size['middle'], now['tiles'][n]['middle']))}
                return [kept, round(now['height'] - was['height']), *result(grew, was['tiles'], kept_center)]
            await gesture(name, held_drag, changed, want, moves=False, selected=sharing)
        rounded = lambda grew, *_: [{n: round(px) for n, px in grew.items()}]
        in_proportion = lambda grew, was, way, *numbers: max(grew[n] / was[str(n)][way] for n in numbers) - min(grew[n] / was[str(n)][way] for n in numbers) < 0.01   # (but for the borders)
        await edge_gesture('the edge under a row, dragged down 20 px: only the tiles touching it change (6 in the stack, not 1 and 5), those of the next row shorter; the collage’s height kept',
                           [], [2], 0, 20, rounded, [True, 0, {2: 20, 3: 20, 6: 20, 7: -20, 8: -20}])
        await edge_gesture('the edge between a tile and a stack, dragged right 20 px: only the tiles touching it change',
                           [], [3, 6], 20, 0, rounded, [True, 0, {3: 20, 1: -20, 6: -20}])
        await edge_gesture('…with 3 and one of the stack after it selected, and Option, the edge between 2 and 3: 2 gets it all; 3 and all the stack give way in proportion; all centered; they stay selected',
                           ['Alt'], [2, 3], 20, 0, lambda grew, was, kept_center: [set(grew), round(grew[2]), round(grew[3] + grew[6]), in_proportion(grew, was, 'w', 3, 1, 5, 6), kept_center == set(grew)],
                           [True, 0, {2, 3, 1, 5, 6}, 20, -20, True, True], sharing=[3, 5])
        await edge_gesture('…dragged left: 2 gives way, and they share what it gives',
                           [], [2, 3], -20, 0, lambda grew, was, kept_center: [round(grew[2]), round(grew[3] + grew[6]), in_proportion(grew, was, 'w', 3, 1, 5, 6)], [True, 0, -20, 20, True], sharing=[3, 5])
        await edge_gesture('…with some selected on both sides, the edge between 3 and the stack: all those on both share it',
                           [], [3, 6], 20, 0, lambda grew, was, kept_center: [round(grew[2] + grew[3]), in_proportion(grew, was, 'w', 2, 3), round(grew[6]), in_proportion(grew, was, 'w', 1, 5, 6)],
                           [True, 0, 20, True, -20, True], sharing=[2, 3, 5])
        await edge_gesture('…with one of each row below selected, the edge under a row: all those rows give way in proportion; the collage’s height kept',
                           [], [2], 0, 20, lambda grew, was, kept_center: [round(grew[2]), round(grew[7] + grew[9]), in_proportion(grew, was, 'h', 7, 8, 9, 10)], [True, 0, 20, -20, True], sharing=[7, 9])
        await edge_gesture('…with only one of the stack selected, not 3 before it: the stack gives way, and 3 slides over as it is',
                           [], [2, 3], 20, 0, lambda grew, was, kept_center: [set(grew), round(grew[2]), round(grew[6]), in_proportion(grew, was, 'w', 1, 5, 6)], [True, 0, {2, 1, 5, 6}, 20, -20, True], sharing=[5])
        await edge_gesture('…with only the neighbor selected: as with none', [], [2, 3], 20, 0, rounded, [True, 0, {2: 20, 3: -20}], sharing=[3])
        await edge_gesture('…with ⌘, the edge under a row: only that row is taller, its stack’s tiles sharing it; the rest pushed down, the collage that much taller',
                           ['ControlOrMeta'], [2], 0, 20, lambda grew, was, kept_center: [set(grew), round(grew[2]), round(grew[1] + grew[6])], [True, 20, {2, 3, 1, 5, 6}, 20, 20])
        await restore_to(with_stack); await settle(); await pg.evaluate("main.scrollTo(0, 0)"); x, y = await edge_between(2)
        async def keys_tried():   # the layout and the label with each held in turn, then with none again: just pointed at, then pressed and held still, then dragged
            async def each_key():
                seen = []
                for held in ([], ['Alt'], ['ControlOrMeta'], ['ControlOrMeta', 'Alt'], []):
                    for key in held: await pg.keyboard.down(key)
                    await pg.evaluate("new Promise(requestAnimationFrame)")   # (just pointed at, a key is seen in the next frame)
                    seen.append([await layout(), await pointer_label()])
                    for key in held: await pg.keyboard.up(key)
                return seen
            await pg.mouse.move(x, y); pointed = await each_key(); await pg.evaluate("new Promise(requestAnimationFrame)"); await pg.mouse.down(); still = await each_key()
            await pg.mouse.move(x, y - 20, steps=3); dragged = await each_key(); await pg.mouse.up(); return pointed, still, dragged
        def labels_and_layouts(seen):   # pointed at or held still, the same labels, and nothing changed yet
            pointed, still, dragged = seen; labels = [label for _, label in dragged]
            return [len(set(labels)), '' in labels, [label for _, label in still] == labels, pointed == still, len({text for text, _ in still}), len({text for text, _ in dragged}), dragged[-1] == dragged[0]]
        await gesture('an edge pointed at, or pressed and held still: a label; keys pressed and let go: each its own label, and once it’s dragged its own change; with none again, just as before they were pressed',
                      keys_tried, labels_and_layouts, [4, False, True, True, 1, 4, True], moves=False)
        # The hints in the toolbar: on an edge, as the label says with each key held; on tiles, G only if they can be grouped. Not covered: their
        # wording, the look, and Windows' key names
        await restore_to(with_stack); await settle(); await pg.evaluate("main.scrollTo(0, 0)")
        hints = lambda: pg.evaluate("Object.fromEntries([...document.querySelectorAll('#hints span')].map(({ firstChild, lastChild }) => [firstChild.textContent, lastChild.textContent.trim()]))")
        async def hints_and_labels(at):   # those for the keys, and the label with each key held that isn't the plain one's or an earlier key's
            await pg.mouse.move(5, 5); await pg.mouse.move(*at); listed = await hints(); plain = await pointer_label(); labels = {}
            for name, held in zip(await pg.evaluate("edgeKeys.map(([name]) => name)"), (['Alt'], ['Shift'], ['ControlOrMeta'])):
                for key in held: await pg.keyboard.down(key)
                await pg.evaluate("new Promise(requestAnimationFrame)"); label = await pointer_label()
                for key in held: await pg.keyboard.up(key)
                if label not in ('', plain, *labels.values()): labels[name] = label   # (none: ⌘ on a tile's own edge copies the tile)
            return [{name: says for name, says in listed.items() if name in labels or len(name) < 3} == {name: label.replace(f'{plain}, ', '') for name, label in labels.items()}, len(labels)]
        edges = [await edge_between(3, 6), await edge_between(2), await on_own_edge(2, 'right'), await edge_between(7, 8)]; await select_for_edges(2)
        check('the hints on a divider, a line under a row, a tile’s own edge and a divider with only two tiles in line: each key that changes something, as the label says with it held, and no others', [await hints_and_labels(at) for at in edges], [[True, 1], [True, 2], [True, 1], [True, 1]])
        async def dragged_with(*keys):   # the divider between 7 and 8: the layout then
            for key in keys: await pg.keyboard.down(key)
            await drag_by(*await edge_between(7, 8), 20, 0)
            for key in keys: await pg.keyboard.up(key)
            then = await layout(); await press('ControlOrMeta+z'); return then
        plain = await dragged_with(); centered = await dragged_with('Alt'); check('…as there, ⌘ and Shift change nothing, nor what Option does', [centered != plain, await dragged_with('ControlOrMeta') == plain, await dragged_with('Shift') == plain, await dragged_with('ControlOrMeta', 'Shift', 'Alt') == centered], [True] * 4)
        async def says_span(n, side): await select_for_edges(n); await pg.mouse.move(5, 5); await pg.mouse.move(*await on_own_edge(n, side)); return 'Push out' in await hints()
        check('the hints on a tile’s own edge: it can span only beside a longer tile', [await says_span(6, 'left'), await says_span(2, 'right'), await says_span(2, 'left')], [True, False, False])
        async def has_g(*numbers):
            await press('Escape')
            for i, n in enumerate(numbers): await tile(n).click(modifiers=['ControlOrMeta'] if i else [])
            await pg.evaluate("new Promise(requestAnimationFrame)"); return 'G' in await hints()   # (looked at again in the next frame)
        check('the hints on tiles selected: G only if they can be a group', [await has_g(2), await has_g(2, 3), await has_g(2, 8)], [False, True, False]); await press('Escape')
        await restore_to(with_stack); await settle(); await pg.evaluate("main.scrollTo(0, 0)"); at_start = await layout(); x, y = await edge_between(2); past_7 = (await tile(7).bounding_box())['height']; await pg.mouse.move(x, y); plain_label = await pointer_label()
        async def let_go_of_command():   # with ⌘, then ⌘ let go: only 7 and 8 shorter, the others as they were, and the label for that
            await pg.mouse.move(x, y); await pg.keyboard.down('ControlOrMeta'); await pg.mouse.down(); await pg.mouse.move(x, y + past_7 * .3, steps=10)
            pushed = [await layout(), await pointer_label()]; await pg.keyboard.up('ControlOrMeta'); let_go = [await layout(), await pointer_label()]
            await pg.mouse.up(); shortened = await pg.evaluate(f"text => {{ const was = JSON.parse(text).tiles; return collageNow().tiles.filter((tile, i) => placeOf(tile.sides).h < was[i].place.h).map({NUMBER}) }}", at_start)
            return [pushed[0] != at_start, let_go[0] != pushed[0], let_go[1] == plain_label, shortened]
        await gesture('an edge dragged with ⌘, then ⌘ let go: only the next row gives way, and the label says so', let_go_of_command, lambda seen: seen, [True, True, True, [7, 8]], moves=False)
        async def in_one_move(at, dx, dy): await pg.mouse.move(*at); await pg.mouse.down(); await pg.mouse.move(at[0] + dx, at[1] + dy); await pg.mouse.up(); await settle()
        past_3 = (await tile(3).bounding_box())['width']
        for name, dx, dy, gone in [('between two tiles', past_3 * 2, 0, [3]), ('under a row', 0, -800, [6])]:   # (6: the first it comes to, in the stack)
            await restore_to(with_stack); await settle(); await pg.evaluate("main.scrollTo(0, 0)"); at = await edge_between(2, 3 if dx else None); tray_was = await pg.evaluate("tray.children.length")
            went = lambda _: pg.evaluate(f"was => [[...tray.children].slice(0, tray.children.length - was).map(({{ tile }}) => ({NUMBER})(tile)), Math.min(...spotsNow().map(spot => smallerSide(spot, gapNow()))) >= minExtent - 1e-4, fills(spotsNow())]", tray_was)
            await gesture(f'an edge {name} dragged far past its limit in one move: what gave way goes to the tray', lambda: in_one_move(at, dx, dy), went, [gone, True, True], moves=True, selected=gone)
        await restore_to(before_keys); await settle()

        # ── Size ── typed, then a shortcut straight from the box: ⌘Z undoes what's typed, ⌘S (its dialog closed again) sets it first
        width_was = await pg.input_value('#collage-size-w'); steps = await pg.evaluate("undoSteps()")
        await type_in('#collage-size-w', 5000); await press('ControlOrMeta+z'); undone = [await pg.input_value('#collage-size-w'), await pg.evaluate("undoSteps()") - steps]
        await type_in('#collage-size-w', 5000); await press('ControlOrMeta+s'); await pg.wait_for_selector('#collage-dialog[open]'); await press('Escape')
        check('a width typed, then ⌘Z in the box: it’s undone; then ⌘S: it’s set before it’s saved', [undone, await pg.evaluate("collageNow().settings.size.width")], [[width_was, 0], 5000])
        await press('ControlOrMeta+z')

        async def typed_then_esc(button, box, setting):   # whether a number typed in a menu's box, then Esc, is set (its button clicked: Esc gives it the focus back)
            here = await layout(); await pg.evaluate("setSettings({ tileShape: { width: 1, height: 1 } })"); await pg.click(button); await pg.fill(box, '777'); await pg.keyboard.press('Escape'); seen = await pg.evaluate(setting) == 777
            await shut_menus(); await restore_to(here); return seen
        check('a number typed in a size list, then Esc: it’s set, as on leaving its box any other way', [await typed_then_esc('#collage-size-btn', '#collage-size-w', 'collageNow().settings.size.width'), await typed_then_esc('#tile-shape-btn', '#tile-shape-w', 'collageNow().settings.tileShape.width')], [True, True])

        menus_now = lambda: pg.evaluate("[[...document.querySelectorAll('.menu:popover-open')].map(menu => menu.id), document.activeElement.id]")   # and what has the focus
        await pg.click('#collage-size-btn'); await pg.click('#tile-shape-btn'); other = (await menus_now())[0]; await pg.keyboard.press('Escape'); shut = await menus_now()
        await pg.click('#tile-shape-btn'); await pg.click('#photo-own'); chosen = (await menus_now())[0]
        await pg.click('#tile-shape-btn'); await pg.click('#view-zoom'); elsewhere = await menus_now()
        check('Collage size and Tile shape: one open at a time; Esc closes it, the focus back on its button; a choice closes it, and so does a click elsewhere, which keeps the focus',
              [other, shut, chosen, elsewhere], [['tile-shape-menu'], [[], 'tile-shape-btn'], [], [[], 'view-zoom']])

        async def esc_twice(menu):   # with a photo selected: what's left open, and selected, after Esc, then again
            await pg.evaluate("setSelection([collageNow().tiles[0].id]); draw()"); await pg.click(f'[popovertarget={menu}]'); seen = [await pg.is_visible(f'#{menu}')]
            for _ in range(2): await pg.keyboard.press('Escape'); seen.append([await pg.evaluate("isMenuOpen()"), await pg.evaluate("selection.length")])
            return seen
        menus = await pg.evaluate("[...document.querySelectorAll('header [popovertarget]')].map(button => button.getAttribute('popovertarget'))")
        check('Esc with a menu or the help open only closes it; again, it clears the selection', [len(menus) > 1, *[await esc_twice(menu) for menu in menus]], [True, *[[True, [False, 1], [False, 0]]] * len(menus)])
        await open_editor(tile(1)); await pg.mouse.click(*await pg.evaluate("(({ x, y, width, height }) => [x + width / 2, y + height / 2])($('stage').getBoundingClientRect())")); seen = []
        await pg.keyboard.type('Hello'); await pg.click('#draft-shape-btn')
        for _ in range(3): seen.append(await pg.evaluate("[isMenuOpen(), !!textWritten(), $('crop-editor').open]")); await pg.keyboard.press('Escape')
        check('…in the crop editor too: the menu, then the text being written, then the editor', [*seen, await pg.evaluate("$('crop-editor').open")], [[True, True, True], [False, True, True], [False, False, True], False])

        await set_height(await pg.get_attribute('#collage-size-h', 'min')); way_off = await layout(); await pg.click('#fit-height')
        check('Fit with the height too far off: nothing changed, and it says so', [await layout() == way_off, 'Too far' in await said()], [True, True])
        await press('ControlOrMeta+z')

        # 2560 × 1440, then Fit
        await type_in('#collage-size-w', 2560); await set_height(1440)
        off = await readout(); n = await pg.locator('#collage .tile').count(); border = int(2560 * int(await pg.input_value('#collage-border')) / 1000 + 0.5)
        to_fit = lambda: pg.evaluate("$('fit-height').matches('.to-fit')"); lit = await to_fit()   # Fit blue
        target_line = lambda: pg.evaluate("""(() => { const line = getComputedStyle($('collage-space'), '::before');   // shown, and at the target height
            return line.content !== 'none' && Math.abs(parseFloat(line.top) / collage.offsetWidth - collageNow().settings.size.height / collageNow().settings.size.width) < 0.002 })()""")
        line = await target_line()
        async def fit(): await pg.click('#fit-height'); await settle()
        async def fitted(_): return [[lit, await to_fit()], off[:2], await pg.text_content('#border-px') == str(border), off[2].startswith('2560 × ') and ' too ' in off[2], await readout(), json.loads(await layout())['settings']['size']]
        await gesture('a size of 2560 × 1440: the readout says how many photos, the collage’s name and how far off, the border its width beside its slider, and Fit is blue; Fit makes it exact',
                      fit, fitted,
                      [[True, False], [f'{n} photos', 'Untitled'], True, True, [f'{n} photos', 'Untitled', '2560 × 1440 px ✓'], {'width': 2560, 'height': 1440}], moves=False)
        check('…and a dashed line at the target height, gone once Fit makes it', [line, await target_line()], [True, False])
        await press('ControlOrMeta+z')

        # ── Tile shape ── on photos of several shapes, an HTML tile and one in the tray
        async def tile_shapes():
            was = await layout(); own = {'width': 600, 'height': 100, 'color': '#eeeeee'}; got = {}
            await pg.evaluate("""page => restore({ ...inPlaces({ rows: [[{ type: 'html', name: 'Title', page }], ...[[1, 2, 3], [4, 5]].map(row => row.map(n => photoEntry(`./photo ${n}.jpg`, { crop: { x: .1, y: 0, w: .9, h: 1 } })))] }), tray: [photoEntry('./photo 6.jpg')] })""", own); await settle()
            await pg.evaluate("""() => { window.near = (a, b) => Math.abs(a / b - 1) < .01; window.photos = () => allTiles(collageNow()).filter(isPhoto);
              window.isOf = (tile, shape) => near(tile.sides ? spotShape(tile.sides) : +elements.get(tile.id).style.getPropertyValue('--shape'), shape);
              window.allIn = shapeOf => photos().every(tile => isOf(tile, shapeOf(tile))); window.others = () => JSON.stringify([photos().map(tile => tile.crop), tileCalled('Title').page]);
              window.photosIn = shape => photos().filter(tile => isOf(tile, shape) && !isOf(tile, cropShape(tile))).map(tile => parseInt(tileName(tile).slice(8)));
              window.selectOnly = (...names) => { setSelection(names.map(name => tileCalled(name).id)); draw() }; window.photoCalled = n => tileCalled(`./photo ${n}.jpg`) }""")
            start, others = await layout(), await pg.evaluate("others()")
            async def pick(choice): await open_menu('tile-shape-menu'); await pg.locator(f'#tile-shape-menu {choice}').click(); await settle()
            steps = lambda: pg.evaluate("undoSteps()")
            shown = lambda: pg.evaluate("[...document.querySelectorAll('#tile-shape-menu .current')].map(choice => choice.textContent)")
            photos_in = lambda shape: pg.evaluate(f"photosIn({shape})")
            upright, square = '[data-width="4"][data-height="5"]', '[data-width="1"][data-height="1"]'
            # Two photos, one in the tray, and the title selected
            await pg.evaluate("selectOnly('Title', './photo 1.jpg', './photo 2.jpg', './photo 6.jpg')"); before = await steps(); await pick(upright)
            got['only the photos selected take it, in the tray too, in one step, and stay selected'] = ([await photos_in('4 / 5'), await pg.evaluate("isOf(tileCalled('Title'), 6)"), await pg.evaluate("others()") == others, await shown(), await steps() - before, await pg.evaluate("selection.length")], [[1, 2, 6], True, True, ['4:5'], 1, 4])
            text = await layout(); await pg.evaluate("restore(JSON.parse(layout()))"); got['saved and opened again'] = ([await layout() == text, await photos_in('4 / 5'), await pg.evaluate("allTiles(collageNow()).some(canRestoreNow)")], [True, [1, 2, 6], False])
            await pg.evaluate("selectOnly('./photo 3.jpg')"); await pick(upright); got['the one set already, for a photo selected since'] = (await photos_in('4 / 5'), [1, 2, 3, 6])
            await press('Escape'); places = await pg.evaluate("collageNow().tiles.map(tile => tile.sides)"); await pick(square)
            got['none selected: no tile changes'] = ([await shown(), await pg.evaluate("collageNow().tiles.map(tile => tile.sides)") == places], [['1:1'], True])
            await pg.evaluate("selectOnly('./photo 4.jpg')"); got['the menu shows what was set last, not the selected photo’s'] = (await shown(), ['1:1'])
            box = await tile(5).bounding_box(); ghost = await drag(thumbnail(8), box['x'] + at_line, box['y'] + box['height'] / 2, during=lambda: pg.evaluate("(({ w, h }) => near(w, h))(boxOf($('ghost')))")); got['a new photo is dragged and lands in the last one set'] = ([ghost, await photos_in('1')], [True, [8]])
            await press('ControlOrMeta+z'); await pg.evaluate("setShape({ width: 4, height: 5 })"); await settle(); all_upright = await pg.evaluate("allIn(() => 4 / 5)")
            labels = lambda: pg.evaluate("[1, 2, 'Title'].map(name => elements.get((name > 0 ? photoCalled(name) : tileCalled(name)).id).dataset.shape)")
            async def drag_edge(): await pg.evaluate("moveEdge(lineAt(photoCalled(1).id, 'right'), .04)")
            said_was = await labels(); await drag_edge(); reshaped = [await pg.evaluate("allIn(() => 4 / 5)"), await labels()]; await press_restore(1); await press_restore(2)
            got['an edge dragged, then ⤢ on the two beside it; and what their readouts say'] = ([all_upright, said_was, *reshaped, await pg.evaluate("allIn(() => 4 / 5)"), await labels()], [True, ['4:5', '4:5', ''], False, ['Reshaped', 'Reshaped', ''], True, said_was])
            await drag_edge(); await pg.evaluate("selectOnly('./photo 1.jpg', './photo 2.jpg')"); await pick(upright); got['the one set already, for those reshaped by hand'] = (await pg.evaluate("allIn(() => 4 / 5)"), True)
            got['off center, in the collage and in the tray: the same once saved and opened'] = (await pg.evaluate("""() => [1, 6].every(n => {
              const shown = () => JSON.stringify(rounded(shownCropNow(photoCalled(n)))), middle = shown(); setTile(photoCalled(n), { centeredOn: { x: .4, y: .5 } }); const was = shown(); restore(JSON.parse(layout())); return was !== middle && shown() === was })"""), True)
            got['a new HTML tile has it, and a photo of that shape in its place moves nothing'] = (await pg.evaluate("""() => { const plain = newTile({ type: 'html', name: 'Plain' });
              place([plain], lineAt(photoCalled(5).id, 'right')); const inShape = near(cropShape(plain), 4 / 5), were = spotsNow();
              place([newPhotoTile({ key: './photo 7.jpg', ratio: 1 }, collageNow().settings)], { zone: 'middle', at: plain.id }); return inShape && spotsNow().every((spot, i) => isSamePlace(spot, were[i])) }"""), True)
            # Typed: one number alone waits; Enter again, for another photo selected
            await pg.evaluate("setShape({}); selectOnly('./photo 1.jpg')"); await settle(); before = await layout(); await type_in('#tile-shape-w', 7); await pg.keyboard.press('Enter'); half = [await layout() == before, await pg.is_visible('#tile-shape-menu')]
            await shut_menus(); await open_menu('tile-shape-menu'); half.append(await pg.input_value('#tile-shape-w'))
            await type_in('#tile-shape-w', 7); await type_in('#tile-shape-h', 6); await pg.keyboard.press('Enter'); typed = await photos_in('7 / 6'); await shut_menus()
            await pg.evaluate("selectOnly('./photo 2.jpg')"); await open_menu('tile-shape-menu'); await pg.focus('#tile-shape-h'); await pg.keyboard.press('Enter'); await shut_menus()
            got['typed'] = ([*half, typed, await photos_in('7 / 6')], [True, True, '', [1], [1, 2]])
            await pg.evaluate("selectOnly('./photo 1.jpg', './photo 2.jpg')"); await pick('#photo-own'); got['Photo’s own'] = ([await pg.evaluate("allIn(cropShape)"), await shown()], [True, ['Photo\'s own']])
            # In the crop editor, a grouped photo's: seen at once, with Apply for that one only, and not for new ones
            await restore_to(start); await pg.evaluate("selectOnly('./photo 4.jpg', './photo 5.jpg')"); await press('g'); await press('Escape'); before = await layout(); await open_editor(tile(4)); look = lambda: pg.evaluate("near(cropShape(draftNow(), cropToShow()), 1)")
            async def pick_here(choice): await pg.click('#draft-shape-btn'); await pg.locator(f'#draft-shape-menu {choice}').click()
            own_look = [await look(), await pg.is_disabled('#apply')]; await pick_here(square); seen = [await look(), await pg.is_visible('#tile-view'), await layout() == before]
            await press('ControlOrMeta+z'); undone = await look(); await pick_here(square); await pg.click('#apply'); await settle()
            got['in the crop editor'] = ([own_look, seen, undone, await photos_in('1'), await pg.evaluate("groupsIn(collageNow().tiles).map(tiles => tiles.length)"), await shown()], [[False, True], [True, True, True], False, [4], [2], ['Photo\'s own']])
            await open_editor(tile(4)); got['opened again, it’s as it was set, and a new crop keeps the shape, the place and what shows, as far as it can'] = (await pg.evaluate("""() => { const el = elements.get(draftNow().id), place = JSON.stringify(el.tile.sides);
              const seen = [$('draft-shape-menu').querySelector('.current').textContent, getComputedStyle($('adopt-tile-view')).display];
              setCropBox({ x: .5, y: 0, w: .5, h: 1 }); const willShow = cropToShow(), same = (a, b) => Math.abs(a - b) < 1e-3; $('apply').click();
              const shown = shownCropNow(el.tile); return JSON.stringify(seen) === '["1:1","block"]' && JSON.stringify(el.tile.sides) === place && same(shown.x, .5) && same(shown.w, willShow.w) }"""), True)
            # Nothing to apply: the dashes dragged the way they can't go, or one number of a shape typed
            await restore_to(start); await pg.evaluate("setShape({ width: 1, height: 1 }, [photoCalled(4)])"); await settle(); await open_editor(tile(4)); applies = lambda: pg.evaluate("[!$('apply').disabled, editorHistory.canUndo()]")
            edge = await pg.locator('#tile-view').bounding_box(); await drag_by(edge['x'], edge['y'] + edge['height'] * .4, 0, edge['height'] * .2); nothing = [await applies()]
            await open_menu('draft-shape-menu'); boxes = pg.locator('#draft-shape-menu input'); await boxes.nth(0).fill(''); nothing.append(await applies()); await boxes.nth(0).fill('4'); nothing.append(await applies()); await shut_menus()
            got['nothing to apply: the dashes dragged the way they can’t go, or one number of a shape; with both, there is'] = (nothing, [[False, False], [False, False], [True, False]])
            got['× forgets where the dashes were: a shape chosen again is centered'] = (await pg.evaluate("""() => { const centered = () => { const { x, w } = cropToShow(), { crop } = draftNow(); return near(x + w / 2, crop.x + crop.w / 2) };
              showDraft(withTileShape(draftNow(), { width: 1, height: 1 })); showDraft({ centeredOn: { x: 0, y: 0 } }); const was = centered(); $('discard-tile-view').click(); showDraft(withTileShape(draftNow(), { width: 1, height: 1 })); return [was, centered()] }"""), [False, True]); await pg.evaluate("$('crop-editor').close()")
            # The tile view: dragged, kept as the crop's resized, made the crop, or given up
            async def drag_in_photo(x, y, dx): box = await pg.locator('#stage').bounding_box(); await drag_by(box['x'] + x * box['width'], box['y'] + y * box['height'], dx * box['width'], 0)
            view = lambda: pg.evaluate("(({ x, w }) => [x, w].map(n => Math.round(n * 100)))(cropToShow())"); crop = lambda: pg.evaluate("(({ x, w }) => [x, w].map(n => Math.round(n * 100)))(draftNow().crop)")
            places = lambda: pg.evaluate("collageNow().tiles.map(tile => Object.values(tile.sides).map(n => Math.round(n * 1000)))")
            await restore_to(start); await pg.evaluate("setShape({ width: 1, height: 1 }, [photoCalled(4)])"); await settle(); places_were = await places(); await open_editor(tile(4)); x, w = await view(); whole = await crop()
            await pg.click('#reset-crop')   # the whole photo
            x, w = await view(); full = await crop(); texts = await pg.evaluate("$('text-boxes').childElementCount"); await drag_in_photo(.5, .4, .1); inside = [await view(), await crop(), await pg.evaluate("$('text-boxes').childElementCount") - texts]
            stage = await pg.locator('#stage').bounding_box(); over = []
            for at in (x / 100, .5): await pg.mouse.move(stage['x'] + at * stage['width'], stage['y'] + .4 * stage['height']); over.append(await pg.evaluate("([x, y]) => getComputedStyle(document.elementFromPoint(x, y)).cursor", [stage['x'] + at * stage['width'], stage['y'] + .4 * stage['height']]))
            got['inside the dashes, the cursor is for typing, and a drag moves nothing; on them, it’s to move them'] = ([over, inside], [['move', 'text'], [[x, w], full, 0]])
            await drag_in_photo(x / 100, .4, .1); moved = [await view(), await crop()]; await drag_in_photo((x + 10) / 100, .4, .9); far = await pg.evaluate("(({ x, w }) => Math.round((x + w) * 100))(cropToShow())")
            got['the dashes dragged, no further than the crop, which stays'] = ([moved, far, await pg.is_visible('#tile-view')], [[[x + 10, w], full], 100, True])
            await press('ControlOrMeta+z'); await drag_in_photo(full[0] / 100, .5, .05); got['a grip dragged: the crop resized, the dashes where they were'] = ([await view(), await crop()], [[x + 10, w], [full[0] + 5, full[1] - 5]])
            await pg.click('#adopt-tile-view'); adopted = [await view(), await crop(), await pg.is_visible('#tile-view')]; await pg.click('#apply'); await settle()
            got['the crop icon: what shows is the crop, and nothing moves'] = ([*adopted, await places()], [[x + 10, w]] * 2 + [False, places_were])
            await press('ControlOrMeta+z'); await settle(); await open_editor(tile(4)); await pg.click('#discard-tile-view'); dropped = [await view(), await pg.is_visible('#tile-view')]; await pg.click('#apply'); await settle()
            got['×: all of the crop, in the photo’s own shape'] = ([*dropped, await pg.evaluate("isOf(photoCalled(4), cropShape(photoCalled(4)))"), (await labels())[0]], [whole, False, True, 'Photo\'s own'])
            # ✥ on the tile
            await press('ControlOrMeta+z'); await settle(); before = await steps(); pan_btn = tile(4).locator('.pan-btn'); shown_x = lambda: pg.evaluate("Math.round(shownCropNow(photoCalled(4)).x * 100)")
            async def middle_of(of): box = await of.bounding_box(); return box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
            async def cursor_at(x, y): await pg.mouse.move(x, y); await pg.wait_for_timeout(50); return await pg.evaluate(CURSOR)
            async def drag_panning(dx): await point_at_x(tile(4)); await pan_btn.click(); await drag_by(*await middle_of(tile(4)), dx, 0); await settle()
            await point_at_x(tile(4)); cursors = [await cursor_at(*await middle_of(pan_btn))]; await pan_btn.click(); cursors.append(await cursor_at(*await middle_of(tile(4)))); lit = await tile(4).evaluate("el => el.matches('.panning')")
            await point_at_x(tile(4)); await pan_btn.click(); cursors.append(await cursor_at(*await middle_of(tile(4)))); got['✥ is a button: clicked, a drag anywhere on the tile pans; again, it doesn’t'] = ([*cursors, lit], ['', 'move', 'grab', True])   # (none: the button's own)
            await drag_panning(-5000); right = await pg.evaluate("(({ x, w }) => Math.round((x + w) * 100))(shownCropNow(photoCalled(4)))"); await drag_panning(5000); left = await shown_x()
            got['✥ clicked, the tile dragged: the part that shows, no further than the crop; a step each'] = ([right, left, await pg.evaluate("Math.round(photoCalled(4).crop.w * 100)"), await places(), await steps() - before], [100, whole[0], whole[1], places_were, 2])
            await point_at_x(tile(4)); covered = await pg.evaluate("""() => { const el = elements.get(photoCalled(4).id), was = el.style.cssText, seen = [];   // each size, with ⤢ grayed and not: how many, how they're laid out, × first, and whether inside it, clear of its middle; and that ⤢ moves no ✥
              el.classList.add('btns-near'); for (const [width, height] of [[50, 150], [50, 260], [65, 210], [65, 260], [120, 100], [120, 210]]) { Object.assign(el.style, { width: `${width}px`, height: `${height}px` });
                const panAt = []; seen.push([...[false, true].map(restores => { el.querySelector('.restore-btn').disabled = !restores; const r = boxOf(el), btns = [...el.querySelectorAll('.round-btn')].map(boxOf).filter(({ w }) => w), [first, ...rest] = btns; panAt.push(JSON.stringify(boxOf(el.querySelector('.pan-btn'))));
                  const layout = rest.every(({ x, y }) => x === first.x && y > first.y) ? 'column' : rest.every(({ x, y }) => y === first.y && x < first.x) ? 'row' : 'neither';
                  return [btns.length, btns.length > 1 ? layout : '', btns.every(({ x, y, w, h }) => x >= r.x && x + w <= r.x + r.w && y + h < r.y + r.h / 2 + 1)].join(' ') }), panAt[0] === panAt[1]]); }
              el.style.cssText = was; el.classList.remove('btns-near'); return seen }""")
            got['the buttons: in a row, or on a narrow tile one under the other, × first; inside it, clear of its middle'] = (covered, [['1  true', '2 column false', True], ['3 column true', '3 column true', True], ['1  true', '2 row true', True], ['3 column true', '3 column true', True], ['3 row true', '3 row true', True], ['3 row true', '3 row true', True]])
            async def click_zoom_click(of):   # ✥ clicked, a scroll there, and a click again where it was
                await point_at_x(of); at = await middle_of(of.locator('.pan-btn')); seen = []; await pg.mouse.move(*at)
                for step in (lambda: pg.mouse.click(*at), lambda: pg.mouse.wheel(0, -200), lambda: pg.mouse.click(*at)): await step(); await settle(); seen.append(await of.evaluate("el => [el.matches('.panning'), el.tile.zoom > 1, !el.querySelector('.restore-btn').disabled]"))
                return seen
            await restore_to(start); await settle(); twice = [await click_zoom_click(tile(5))]
            await restore_to(start); await settle(); await to_tray(tile(5)); await settle(); twice.append(await click_zoom_click(pg.locator('#tray .tile[data-name="./photo 5.jpg"]'))); await restore_to(start); await settle()
            got['✥ clicked, a zoom, and a click in the same spot: off again, the zoom kept; in the tray too'] = (twice, [[[True, False, False], [True, True, True], [False, True, True]]] * 2)
            title = pg.locator('.tile[data-name=Title]'); has_pan = []
            for of in (tile(5), title): await point_at_x(of); has_pan.append([await of.evaluate("({ tile }) => showsPartNow(tile)"), await of.locator('.pan-btn').is_visible()])
            got['✥ on a tile that shows all of its crop too, a photo or an HTML tile'] = (has_pan, [[False, True], [False, True]])
            await pg.mouse.move(*await middle_of(tile(5))); await pg.keyboard.down(' '); await pg.wait_for_timeout(50); held = await tile(5).evaluate("el => el.matches('.panning')"); await pg.keyboard.press('a'); await pg.keyboard.up(' '); await pg.keyboard.press('Escape'); await pg.wait_for_timeout(50)
            got['lit while Space is held too'] = ([held, await tile(5).evaluate("el => el.matches('.panning')")], [True, False])
            await press('Escape'); await pick(upright); new_said = await said(); await pg.evaluate("selectOnly('./photo 4.jpg')"); await pg.evaluate("say('')"); await pick(square); got['with none selected, it says it’s for new ones'] = (['4:5' in new_said, await said()], [True, ''])
            await restore_to(was); return [[what, came_to, wanted] for what, (came_to, wanted) in got.items() if came_to != wanted]
        check('Tile shape: only the selected photos take it, never an HTML tile, nor any crop; new ones start in the last one set; ⤢ after an edge drag brings it back; typed; Photo’s own; in the crop editor, for that photo only, the dashes dragged, the crop icon and ×; ✥ (what’s listed isn’t as wanted)',
              await tile_shapes(), [])

        # ── Shuffle with a tile shape ── a title, three photos (one zoomed in), a row of smaller ones and a spacer
        was = await layout()
        await pg.evaluate("""() => { const photo = n => photoEntry(`./photo ${n}.jpg`), html = (name, width) => ({ type: 'html', name, page: { width, height: 300, color: '#eeeeee' } });
          setSettings({ tileShape: { width: 4, height: 5 } });
          restore({ ...inPlaces({ ...JSON.parse(layout()), rows: [[html('Title', 1800)], [1, 2, 3].map(photo), [...[4, 5, 6, 7].map(photo), html('Spacer', 240)]] }), tray: [] });
          setTile(collageNow().tiles[1], { zoom: 1.5 }); }"""); await settle()
        in_places = lambda: pg.evaluate("""() => { const { tiles } = collageNow(), names = tiles.map(tileName); window.shown ??= new Map(tiles.map(tile => [tileName(tile), shownCropNow(tile)]));   // (as at first)
          const looksSame = tile => { const was = shown.get(tileName(tile)), now = shownCropNow(tile); return Object.keys(was).every(key => Math.abs(now[key] - was[key]) < toTheEye); };
          return [tiles.map(tile => tile.sides), [names[0], tiles.every(looksSame)], [names.slice(1, 4), names.slice(4)]] }""")
        start, (places, title, sizes), steps = await layout(), await in_places(), await pg.evaluate("undoSteps()"); orders = []
        for _ in range(4):   # (each could by chance leave all as it was)
            await collage_menu('shuffle'); await settle(); now = await in_places(); orders.append(now[2]); await press('ControlOrMeta+z'); await settle()
            if now[:2] != [places, title] or [sorted(row) for row in now[2]] != [sorted(row) for row in sizes]: break
        check('Shuffle with all photos in one tile shape: every place stays; the tiles trade places with those the same size, a spacer as any other, each showing what it did (the title, alone in its size, stays); undone',
              [now[:2] == [places, title], [[sorted(row) for row in order] for order in orders] == [[sorted(row) for row in sizes]] * 4, any(order != sizes for order in orders), await layout() == start, await pg.evaluate("undoSteps()") - steps], [True] * 4 + [0])
        await restore_to(start); await pg.evaluate("setShape({ width: 1, height: 1 }, [collageNow().tiles[1]])"); mixed = []
        for _ in range(3): await press('r'); await settle(); mixed.append(await pg.evaluate("[collageNow().tiles.some(isSpacer), collageNow().tiles.filter(isPhoto).map(tile => shapeName(tile)).sort().join(' ')]")); await press('ControlOrMeta+z')
        check('…with one photo in another tile shape, a new layout, each photo keeping its own', mixed, [[False, ' '.join(['1:1'] + ['4:5'] * 6)]] * 3)
        await restore_to(was)

        # ── The Collage size menu: a choice sets the size shown on it or in its tooltip; My screen its own size; Any use a new collage's; the one set is blue ──
        size_was = await layout(); steps = await pg.evaluate("undoSteps()"); as_shown = []
        async def choose(choice):   # the numbers on it, or in its tooltip if it's named by its shape; the size it sets; whether it's blue in the menu then
            await open_menu('collage-size-menu'); shown = await choice.evaluate("choice => (choice.textContent ? choice.title : getComputedStyle(choice, '::after').content).match(/[0-9]+/g).slice(0, 2).map(Number)")
            await choice.click(); size = await pg.evaluate("[collageNow().settings.size.width, collageNow().settings.size.height ?? null]")
            await open_menu('collage-size-menu'); blue = await choice.evaluate("choice => choice.matches('.current')"); await shut_menus()
            return [shown, size, blue]
        shapes = pg.locator('#collage-size-menu button:not(:empty)')
        for i in range(await shapes.count()):
            across, down = map(int, (await shapes.nth(i).text_content()).split(':')); shown, *then = await choose(shapes.nth(i))
            as_shown.append(then == [shown, True] and shown[0] * down == shown[1] * across)
        shown, *then = await choose(pg.locator('#collage-size-menu button:not([data-height], #any-use)')); as_shown.append(then == [[*shown, None], True])   # Email
        mine = await choose(pg.locator('#my-screen')); any_use = await choose(pg.locator('#any-use'))
        screen_size = await pg.evaluate("[screen.width, screen.height].map(length => length * devicePixelRatio)"); new_width = await pg.evaluate("collageDefaults.size.width")
        check('the Collage size menu: each shape sets the size in its tooltip, which is that shape, Email its width and no height, My screen its own size, Any use what a new collage starts with; the one set is blue; each one undo step',
              [len(as_shown) > 1 and all(as_shown), mine, any_use, await pg.evaluate("undoSteps()") - steps],
              [True, [screen_size, screen_size, True], [[new_width], [new_width, None], True], len(as_shown) + 2])
        await restore_to(size_was)

        # ── Zooming the collage: a pinch (Ctrl + wheel) wherever the pointer is; beside it, out as far as it goes, then back in; a double-click the same ──
        await pg.evaluate("setViewZoom(1)")   # (what's done above can leave it smaller: see fitView)
        width = lambda: pg.evaluate("collage.getBoundingClientRect().width"); full = await width()
        box = await pg.locator('main').bounding_box(); beside = (box['x'] + 10, box['y'] + box['height'] / 2)
        whole_in_view = lambda: pg.evaluate("collage.getBoundingClientRect().height <= main.clientHeight - 2 * parseFloat(getComputedStyle(main).paddingTop) + 1")
        layout_was = await layout(); everywhere = []
        async def zoom_view():
            await pg.mouse.move(*beside); await pg.keyboard.down('Control'); await pg.mouse.wheel(0, 100)
            one_notch = [await width() < full, await whole_in_view()]
            for _ in range(15): await pg.mouse.wheel(0, 100)
            out = [*one_notch, await whole_in_view()]
            for _ in range(15): await pg.mouse.wheel(0, -100)
            await pg.keyboard.up('Control'); back = round(await width()) == round(full)
            await pg.mouse.dblclick(*beside); clicked_out = [await width() < full, await whole_in_view()]
            await pg.mouse.dblclick(*beside)
            for place in ('#collage > .tile', '#tray', '#picker', 'header'):   # wherever the pointer is
                await pg.hover(place); await pg.keyboard.down('Control'); await pg.mouse.wheel(0, 100); smaller = await width() < full
                for _ in range(2): await pg.mouse.wheel(0, -100)
                await pg.keyboard.up('Control'); everywhere.append(smaller and round(await width()) == round(full))
            return [*out, back, *clicked_out, round(await width()) == round(full), everywhere, await layout() == layout_was]
        await gesture('Ctrl + wheel (as a pinch comes) beside the collage: a notch only part of the way, more no smaller than the whole of it in view; back to full width; '
                      'a double-click beside it the same, out and back; a pinch over a tile, the tray, the sidebar or the toolbar too; no crop changed, nor an undo step', zoom_view, lambda seen: seen, [True, False, *[True] * 5, [True] * 4, True], moves=False)

        # The Zoom slider: its place in its range (0: its left end), and whether it's grayed
        slider_at = lambda: pg.evaluate("(({ min, value, disabled }) => [+((value - min) / (1 - min)).toFixed(2), disabled])($('view-zoom'))")
        async def slid(to): await pg.evaluate("to => { const slider = $('view-zoom'); slider.value = +slider.min + to * (1 - slider.min); slider.oninput({ target: slider }) }", to); await settle()
        steps_were = await pg.evaluate("undoSteps()"); at_full = await slider_at(); await pg.mouse.dblclick(*beside); await settle(); at_whole = await slider_at()
        await slid(0.5); half_way = [full > await width(), await whole_in_view(), await slider_at()]
        await slid(0); whole = await whole_in_view(); await slid(1); back = round(await width()) == round(full)
        await pg.set_viewport_size({**window_size, 'height': 6000}); await settle(); all_fits = await slider_at(); await pg.set_viewport_size(window_size); await settle()
        check('the Zoom slider: at its right end at full width, its left with the whole collage in view (a double-click moves it); it zooms the view between them; grayed at its right end if it all fits, and still whole once it no longer does; no undo step',
              [at_full, at_whole, half_way, whole, back, all_fits, await slider_at(), await pg.evaluate("undoSteps()") == steps_were],
              [[1, False], [0, False], [True, False, [0.5, False]], True, True, [1, True], [0, False], True])

        # ── In view whole before a change, it is after it; however tall it gets; not if it was zoomed in ──
        was = await layout(); await begin([[1, 2, 3], [8, 10, 9], [6, 7, 5]], tray=[4]); await pg.evaluate("setViewZoom(0)")
        view = lambda: pg.evaluate("[viewZoom, collage.getBoundingClientRect().width / main.clientWidth].map(share => +share.toFixed(2))")
        add_row = lambda: pg.evaluate("""() => { const zoom = viewZoom; place([collageNow().tray[0]], { zone: 'outside', side: 'bottom' });   // 4, a wide one
            return [collage.getBoundingClientRect().height <= main.clientHeight - 2 * cssPx('padding-top', main) + 1, viewZoom === zoom] }""")   # in view whole, before anything's drawn; and the zoom left as it was
        before = await view(); box = await pg.locator('#collage').bounding_box()
        await drag(tile(4), box['x'] + box['width'] / 2, box['y'] + box['height'] - 2); dropped = await whole_in_view(); after = await view()
        await press('ControlOrMeta+z'); undone = [await whole_in_view(), await view() == before]; await press('ControlOrMeta+Shift+z'); redone = [await whole_in_view(), await view() == after]
        await press('ControlOrMeta+z'); at_once = await add_row()
        await press('ControlOrMeta+z'); await slid(0.5); zoomed_in = await add_row(); await press('ControlOrMeta+z'); await slid(0)
        await pg.evaluate("for (let i = 0; i < 4; i++) place([newCopy(collageNow().tiles[0])], { zone: 'outside', side: 'bottom' })")   # rows of one: far taller than wide
        tall = [await whole_in_view(), (await view())[1] < after[1] / 2]
        check('in view whole before a drop, an undo or a redo, the collage is after it, before anything is drawn; however tall it gets; zoomed in, the view stays as it is',
              [dropped, after[1] < before[1], undone, redone, at_once, tall, zoomed_in], [True, True, [True, True], [True, True], [True, False], [True, True], [False, True]])
        # …and kept so as main's height changes, but not during a drag: the edge follows the pointer, and the view's fitted once it's let go
        async def in_view(): await begin([[1, 2, 3], [8, 10, 9], [6, 7, 5]], tray=[4]); await pg.evaluate("setViewZoom(0)"); await settle()
        await in_view(); await pg.evaluate("notify('a notice')"); await settle(); kept = [await whole_in_view(), (await add_row())[0]]; await pg.evaluate("clearNotice()"); await settle()
        await in_view(); box = await pg.locator('#tray-edge').bounding_box(); tray_edge = box['x'] + box['width'] / 3, box['y'] + box['height'] / 2
        await drag_by(*tray_edge, 0, -60); await settle(); kept.append(await whole_in_view()); await drag_by(tray_edge[0], tray_edge[1] - 60, 0, 60); await settle()
        await pg.set_viewport_size({**window_size, 'height': window_size['height'] - 100}); await settle(); kept.append(await whole_in_view()); await pg.set_viewport_size(window_size); await settle()
        await in_view(); x, y = await row_edge(2); zoom, height = (await view())[0], (await pg.locator('#collage').bounding_box())['height']
        await pg.mouse.move(x, y); await pg.mouse.down(); await pg.mouse.move(x, y - 40, steps=4); await settle()
        dragged = [(await view())[0] == zoom, abs(height - (await pg.locator('#collage').bounding_box())['height'] - 40) < 2]; await pg.mouse.up(); await settle()
        check('in view whole, the collage stays so with a notice (and a change then), a taller tray, a shorter window; its bottom edge dragged up follows the pointer, the view zoomed only once it’s let go',
              [kept, dragged, (await view())[0] > zoom, await whole_in_view()], [[True] * 4, [True, True], True, True])
        await restore_to(was); await pg.evaluate("setViewZoom(1), main.scrollTo(0, 0)"); await settle()

        # ── Full screen: F, and F again to leave (Esc there is Chrome's own, and never reaches the page) ──
        cdp = await pg.context.new_cdp_session(pg)
        await pg.evaluate("""() => { window.heightsInWindow = [];   // the window's height each time <body>'s class changes, unless the collage is shown alone
            new MutationObserver(() => isFullScreen() || heightsInWindow.push(innerHeight)).observe(document.body, { attributeFilter: ['class'] }) }""")
        async def toggle_full_screen(on):   # the window gets its new size only after, as on a Mac
            await pg.keyboard.press('f'); await pg.wait_for_function(f"!!document.fullscreenElement === {str(on).lower()}")
            new_size = {'width': 1600, 'height': 1400} if on else window_size   # (set_viewport_size refuses a full-screen window)
            await cdp.send('Emulation.setDeviceMetricsOverride', {**new_size, 'deviceScaleFactor': 1, 'mobile': False})
            await pg.wait_for_function(f"isFullScreen() === {str(on).lower()}"); await settle()
        on_screen = lambda: pg.evaluate("""(() => {   // whole, as large as fits (as wide or as tall as the screen), centered; nothing else shown
            const r = collage.getBoundingClientRect(), near = (a, b) => Math.abs(a - b) < 1;
            return [r.top > -1 && r.bottom < innerHeight + 1, near(r.width, innerWidth) || near(r.height, innerHeight),
                    near(r.left, innerWidth - r.right) && near(r.top, innerHeight - r.bottom),
                    !['header', '#picker', '#tray', '#readout'].some(part => document.querySelector(part).checkVisibility())] })()""")
        await pg.mouse.dblclick(*beside); await pg.mouse.move(*beside); await pg.keyboard.down('Control'); await pg.mouse.wheel(0, -20); await pg.keyboard.up('Control')   # zoomed part way
        await pg.evaluate("say(''), main.scrollTo(0, 50)")   # (a message still on would show there too)
        view_now = lambda: pg.evaluate("[collage.getBoundingClientRect(), main.scrollTop].map(each => JSON.stringify(each))"); in_window = await view_now()
        await toggle_full_screen(True); fitted_each_time = [await on_screen()]
        await pg.keyboard.press('r'); await settle(); fitted_each_time.append(await on_screen())
        await press('ControlOrMeta+z'); fitted_each_time.append(await on_screen())
        x, y = await row_edge(0); collage_top = lambda: pg.evaluate("collage.getBoundingClientRect().top"); top_was = await collage_top(); before_drag = await layout()
        await pg.mouse.move(x, y); await pg.mouse.down(); await pg.mouse.move(x, y + 40, steps=5); await settle(); top_stays = await collage_top() == top_was
        await pg.mouse.up(); await settle(); fitted_each_time.append(await on_screen()); resized = await layout() != before_drag
        await press('ControlOrMeta+z'); await toggle_full_screen(False)
        check('F: the collage full screen, whole, centered, nothing else; so again after R, undo and a row’s edge dragged (its top staying put meanwhile); '
              'F again: the view as it was, the toolbar and the rest back only once the window has shrunk',
              [fitted_each_time, top_stays, resized, await view_now() == in_window, await pg.evaluate("[...new Set(heightsInWindow)]")],
              [[[True] * 4] * 4, True, True, True, [window_size['height']]])
        was = await layout(); await in_view(); await toggle_full_screen(True); await add_row(); await toggle_full_screen(False)
        check('in view whole before F, and a row added in full screen: whole when it’s left', await whole_in_view(), True)
        await restore_to(was); await pg.evaluate("setViewZoom(1), main.scrollTo(0, 0)"); await settle()

    async def tray_checks():
        await begin([[2, 3], [4], [5, 1], [6, 7, 8], [9, 10]], crops={7: {'x': 0, 'y': 0.3, 'w': 1, 'h': 0.4}})   # 7 a wide strip: all in the tray, they don't fit
        # ── Tray ──
        row_count = len(await rows())
        async def taken_out(_): return [4 in await in_collage(), len(await rows()), await in_tray()]
        await gesture('× takes 4 out to the tray, selected there; its emptied row goes', lambda: remove(4), taken_out, [False, row_count - 1, [4]], moves=True, selected=[4])
        await press('Escape')
        await tile(1).scroll_into_view_if_needed()
        async def before_1(_): return [next(row for row in await rows() if 1 in row), await in_tray()]
        await gesture('from the tray into a row, before 1', lambda: drag_onto(4, 1, 'left'), before_1, [[5, 4, 1], []], moves=True)
        await remove(1); await tile(6).scroll_into_view_if_needed()
        await gesture('a tile dragged onto the tray lights it up; most recent first; nothing selected', lambda: to_tray(tile(6)),
                      lambda seen: awaited(seen, in_tray()), ['tray', [6, 1]], moves=True)
        trimmed_to_tray = []
        for replaced_by in (None, 6):   # × on a trimmed tile, or a photo from the picker in its place: in the tray, its whole crop, drawn so
            here = await layout()
            n = await pg.evaluate(f"({NUMBER})(collageNow().tiles[0])")
            trimmed_to_tray.append(await tile(n).evaluate("""(el, key) => { trimAll(); const was = isTrimmedNow(el.tile);
                place([key ? newTile(photoEntry(key)) : el.tile], key ? { zone: 'middle', at: el.key } : { zone: 'tray' });
                const { tile: { crop }, image: { style } } = el; return [was, tray.firstChild === el, JSON.stringify(shownCropNow(el.tile)) === JSON.stringify(crop), Math.abs(parseFloat(style.width) - 100 / crop.w) < .01, Math.abs(parseFloat(style.height) - 100 / crop.h) < .01] }""",
                replaced_by and f'./photo {replaced_by}.jpg'))
            await restore_to(here); await settle()
        check('a trimmed tile put in the tray, or replaced by a photo from the picker, shows its whole crop there', trimmed_to_tray, [[True] * 5] * 2)
        stayed = [await to_tray(tile(1)), await in_tray()]
        await gesture('one dragged from the tray and let go over it: not lit, it stays put; ⌘-dragged: the tray lit, a copy at its front',
                      lambda: copy_drag(to_tray(tile(1))), lambda seen: awaited(stayed, seen, in_tray()), [['', [6, 1]], 'tray', [1, 6, 1]], moves=True)
        await press('ControlOrMeta+z')
        await tile(6).evaluate("({ tile }) => setTile(tile, { ...showingAll({ x: 0.1, y: 0.1, w: 0.5, h: 0.5 }), html: 'Hi' })")
        await gesture('× in the tray takes a tile out: its thumbnail no longer dimmed in the picker, selected there', lambda: remove(6),
                      lambda _: awaited(in_tray(), used()), [[1], 'uuuuu-uuuu'], moves=True, selected=keys(6))
        await tile(5).scroll_into_view_if_needed(); box = await tile(5).bounding_box()
        async def replaced(seen):
            return [seen, next(row for row in await rows() if 6 in row), await in_tray(), await tile(6).evaluate("({ tile }) => [tile.crop, tile.html]")]
        await gesture('from the picker onto the middle of 5: a ring; 6 takes its place, 5 to the tray; '
                      '6, cropped and written on before it was taken out, comes in fresh: the whole image, nothing written',
                      lambda: drag(thumbnail(6), box['x'] + box['width'] / 2, box['y'] + box['height'] / 2), replaced,
                      ['ring', [6, 4], [5, 1], [{'x': 0, 'y': 0, 'w': 1, 'h': 1}, '']], moves=True)
        box = await tile(4).bounding_box(); boxes_before = await collage_boxes()
        async def option_drop():   # Option pressed and let go over the tile, then held at the drop
            async def labels():
                plain = await pointer_label(); await pg.keyboard.down('Alt'); held = await pointer_label()
                await pg.keyboard.up('Alt'); released = await pointer_label(); await pg.keyboard.down('Alt')
                return [await marker(), held != plain, released == plain]
            seen = await drag(thumbnail(1), box['x'] + box['width'] / 2, box['y'] + box['height'] / 2, during=labels)
            await pg.keyboard.up('Alt'); return seen
        async def took_its_shape(seen):
            return [seen, next(row for row in await rows() if 6 in row), await in_tray(), await collage_boxes() == boxes_before]
        await gesture('Option-dropped from the picker onto the middle of 4: the label says so only while Option is held; '
                      '1 takes its place in its shape, cropped; nothing in the collage moves; 4 to the tray', option_drop, took_its_shape,
                      [['ring', True, True], [6, 1], [4, 5, 1], True], moves=True)
        await press('ControlOrMeta+z')
        was = await tile(6).evaluate("({ tile }) => { setTile(tile, showingAll({ x: 0.1, y: 0.1, w: 0.5, h: 0.5 })); return tile.crop }")
        async def copied_in(seen):
            return [seen, await pg.evaluate("""(() => { const copy = tray.firstChild, tile = elements.get(collageNow().tiles.find(each => each.photo?.key === './photo 6.jpg').id);
                return [tileName(copy.tile), copy.tile.crop === wholeCrop, copy.image.src === tile.image.src] })()""")]
        await gesture('a used photo dragged from the picker, as any other: a new tile at the front '
                      'of the tray: the whole image, sharing its screen copy', lambda: to_tray(thumbnail(6)), copied_in,
                      ['tray', ['./photo 6.jpg', True, True]], moves=True)
        await press('ControlOrMeta+z')
        await tile(6).evaluate("({ tile }, crop) => setTile(tile, showingAll(crop))", was); await to_tray(tile(6))
        # The tray's tiles: their heights, and their tops (all the same: one row)
        tray_sizes = lambda: pg.evaluate("['offsetHeight', 'offsetTop'].map(k => [...new Set([...tray.children].map(tile => tile[k]))])")
        box = await pg.locator('#tray-edge').bounding_box(); x, y = box['x'] + 300, box['y'] + box['height'] / 2
        tray_was = (await tray_sizes())[0][0]; await drag_by(x, y, 0, -60); taller = await tray_sizes()
        await drag_by(x, y - 60, 0, -5000); tallest = await tray_sizes(); kept = await pg.evaluate("localStorage.sizes === document.body.style.cssText")
        box = await pg.locator('#tray-edge').bounding_box(); await drag_by(x, box['y'] + box['height'] / 2, 0, -200); no_taller = await tray_sizes() == tallest
        await pg.locator('#tray-edge').dblclick()
        tray_state = lambda: pg.evaluate("[isPanelHidden('--tray'), [...new Set([...tray.children].map(tile => tile.offsetWidth))], tray.children.length]")
        hidden = await tray_state(); n = await pg.evaluate(f"({NUMBER})(collageNow().tiles[0])"); await remove(n); sent = await tray_state()
        await press('ControlOrMeta+z'); await pg.locator('#tray-edge').dblclick(); back = (await tray_sizes())[0]
        await pg.evaluate("document.body.style.cssText = localStorage.sizes = ''")   # as it opens, for the checks below
        check('dragging the tray’s top edge: its tiles 60 px taller, still one row; it stops at its limit; kept in the browser; '
              'double-click: hidden, its tiles 0 wide; × on a collage tile: into it, still hidden; double-click: back as tall as it was',
              [taller[0], len(taller[1]), no_taller, kept, hidden[:2], sent, back],
              [[tray_was + 60], 1, True, True, [True, [0]], [True, [0], hidden[2] + 1], tallest[0]])
        # ── ‹ and › at the tray's ends, and a mouse's wheel over it (every tile in the tray, so they don't fit) ──
        await collage_menu('all-to-tray'); await pg.evaluate("tray.scrollLeft = 0"); await pg.locator('#tray .tile').nth(1).click(); selected_before = await selection()
        async def tray_scroll():   # once it's still: at its start, its end or between; ‹ and › showing
            await pg.wait_for_timeout(700)
            return await pg.evaluate("[tray.scrollLeft < 1 ? 'start' : tray.scrollLeft > tray.scrollWidth - tray.clientWidth - 1 ? 'end' : 'between', ...['tray-left', 'tray-right'].map(id => $(id).checkVisibility())]")
        at_start = await tray_scroll(); await pg.mouse.wheel(0, 40); wheeled = await tray_scroll()
        for _ in range(4):
            if await pg.locator('#tray-right').is_visible(): await pg.click('#tray-right'); at_end = await tray_scroll()
        for _ in range(4):
            if await pg.locator('#tray-left').is_visible(): await pg.click('#tray-left'); at_start_again = await tray_scroll()
        kept_selected = await selection() == selected_before != []
        await pg.locator('#tray-edge').dblclick(); in_strip = (await tray_scroll())[1:]; await pg.locator('#tray-edge').dblclick()
        await pg.evaluate("document.body.style.cssText = localStorage.sizes = ''"); await press('ControlOrMeta+z')
        check('a full tray: › at its start, both on the way (the wheel scrolls it sideways), ‹ at its end; they scroll it, the selection kept; neither with it hidden',
              [at_start, wheeled, at_end, at_start_again, kept_selected, in_strip],
              [['start', False, True], ['between', True, True], ['end', True, False], ['start', False, True], True, [False, False]])
        await tile(6).click(); await tile(1).click(modifiers=['ControlOrMeta'])
        await tile(4).scroll_into_view_if_needed()
        async def took_both(seen): return [seen, next(row for row in await rows() if 4 in row), await in_tray()]
        await gesture('⌘-click selects in the tray; dragging one takes the selection, its badge following',
                      lambda: drag_onto(6, 4, during=lambda: pg.evaluate("$('badge')?.textContent ?? ''")), took_both,
                      ['2 tiles', [4, 6, 1], [5]], moves=True)
        await press('ControlOrMeta+z')
        await tile(6).click(); await tile(1).click(modifiers=['ControlOrMeta'])
        await gesture('the two over a tile’s middle: the no-entry cursor, a label why, no marker; nothing dropped',
                      lambda: drag_onto(6, 4, 'middle', during=lambda: pg.evaluate("[!$('markers').firstChild, " + CURSOR + " === 'not-allowed', !!document.querySelector('#pointer-label.why-not')]")),
                      lambda seen: awaited(seen, in_tray()), [[True, True, True], [6, 5, 1]], moves=False, selected=[6, 1])
        await tile(5).click(); await tile(1).click(modifiers=['Shift'])
        await gesture('Shift-click selects a range in the tray; × on one removes the selection, their thumbnails selected in the picker',
                      lambda: remove(1), lambda _: in_tray(), [6], moves=True, selected=keys(1, 5))
        await press('ControlOrMeta+z'); await press('Escape')

        was, tray_were = await rows(), await in_tray(); onto = was[0][0]
        await gesture('a tray tile onto a collage tile’s middle: the two change places', lambda: drag_onto(tray_were[1], onto, 'middle'), lambda _: awaited(rows(), in_tray()),
                      [[[tray_were[1] if n == onto else n for n in row] for row in was], [onto if n == tray_were[1] else n for n in tray_were]], moves=True)
        await press('ControlOrMeta+z')

        # ── Something else done while a photo that's been dropped is still being read ──
        await begin([[2, 3], [4, 5]]); await pg.evaluate("main.scrollTo(0, 0)")
        await pg.evaluate("() => { window.readNow = decodeScreenCopy; window.waiting = []; decodeScreenCopy = async key => { await new Promise(go => waiting.push(go)); return readNow(key) } }")   # none read till let
        async def drop_unread(n, onto):   # photo n, not read before, dropped on the middle of tile `onto`
            await pg.evaluate("key => screenCopies.delete(key)", f'./photo {n}.jpg'); await thumbnail(n).scroll_into_view_if_needed(); box = await thumbnail(n).bounding_box()
            await pg.mouse.move(box['x'] + 20, box['y'] + 20); await pg.mouse.down(); await pg.mouse.move(*await on_own_edge(onto, 'middle'), steps=8); await pg.mouse.up()
        async def read(): await pg.evaluate("waiting.splice(0).forEach(go => go())"); await pg.wait_for_timeout(100)
        added = lambda: pg.wait_for_function("$('readout').dataset.said !== 'Adding…' && !document.activeViewTransition")
        await drop_unread(7, 3); await remove(3); await read(); await added(); tile_gone = [await rows(), await in_tray()]
        await press('ControlOrMeta+z'); await press('ControlOrMeta+z')
        await drop_unread(8, 3); start = await layout()
        await pg.mouse.move(*await row_edge(0)); await pg.mouse.down(); await pg.mouse.move((await row_edge(0))[0], (await row_edge(0))[1] + 20, steps=3)
        await read(); mid_drag = await rows(); await pg.mouse.up(); await added(); await settle(); after = await rows()
        await press('ControlOrMeta+z'); one_back = [await rows(), await layout() != start]; await press('ControlOrMeta+z')
        check('dropped to replace a tile, its photo still being read: the tile moved to the tray meanwhile, it goes to the front of the tray; an edge being dragged, it waits till that’s let go, each its own undo step',
              [tile_gone, mid_drag, after, one_back, await layout() == start], [[[[2], [4, 5]], [7, 3]], [[2, 3], [4, 5]], [[2, 8], [4, 5]], [[[2, 3], [4, 5]], True], True])
        await drop_unread(9, 2); await file_menu('new'); await loaded(); await read(); await pg.evaluate("() => { decodeScreenCopy = readNow }")
        none = await pg.evaluate("[allTiles(collageNow()).length, $('notice').hidden, $('readout').dataset.said ?? '']")
        await to_tray(thumbnail(9)); drawn = await tile(9).evaluate("tile => tile.image.decode().then(() => true, () => false)")
        check('…another collage opened meanwhile: it isn’t added there, nor any message; dropped there itself, it’s drawn', [none, drawn], [[0, True, ''], True])

    async def actions_checks():
        await begin([[2, 3], [4], [7, 8], [9, 10]], tray=[6, 1], size={'width': 2560, 'height': 1440}); await resize_row(0, 20)   # some trimmed, for Shuffle to show whole
        # ── Undo and redo ──
        top_left = (await rows())[0][0]; await tile(top_left).scroll_into_view_if_needed(); before = await layout()   # the top-left tile, then
        await drag_onto(6, top_left); after = await layout()
        await pg.click('#undo'); await settle(); by_button = [await layout() == before, await pg.is_disabled('#redo')]
        await pg.click('#redo'); await settle()
        check('Undo and Redo in the toolbar undo and redo; Redo grayed with nothing to redo',
              [*by_button, await layout() == after, await pg.is_disabled('#redo')], [True, False, True, True])
        last = (await in_collage())[-1]; await tile(last).scroll_into_view_if_needed(); await remove(last)
        await pg.evaluate("main.scrollTo(0, 0)"); await press('ControlOrMeta+z')
        in_view = await tile(last).evaluate("tile => { const r = tile.getBoundingClientRect(), m = main.getBoundingClientRect(); return r.top >= m.top - 1 && r.bottom <= m.bottom + 1 }")
        check('scrolled to the top, ⌘Z of a change at the bottom: the view goes to it (not left at the top)',
              [await pg.evaluate("main.scrollHeight > main.clientHeight * 1.5"), in_view, await layout() == after], [True, True, True])
        await pg.evaluate("main.scrollTo(0, 0)"); await press('Escape')   # back where the checks below expect it
        box = await tile(top_left).bounding_box(); steps = await pg.evaluate("undoSteps()")
        async def two_turns():
            await pg.mouse.move(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
            await pg.keyboard.down('Space'); await pg.mouse.wheel(0, -100); await pg.mouse.wheel(0, -100); await pg.keyboard.up('Space')
        await gesture('a zoom gesture (two wheel turns) is one undo step', two_turns, lambda _: pg.evaluate("undoSteps()"), steps + 1, moves=False)
        await press('ControlOrMeta+z')
        async def in_and_out():
            await tile(1).hover()   # in the tray, uncropped
            await pg.keyboard.down('Space'); await pg.mouse.wheel(0, -100); await pg.mouse.wheel(0, 300); await pg.keyboard.up('Space')
        await gesture('an uncropped tile zoomed in and back out in one gesture: no undo step', in_and_out, lambda _: pg.evaluate("undoSteps()"), steps, moves=False)
        placed = await in_collage()
        async def all_in_tray(_): return [await rows(), (await in_tray())[:len(placed)], await pg.is_disabled('#all-to-tray')]
        await gesture('Collage ▸ All to tray: the collage, in order, at the front of the tray; the item off', lambda: collage_menu('all-to-tray'),
                      all_in_tray, [[], placed, True], moves=True)
        await press('ControlOrMeta+z')
        collage_had = await in_collage(); freed = keys(*sorted(n for n in await in_tray() if n and n not in collage_had))
        await gesture('Collage ▸ Clear tray: the tray empty, the collage kept, the thumbnails of photos no longer in use selected in the picker', lambda: collage_menu('clear-tray'),
                      lambda _: awaited(in_tray(), pg.is_disabled('#clear-tray'), pg.evaluate("collage.children.length > 0")), [[], True, True], moves=True, selected=freed)
        await press('ControlOrMeta+z'); await press('Escape')
        collage_had, kept = await in_collage(), await in_tray()
        freed = keys(*sorted({n for n in collage_had if n and n not in kept}))
        await gesture('Collage ▸ Clear collage: the collage empty, the tray kept, the thumbnails of photos no longer in use selected in the picker', lambda: collage_menu('clear-collage'),
                      lambda _: awaited(rows(), pg.is_disabled('#clear-collage'), in_tray()), [[], True, kept], moves=True, selected=freed)
        await press('ControlOrMeta+z'); await press('Escape')

        # ── Groups ── (what a selection does is checked elsewhere: here, that a group is one, and a rectangle. Not covered: how the dashes look)
        now = json.loads(await layout()); start = [[1, 2, 3], [4, 5], [6, 7]]
        await begin(start, tray=[8, 9]); await pg.evaluate("setViewZoom(0)")
        groups = lambda: pg.evaluate(f"groupsIn(collageNow().tiles).map(tiles => tiles.map(tile => ({NUMBER})(tile) || 0))")   # (0: a spacer)
        boxes = lambda: pg.evaluate("new Promise(requestAnimationFrame).then(() => [...$('group-boxes').children].filter(box => box.checkVisibility({ visibilityProperty: true })).length)")
        async def boxes_at(x, y): await pg.mouse.move(x, y); return await boxes()
        async def take_back(): await press('ControlOrMeta+z'); await press('Escape'); await pg.evaluate("setViewZoom(0)")
        async def select(*numbers):
            await press('Escape')
            for i, n in enumerate(numbers): await tile(n).click(modifiers=['ControlOrMeta'] if i else [])
        offered = []
        for numbers in ([1, 2], [4, 5, 6, 7], [1], [1, 3], [1, 4]): await select(*numbers); offered.append(not await pg.is_disabled('#group-tiles'))
        check('Group tiles is for a rectangle: neighbors in a row, whole rows; not one tile, nor two apart, nor two of different widths in two rows', [*offered, await pg.is_disabled('#show-groups')], [True, True, False, False, False, True])
        await select(4, 5)
        await gesture('G: the tiles selected are a group, left selected, and nothing moves', lambda: press('g'), lambda _: awaited(groups(), rows()),
                      [[[4, 5]], start], moves=False, selected=[4, 5])
        text = await layout(); await press('g'); apart = await groups(); await press('g')
        check('G again ungroups them, and again: the same collage as before', [apart, await layout() == text], [[], True])
        await press('Escape'); await tile(4).click(); clicked = await selection(); await tile(1).click(modifiers=['ControlOrMeta']); added = await selection()
        await tile(4).click(modifiers=['ControlOrMeta'])
        check('a click on one selects just that one; ⌘-clicked, it’s added or taken out alone', [clicked, sorted(added), await selection()], [[4], [1, 4], [1]])
        away = 5, 5; shown = [await boxes_at(*away)]; await collage_menu('show-groups'); shown.append(await boxes_at(*away))
        await select(6, 7); await press('g'); await press('Escape'); shown.append(await boxes_at(*away))
        for _ in range(3): await collage_menu('show-groups'); shown.append(await boxes_at(*away))
        check('a group’s box isn’t seen with the pointer elsewhere; with Show groups on, one round each, a new one’s too; again, off', shown, [0, 1, 2, 0, 2, 0])
        both = [[4, 5], [6, 7]]
        await pg.evaluate("change(dropped(collageNow(), [newSpacer(collageNow().settings)], edgeAt(spotsOf(collageNow()), lineAt(tileCalled('./photo 5.jpg').id, 'right'), [])))")
        await select(4, 1, 2, 3); await press('g'); taken_in = await groups(); await press('g'); await press('Escape'); apart = await groups()
        check('a spacer among them, not selected, is grouped too, and G ungroups them all', [taken_in, apart], [[[1, 2, 3, 4, 5, 0], [6, 7]], [[6, 7]]])
        tidied = await pg.evaluate('''() => { const photo = n => photoEntry(`./photo ${n}.jpg`), spacer = { type: 'spacer' }, inGroups = collage => groupsIn(collage.tiles).map(tiles => tiles.length);
            const three = collageFrom(inPlaces({ rows: [[1, 2, 3].map(photo)] }), photoNow), one = regrouped(three, idsOf(three.tiles)), part = regrouped(one, idsOf(one.tiles.slice(0, 2)));
            const plan = inPlaces({ rows: [[photo(1), spacer, spacer, photo(2)]] }); plan.tiles.slice(0, 2).forEach(entry => entry.group = 1); const start = collageFrom(plan, photoNow);   // a spacer in a group, and one beside it
            return [inGroups(one), inGroups(part), [start, regrouped(start, idsOf(start.tiles))].map(({ tiles }) => tiles.filter(isSpacer).length)] }''')
        check('with two of a group of three, all of it is ungrouped; its spacer then joins the one beside it', tidied, [[3], [], [2, 1]])
        for _ in range(3): await take_back()
        handle = lambda n: pg.locator(f'#group-boxes > :nth-child({n}) > .group-handle')   # the nth group's
        async def click_handle(n): box = await handle(n).bounding_box(); await pg.mouse.move(box['x'] + 22, box['y'] + 12); await pg.mouse.move(box['x'] + 22, box['y'] + 3); await pg.evaluate("new Promise(requestAnimationFrame)"); await pg.mouse.click(box['x'] + 22, box['y'] + 3)   # (seen once the pointer's in the group; then by its upper half, out of it)
        async def drag_group(n, onto, side='right'): return await drag(handle(n), *await on_own_edge(onto, side))
        await gesture('a group’s handle dragged takes them all', lambda: drag_group(1, 3), lambda _: awaited(rows(), groups()), [[[1, 2, 3, 4, 5], [6, 7]], both], moves=True); await take_back()
        await gesture('⌘-dragged, a copy: a group of its own', lambda: copy_drag(drag_group(1, 3)), lambda _: groups(), [[4, 5], *both], moves=True); await take_back()
        in_group = [[1, 2, 3], [5, 4], [6, 7]], [[5, 4], [6, 7]]
        for how, move in {'by another’s edge': lambda: drag_onto(4, 5), 'on another, they trade places': lambda: drag_onto(4, 5, None)}.items():
            await gesture(f'one dragged inside its group, {how}: moved there, the group as it was', move, lambda _: awaited(rows(), groups()), [*in_group], moves=True); await take_back()
        await gesture('a click on the handle selects them all', lambda: click_handle(1), lambda _: awaited(groups()), [both], moves=False, selected=[4, 5]); await press('Escape')
        await gesture('one dragged out of a group of two: there’s no group left', lambda: drag_onto(4, 1), lambda _: awaited(rows(), groups()), [[[1, 4, 2, 3], [5], [6, 7]], [[6, 7]]], moves=True); await take_back()
        await gesture('…or by its side with Shift, for all of the line', lambda: with_shift(drag_onto(4, 5)), lambda _: awaited(rows(), groups()), [[[1, 2, 3], [5, 4], [6, 7]], [[6, 7]]], moves=True); await take_back()
        await gesture('…or in place of one outside: that one’s in the group', lambda: drag_onto(4, 1, None), lambda _: awaited(rows(), groups()), [[[4, 2, 3], [1, 5], [6, 7]], [[1, 5], [6, 7]]], moves=True); await take_back()
        await gesture('⌘-dragged out, a copy of just that one, in no group', lambda: copy_drag(drag_onto(4, 1)), lambda _: awaited(rows(), groups()), [[[1, 4, 2, 3], [4, 5], [6, 7]], both], moves=True); await take_back()
        await gesture('one dropped inside a group is in it', lambda: drag_onto(8, 4), lambda _: awaited(rows(), groups()), [[[1, 2, 3], [4, 8, 5], [6, 7]], [[4, 8, 5], [6, 7]]], moves=True); await take_back()
        async def on_border_right_of(n): box = await tile(n).bounding_box(); return box['x'] + box['width'] + await border_middle(), box['y'] + box['height'] / 2
        async def drop_on_border(): return await with_shift(drag(tile(8), *await on_border_right_of(5)))
        await gesture('one dropped on the border round it, with Shift, is not', drop_on_border, lambda _: awaited(rows(), groups()), [[[1, 2, 3], [4, 5, 8], [6, 7]], both], moves=True); await take_back()
        await gesture('one dropped by its last tile’s edge, without, is, at its end', lambda: drag_onto(8, 5), lambda _: awaited(rows(), groups()), [[[1, 2, 3], [4, 5, 8], [6, 7]], [[4, 5, 8], [6, 7]]], moves=True); await take_back()
        await gesture('one that trades places with a group’s takes its place in it', lambda: drag_onto(1, 4, None), lambda _: awaited(rows(), groups()), [[[4, 2, 3], [1, 5], [6, 7]], [[1, 5], [6, 7]]], moves=True); await take_back()
        await select(1, 2); await press('g'); await press('Escape')
        await gesture('one dropped beside its group, where it is already, leaves it', lambda: drag_onto(2, 3, 'left'), lambda _: awaited(rows(), groups()), [[[1, 2, 3], [4, 5], [6, 7]], both], moves=True); await take_back(); await take_back()
        async def middle_of(n): box = await tile(n).bounding_box(); return box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
        was = await layout(); pointed = [await boxes_at(*at) for at in [await middle_of(4), await on_border_right_of(4), await middle_of(1), await on_border_right_of(1)]]
        check('with Show groups off, a group has its box while the pointer’s in it, on a tile or an edge; not elsewhere', pointed, [1, 1, 0, 0])
        held = []
        for start in (await on_border_right_of(4), await middle_of(4), await middle_of(8)):   # an edge in it dragged, a tile of it, and one from the tray
            await pg.mouse.move(*start); await pg.mouse.down(); x, y = await middle_of(4); held.append([await boxes_at(x + 20, y), await boxes_at(*await middle_of(1))]); await press('Escape'); await pg.mouse.up()
        check('and so too while something’s dragged', [held, await layout() == was], [[[1, 0]] * 3, True])
        async def g_at(n, *chosen): await select(*chosen); await pg.mouse.move(*await middle_of(n)); await pg.evaluate("new Promise(requestAnimationFrame)"); await press('g'); return await groups()
        got = [[await g_at(4), await selection()]]; await take_back(); got.append([await g_at(6, 1), await selection()]); await take_back()
        check('G with the pointer in a group ungroups it, and what’s selected stays so: nothing, or another tile', [got, await layout() == was], [[[[[6, 7]], []], [[[4, 5]], [1]]], True])
        got = [[await g_at(6, 4, 6), sorted(await selection())]]; await take_back(); got.append([await g_at(1), await selection()])
        check('…with it among those selected, they’re one group; with the pointer in none and nothing selected, nothing', got, [[[[4, 5, 6, 7]], [4, 6]], [both, []]])
        await gesture('a group dropped inside another: one group', lambda: drag_group(2, 4), lambda _: groups(), [[4, 6, 7, 5]], moves=True); await take_back()
        no_group_in_tray = lambda: pg.evaluate("!collageNow().tray.some(tile => tile.group)")
        await gesture('× on one, not selected, takes just that one to the tray; one left alone is no group', lambda: remove(4), lambda _: awaited(in_tray(), groups(), no_group_in_tray()),
                      [[4, 8, 9], [[6, 7]], True], moves=True, selected=[4]); await take_back()
        await select(4, 1, 2, 3); await press('g'); await press('Escape')
        await gesture('the rest close up, a group still', lambda: remove(2), lambda _: awaited(rows(), groups()), [[[1, 3], [4, 5], [6, 7]], [[1, 3, 4, 5], [6, 7]]], moves=True, selected=[2]); await take_back()
        await gesture('dragged out of a group of five: the rest close up, a group still', lambda: drag_onto(2, 7), lambda _: awaited(rows(), groups()), [[[1, 3], [4, 5], [6, 7, 2]], [[1, 3, 4, 5], [6, 7, 2]]], moves=True); await take_back()
        await gesture('with ⌥, a spacer is left in the group', lambda: press_x(tile(2), 'Alt'), lambda _: groups(), [[1, 0, 3, 4, 5], [6, 7]], moves=True, selected=[2]); await take_back(); await take_back()
        await select(4)
        await gesture('× on one that’s selected takes just that one too', lambda: remove(4), lambda _: awaited(in_tray(), groups(), no_group_in_tray()),
                      [[4, 8, 9], [[6, 7]], True], moves=True, selected=[4]); await take_back()
        arranged = lambda: pg.evaluate("groupsIn(collageNow().tiles).map(tiles => tiles.map(tile => [tileName(tile), Math.round(currentShape(tile, collageNow().settings) * 100)]).join()).sort()")
        was = await arranged(); await press('r'); await settle()
        check('Shuffle keeps each group, its tiles in order, their shapes the same', await arranged(), was); await take_back()
        text = await layout(); await pg.evaluate("restore(JSON.parse(layout()))"); check('saved and opened again, the groups are as they were', [await layout() == text, await groups()], [True, both])
        await begin([[1, 2, 3], [4, 5, 6]], tray=[8], tileShape={'width': 1, 'height': 1}); await pg.evaluate("setViewZoom(0)")   # a grid
        await select(1, 4); await press('g'); await press('Escape')
        await gesture('two in line in different rows are a group too, and stay one above the other as a row changes', lambda: drag_onto(8, 3), lambda _: awaited(groups(), rows()),
                      [[[1, 4]], [[[[1], [4]], [[2, 3, 8], [5, 6]]]]], moves=True); await take_back()
        async def on_line_under(n): box = await tile(n).bounding_box(); return box['x'] + box['width'] / 5, box['y'] + box['height'] + await border_middle()   # (not in the middle: a group's handle can be there)
        async def drop_on_line(): return await with_shift(drag(tile(8), *await on_line_under(2)))
        await gesture('a line stops at a group: one dropped on all of it, with Shift, goes in beside the group, not through it', drop_on_line, lambda _: awaited(groups(), rows()),
                      [[[1, 4]], [[[[1], [4]], [[2, 3], [8], [5, 6]]]]], moves=True); await take_back()
        await select(1, 4, 2)
        async def drop_below(): box = await pg.locator('#collage').bounding_box(); return await drag(tile(1), box['x'] + box['width'] / 2, box['y'] + box['height'] + 30)
        await gesture('a group dragged with another tile stays as it is', drop_below, lambda _: groups(), [[1, 4]], moves=True); await take_back()
        await pg.evaluate("change(dropped(collageNow(), [(tile => ({ ...tile, page: { ...tile.page, width: tile.page.height / 2 } }))(newHtmlTile(collageNow()))], { zone: 'middle', at: tileCalled('./photo 4.jpg').id }))")
        check('one of another shape, put in the place of one in a group, is in it', await groups(), [[1, 0]]); await take_back()
        await select(1); await press('g'); await press_x(tile(2), 'Alt'); await select(5); await pg.locator('#collage .spacer').click(modifiers=['ControlOrMeta']); await press('g')
        both = [await groups()]; await press_x(tile(3), 'Alt'); both.append(await groups())
        check('a spacer in a group stays apart from one left beside it', both, [[[0, 5]], [[0, 5]]]); await take_back()
        await select(1, 3); check('nor is it taken into another group', await pg.is_disabled('#group-tiles'), True)
        heights = lambda: pg.evaluate(f"Object.fromEntries(collageNow().tiles.map(tile => [({NUMBER})(tile), Math.round((tile.sides.bottom - tile.sides.top) * 1000)]))")
        async def resized(together, n, *keys, sharing=()):   # in a grid with these groups, the line under n dragged down with those keys: the tiles made taller or shorter, and the groups then
            await begin([[1, 2, 3], [4, 5, 6], [7, 8, 9]], tileShape={'width': 1, 'height': 1}); await pg.evaluate("setViewZoom(0)")
            for own in together: await select(*own); await press('g')
            await press('Escape'); await select(*sharing); was = await heights()
            for key in keys: await pg.keyboard.down(key)
            await drag_by(*await on_line_under(n), 0, 20)
            for key in keys: await pg.keyboard.up(key)
            now = await heights(); return [sorted(int(number) for number in now if now[number] != was[number]), await groups()]
        check('all of a line dragged leaves a group it goes on into alone, shared with those below it too', [await resized([[1, 4]], 2, 'Shift'), await resized([[1, 4]], 2, 'Shift', sharing=[5, 8])], [[[2, 3, 5, 6], [[1, 4]]], [[2, 3, 5, 6, 8, 9], [[1, 4]]]])
        check('a part of a line: all of a group’s side moves', await resized([[1, 2]], 1), [[1, 2, 4, 5], [[1, 2]]])
        check('a line along a group stretches all of it, not only the tiles on the line', await resized([[4, 7]], 1, 'Shift'), [[1, 2, 3, 4, 5, 6, 7], [[4, 7]]])
        check('the collage’s bottom resizes all of a group on it, and so the rows it’s across', await resized([[4, 7]], 9), [[4, 5, 6, 7, 8, 9], [[4, 7]]])
        async def pull_edge(n, side, dx):   # tile n's own edge dragged that far; how much wider it is, in px, and the groups then
            await begin([[1, 2, 3], [4, 5, 6]], tileShape={'width': 1, 'height': 1}); await pg.evaluate("setViewZoom(0)"); await select(1, 4); await press('g')
            was = await tile(n).bounding_box(); await drag_by(*await on_own_edge(n, side), dx, 0); return [round((await tile(n).bounding_box())['width'] - was['width']), await groups()]
        check('a selected group’s own edge moves all of it; made narrower, the spacer’s left beside it', [await pull_edge(1, 'right', 60), await pull_edge(1, 'right', -60)], [[60, [[1, 4]]], [-60, [[1, 4]]]])
        check('a group only partly in line doesn’t share it, all of it selected or one', [await resized([[1, 4], [7, 8]], 2, 'Shift', sharing=sharing) for sharing in ([5, 7, 8], [5, 8])], [[[2, 3, 5, 6], [[1, 4], [7, 8]]]] * 2)
        check('a group in line shares it only if all of it is selected', [await resized([[7, 8, 9]], 1, 'Shift', sharing=sharing) for sharing in ([7, 8, 9], [7])], [[[1, 2, 3, 7, 8, 9], [[7, 8, 9]]], [[1, 2, 3, 4, 5, 6], [[7, 8, 9]]]])
        check('inside a group, a divider is shared by those selected, as anywhere', [await resized([[1, 4, 7]], 1, sharing=sharing) for sharing in ([], [4, 7])], [[[1, 4], [[1, 4, 7]]], [[1, 4, 7], [[1, 4, 7]]]])
        await pg.evaluate("plan => restore(plan)", now); await press('Escape')

        # ── Select all: ⌘A, where the pointer is ──
        by_place = []
        for place in ('#collage > .tile', '#tray > .tile', '#picker-count'):
            await pg.hover(place); await press('ControlOrMeta+a'); by_place.append(sorted(map(str, await selection())))
        fresh = await pg.evaluate("allThumbnails().filter(thumbnail => thumbnail.checkVisibility() && !thumbnail.matches('.used, .zapped')).map(thumbnail => thumbnail.key)")
        await type_in('#collage-size-w', await pg.input_value('#collage-size-w')); await press('ControlOrMeta+a'); in_box = sorted(await selection()); await shut_menus()
        check('⌘A selects every tile in the collage or the tray, or every photo not in use in the sidebar, by where the pointer is; in a box, its text',
              [by_place, in_box], [[sorted(map(str, await in_collage())), sorted(map(str, await in_tray())), sorted(fresh)], sorted(fresh)])

        # ── Shuffle: Collage ▸ Shuffle, or R ── no target height first (with one, Shuffle's fitting trims the tiles)
        collage_before, tray_before = sorted(await in_collage()), await in_tray(); steps_were = await pg.evaluate("undoSteps()")
        had = await pg.evaluate("[tray.children.length > 0, collageNow().tiles.some(isTrimmedNow)]")   # tiles in the tray, and some trimmed, to begin with
        await set_height('')
        async def shuffled(): return [sorted(await in_collage()), await in_tray(), await pg.evaluate("collageNow().tiles.some(isTrimmedNow)")]
        await gesture('Collage ▸ Shuffle: the collage’s tiles in a new layout, the tray as it was; none trimmed',
                      lambda: collage_menu('shuffle'), lambda _: awaited(had, shuffled()), [[True, True], [collage_before, tray_before, False]], moves=True)
        await press('ControlOrMeta+z')
        steps = await pg.evaluate("undoSteps()")
        await pg.dispatch_event('#collage-size-w', 'keydown', {'key': 'r'}); in_box = await pg.evaluate("undoSteps()") - steps
        await pg.keyboard.press('r'); await settle(); by_key = [await pg.evaluate("undoSteps()"), await in_tray()]
        await press('ControlOrMeta+z')
        check('R shuffles, as Collage ▸ Shuffle does; not while typing in a box', [in_box, by_key], [0, [steps + 1, tray_before]])
        steps = await pg.evaluate("undoSteps()"); before_delete = await layout(); first, second, *others = await in_collage(); was_in_tray = await in_tray()
        await type_in('#collage-size-w', await pg.input_value('#collage-size-w'))   # the keys act on the tiles once one's pressed, not in the box
        await pg.evaluate("setViewZoom(1)")
        await pg.locator('#collage > .tile').nth(0).click(); await pg.locator('#collage > .tile').nth(1).click(modifiers=['ControlOrMeta'])
        await pg.dispatch_event('#collage-size-w', 'keydown', {'key': 'Delete'}); in_box = await pg.evaluate("undoSteps()") - steps
        await press('Delete'); await settle(); once = [sorted(await in_collage()), await in_tray(), await selection()]
        await press('Backspace'); await settle(); twice = [await in_tray(), await pg.evaluate("undoSteps()") - steps]
        await press('ControlOrMeta+z'); await press('ControlOrMeta+z')
        check('Delete or Backspace acts as × on the selection: from the collage to the tray, selected there, then out of it; not while typing in a box; undone',
              [in_box, once, twice, await layout() == before_delete], [0, [sorted(others), [first, second, *was_in_tray], [first, second]], [was_in_tray, 2], True])
        await set_height(1440)
        await collage_menu('shuffle'); fitted_to = (await readout())[2]
        trimmed = await pg.evaluate("""collageNow().tiles.map(tile => [tile.crop, shownCropNow(tile)]).every(([own, shown]) =>   // each tile's own crop, its top kept, little changed
            Math.abs(shown.y - own.y) < 1e-3 && Math.abs((shown.h / own.h) * (own.w / shown.w) - 1) <= 0.06)""")
        while await pg.evaluate("undoSteps()") > steps_were: await press('ControlOrMeta+z')   # the shuffle and the heights set
        check('with a target height, Shuffle fits the collage to it, trimming little and only from the bottom (or sides)', [fitted_to.endswith('✓'), trimmed], [True, True])
        await pg.evaluate("main.scrollTo(0, 0)"); was = await rows(); a, b = was[1][0], was[0][0]
        swapped = [[{a: b, b: a}.get(n, n) for n in row] for row in was]; own_crops = lambda: pg.evaluate("Object.fromEntries(allTiles(collageNow()).map(tile => [tileName(tile), tile.crop]))")
        boxes_before, crops_were = await collage_boxes(), await own_crops()
        async def swapped_in_shape(_): return [await rows() == swapped, await collage_boxes() == boxes_before, await own_crops() == crops_were]
        await gesture('Option-dropped on the middle of another tile: the two swap places, each in the other’s shape; nothing in the collage moves; each keeps its crop',
                      lambda: with_alt(drag_onto(a, b, 'middle')), swapped_in_shape, [True] * 3, moves=True)
        await press('ControlOrMeta+z'); await pg.evaluate("main.scrollTo(0, 0)")
        await gesture('a tile onto the middle of another: a ring round it; then the two swap places', lambda: drag_onto(a, b, 'middle'),
                      lambda seen: awaited(seen, rows()), ['ring', swapped], moves=True)
        await press('ControlOrMeta+z'); await pg.evaluate("main.scrollTo(0, 0)")
        cdp = await pg.context.new_cdp_session(pg)
        async def last_move_unpressed():   # as Chrome on a Mac reports a move made just before letting go
            x, y = await on_own_edge(b, None); await pg.mouse.move(*await on_own_edge(a, None)); await pg.mouse.down(); await pg.mouse.move(x, y, steps=8)
            await cdp.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x + 3, 'y': y, 'buttons': 0}); await pg.mouse.up(); await settle()
        await gesture('…its last move, before the button’s let go, saying no button is down: dropped all the same', last_move_unpressed, lambda _: rows(), swapped, moves=True)

        # ── Copies: ⌘-drag ──
        await tile(top_left).hover(); await pg.keyboard.down('ControlOrMeta')
        await settle(); copy_cursor = await tile(top_left).evaluate("tile => getComputedStyle(tile).cursor"); await pg.keyboard.up('ControlOrMeta')
        check('the copy cursor over a tile while ⌘ is held', copy_cursor, 'copy')
        await pg.evaluate("setViewZoom(1), main.scrollTo(0, 0)"); first_n, second_n = (await rows())[0][:2]   # the first two in the top row
        crop_set = {'x': 0.1, 'y': 0.2, 'w': 0.5, 'h': 0.5}
        was = await tile(first_n).evaluate("({ tile }, crop) => { setTile(tile, showingAll(crop)); return tile.crop }", crop_set)
        async def copies(_):
            found = await pg.evaluate(f"collageNow().tiles.filter(tile => tile.photo?.key === './photo {first_n}.jpg').map(tile => JSON.stringify([tile.crop, entryOf(tile, collageNow().settings)]))")
            return [len(found), len(set(found)), json.loads(found[0])[0] == crop_set]
        await gesture('a tile ⌘-dragged beside another: a copy there, with its crop, the tile left where it was',
                      lambda: copy_drag(drag_onto(first_n, second_n)), copies, [2, 1, True], moves=True)
        await press('ControlOrMeta+z')
        await tile(first_n).evaluate("({ tile }, crop) => setTile(tile, showingAll(crop))", was)

        # ── Selection: in the collage as in the tray, dragged, and × on it; one in the whole app; Esc, an edge or empty space clears it ──
        await pg.evaluate("setViewZoom(1), main.scrollTo(0, 0)"); top_row = (await rows())[0]; p, q, r = top_row[:3]   # (full width: in view whole, the tiles are so small that a × covers a middle)
        await tile(p).click(); clicked = await selection()
        await tile(q).click(modifiers=['ControlOrMeta']); both = await selection()
        await tile(p).click(modifiers=['ControlOrMeta']); one_left = await selection()
        await press('Escape')
        check('a click selects a collage tile; ⌘-click adds another, and takes one out', [clicked, both, one_left], [[p], [p, q], [q]])
        await tile(p).click(); await tile(q).click(modifiers=['ControlOrMeta'])
        async def top_two(_): return (await rows())[:2]
        await gesture('two selected, one dragged below a third (left alone in its row): both go below it, side by side',
                      lambda: drag_onto(p, r, 'bottom'), top_two, [[r], [p, q]], moves=True)
        await press('ControlOrMeta+z')
        await tile(p).click(); await tile(q).click(modifiers=['ControlOrMeta'])
        async def front_two(_): return (await in_tray())[:2]
        await gesture('× on a selected collage tile: the selection to the tray, selected there', lambda: remove(q), front_two, [p, q], moves=True, selected=[p, q])
        async def out_of_tray(_): return [n for n in (p, q) if n in await in_tray()]
        await gesture('…× again takes both out, their thumbnails selected in the picker', lambda: remove(q), out_of_tray, [], moves=True, selected=keys(p, q))
        await press('ControlOrMeta+z'); await press('ControlOrMeta+z')
        await tile(p).click(); await tile(q).click(modifiers=['ControlOrMeta']); await remove(q)
        await thumbnail(p).click(); only_photo = await selection(); await press('ControlOrMeta+z')
        check('one selection: tiles × to the tray, selected there, then a click on a thumbnail: only it selected', only_photo, keys(p))
        await tile(p).click(); await resize_row(0, 20); edge_pressed = await selection(); await press('ControlOrMeta+z')
        main_box = await pg.locator('main').bounding_box(); mid_y = (await tile(p).bounding_box())['y'] + 20
        await tile(p).click(); await pg.mouse.click(main_box['x'] + main_box['width'] - 5, mid_y); on_scrollbar = await selection()
        await pg.mouse.click(main_box['x'] + 8, mid_y); on_space = await selection()
        await tile(p).click(); await press('Escape')
        check('kept as an edge is dragged; cleared by a press on the empty space beside the collage, and Esc; kept by a press on the collage’s scrollbar',
              [edge_pressed, on_scrollbar, on_space, await selection()], [[p], [p], [], []])

        # ── Undo goes back through things in the order they were done, whatever was left unfinished ──
        async def back_in_order(*actions):   # how many steps the actions made, and whether ⌘Z goes back through the layouts between them
            been, back, steps = [await layout()], [], await pg.evaluate("undoSteps()")
            for action in actions:
                await action(); await settle()
                if (now := await layout()) != been[-1]: been.append(now)
            made = await pg.evaluate("undoSteps()") - steps
            for _ in range(made): await press('ControlOrMeta+z'); back.append(await layout())
            return [made, back == been[-2::-1]]
        async def border_there_and_back():
            x, y = await pg.evaluate("(() => { const slider = $('collage-border'), r = slider.getBoundingClientRect(); return [r.x + r.height / 2 + (r.width - r.height) * slider.value / slider.max, r.y + r.height / 2] })()")
            await pg.mouse.move(x, y); await pg.mouse.down(); await pg.mouse.move(x + 30, y, steps=3); await pg.mouse.move(x, y, steps=3); await pg.mouse.up()
        async def corners_by_key(): await pg.focus('#corner-radius'); await pg.keyboard.press('ArrowRight')
        async def shuffle(): await pg.evaluate("$('shuffle').click()")
        async def zoom_p(): was = await layout(); await pg.mouse.wheel(0, -100); await pg.wait_for_function("was => layout() !== was", arg=was)
        async def more_border(): await pg.evaluate("adjust({ collageBorder: collageNow().settings.collageBorder + 0.002 }), collageHistory.keep()")
        async def key_mid_drag(key):
            x, y = await row_edge(0); await pg.mouse.move(x, y); await pg.mouse.down(); await pg.mouse.move(x, y + 10, steps=2)
            await press(key); await settle(); await pg.mouse.move(x, y + 20, steps=2); await pg.mouse.up()
        was = await layout(); await shuffle(); await settle(); shuffled = await layout(); await press('ControlOrMeta+z')
        await press('ControlOrMeta+y'); await settle(); redone = await layout() == shuffled; await press('ControlOrMeta+z')
        check('Ctrl+Y (⌘Y) redoes, as ⇧⌘Z does', [redone, await layout() == was], [True, True])
        await more_border(); slider = await back_in_order(border_there_and_back, shuffle, corners_by_key)
        await tile(p).hover(); await pg.keyboard.down('Space'); zoom = await back_in_order(zoom_p, more_border, zoom_p); await pg.keyboard.up('Space')
        check('undo in order: a slider dragged and put back, Shuffle, another slider; a tile zoomed, the border changed, zoomed on at once; R or ⌘Z while an edge is dragged: they do nothing',
              [slider, zoom, await back_in_order(more_border, lambda: key_mid_drag('r'), more_border, lambda: key_mid_drag('ControlOrMeta+z'))], [[2, True], [3, True], [4, True]])

    group_checks = {'files': files_checks, 'picker': picker_checks, 'layout': layout_checks, 'pointer': pointer_checks,
                    'crop': crop_checks, 'sizes': sizes_checks, 'tray': tray_checks, 'actions': actions_checks}
    if group != 'files': await pg.click('#first-open'); await loaded(); await new_collage()   # (it checks the opening itself)
    await group_checks[group]()
    check('no page errors', errors, [])
    await browser.close()

def changed_under(file, heading):
    """The headings the lines changed since the last commit are under, as `heading` (a pattern) finds them; '' for those above the first."""
    diff = subprocess.run(['git', '-C', ROOT, 'diff', '-U0', 'HEAD', '--', file], capture_output=True, text=True, check=True).stdout
    changed = {line for start, count in re.findall(r'^@@ .*? \+(\d+)(?:,(\d+))? @@', diff, re.M) for line in range(int(start), int(start) + max(int(count or 1), 1))}
    under, found, headings = '', set(), set()
    with open(os.path.join(ROOT, file)) as f:
        for number, line in enumerate(f, 1):
            if match := re.match(heading, line): under = match[1]; headings.add(under)
            if number in changed: found.add(under)
    return found, headings

def changed_groups():
    """The groups that cover what's changed: in the app, by its headings; in this file, a group's own checks, or every group for the rest."""
    found, headings = changed_under('photozero-collage.html', r'(?:\s*(?:/\*|//|<!--) ── (?=.*──)|(?=<body>|<script id=))(.+?)(?: ──|$)')
    if gone := {name for names in COVERS.values() for name in names} - headings: sys.exit(f'COVERS names headings the app no longer has: {sorted(gone)}')
    found.discard('')   # the top comment, with its date
    in_tests, _ = changed_under('tests/test_collage.py', r' *(?:async )?def (\w+?)(?:_checks)?\(')
    covered = lambda name: [group for group, names in COVERS.items() if name in names] or list(COVERS)
    groups = {group for name in found for group in covered(name)} | {group for name in in_tests for group in ([name] if name in COVERS else COVERS)}
    print('Changed:', ', '.join(sorted(found) + ['the tests'] * bool(in_tests)) or 'nothing', '→', ', '.join(group for group in COVERS if group in groups) or 'nothing to run')
    return [group for group in COVERS if group in groups]

async def main(groups):
    turns = asyncio.Semaphore(AT_ONCE)
    async def take_turn(p, group):
        async with turns:
            began = time.time()
            try: await run_group(p, group)
            except Exception as e: failed.append(f'{group} crashed: {type(e).__name__}: {str(e).splitlines()[0]}'); traceback.print_exc()
            print(f'{group}: {round(time.time() - began)} s')
    async with async_playwright() as p: await asyncio.gather(*[take_turn(p, group) for group in groups])

# Every run logged in tests/runs.log (not in git): when, how many passed, how long, on which commit, the groups if not all, and the
# checks that failed (a crash too). Under a failure, Claude adds its cause: a real bug, a test out of date, or flaky.
def log(groups):
    commit = subprocess.run(['git', '-C', ROOT, 'describe', '--always', '--dirty= + changes'], capture_output=True, text=True).stdout.strip()
    with open(os.path.join(ROOT, 'tests', 'runs.log'), 'a') as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M')}  {sum(ok)}/{len(ok)} passed  {round(time.time() - START)} s  {commit}{'' if len(groups) == len(COVERS) else '  ' + ', '.join(groups)}\n")
        f.writelines(f'  FAIL {name}\n' for name in failed)

arguments = sys.argv[1:]
if unknown := set(arguments) - {'changed', *COVERS}: sys.exit(f'No such group: {", ".join(sorted(unknown))}. There are: {", ".join(COVERS)}, or changed')
groups = changed_groups() if 'changed' in arguments else [group for group in COVERS if group in arguments] or list(COVERS)
if groups:
    asyncio.run(main(groups)); log(groups)
    print(f'{sum(ok)}/{len(ok)} passed, {round(time.time() - START)} s'); sys.exit(1 if failed else 0)
