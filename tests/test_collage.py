"""End-to-end tests for photozero-collage.html.

Serves the page on localhost, replaces the folder picker with a folder in the browser's private file system (OPFS)
holding ten generated JPEGs of different shapes (each shows its number) and a subfolder with one more, and drives it
with headless Chromium.

    pip install playwright && playwright install chromium
    python tests/test_collage.py
"""
import asyncio, functools, http.server, inspect, json, os, socketserver, subprocess, sys, threading, time
from playwright.async_api import async_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a): pass
server = socketserver.TCPServer(('localhost', 0), functools.partial(Quiet, directory=ROOT))
URL = f'http://localhost:{server.server_address[1]}/photozero-collage.html'
threading.Thread(target=server.serve_forever, daemon=True).start()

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
    const f = await (await dir.getFileHandle(`photo ${i+1}.jpg`,{create:true})).createWritable();
    await f.write(await c.convertToBlob({type:'image/jpeg'})); await f.close();
  }
  await (await (await dir.getFileHandle('IMG_1.HEIC',{create:true})).createWritable()).close();   // a format Chrome can't show
  const party = await (await (await dir.getDirectoryHandle('party',{create:true})).getFileHandle('photo 21.jpg',{create:true})).createWritable();
  await party.write(await (await dir.getFileHandle('photo 1.jpg')).getFile()); await party.close();   // a subfolder, with a copy of photo 1
  for (const [name, text] of [['Notes.pz.json', '{}'], ['Album.pz.json', '{"schema": "pz-album"}'], ['Broken.pz.json', '{']]) {
    const f = await (await dir.getFileHandle(name,{create:true})).createWritable(); await f.write(text); await f.close();   // not collages: never listed
  }
  window.showDirectoryPicker = async () => dir;
  window.confirm = m => (window.asked = m, true);
  document.head.insertAdjacentHTML('beforeend', '<style>::view-transition-group(*), ::view-transition-old(*), ::view-transition-new(*) { animation-duration: 1ms !important; }</style>');
  const startViewTransition = document.startViewTransition.bind(document);   // slides counted
  window.slides = 0; document.startViewTransition = change => (slides++, startViewTransition(change));
}"""

ok, failed, START = [], [], time.time()
def check(name, got, want):
    ok.append(got == want)
    if got != want: failed.append(name)
    print(('PASS ' if got == want else 'FAIL ') + name, '' if got == want else f'got {got!r} want {want!r}')

NUMBER = "tile => parseInt(tileName(tile).slice(8))"   # "./photo 5.jpg" → 5 (a stand-in: "…5.jpg (missing)")


async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(ignore_default_args=['--hide-scrollbars'])   # real scrollbars, as with a mouse
        pg = await browser.new_page(viewport={'width': 1200, 'height': 900}, accept_downloads=True)
        errors = []; pg.on('pageerror', lambda e: errors.append(str(e)))

        # Photos by number, as in the code: a tile in the collage or tray, a thumbnail in the picker
        tile_named = lambda name: pg.locator(f'.tile[data-name="{name}"]:not(#ghost)')   # not a drag's ghost of it
        tile = lambda n: tile_named(f'./photo {n}.jpg')
        thumbnail = lambda n: pg.locator(f'.thumbnail[data-name="./photo {n}.jpg"]')
        rows = lambda: pg.evaluate(f"""(() => {{ const items = row => [...row.children].map(item => item.matches('.stack')
            ? [...item.children].map(items) : ({NUMBER})(item)); return [...collage.children].map(items) }})()""")   # a stack: its rows
        in_tray = lambda: pg.evaluate(f"[...tray.children].map({NUMBER})")
        # The one selection: thumbnails by key, photo tiles by number, HTML tiles by name
        SELECTION = f"selected().map(el => el.matches('.thumbnail') ? el.key : el.photoTile ? ({NUMBER})(el) : tileName(el))"
        selection = lambda: pg.evaluate(SELECTION)
        used = lambda: pg.evaluate("[...picks.querySelectorAll('.thumbnail')].map(thumbnail => thumbnail.matches('.used') ? 'u' : '-').join('')")
        shown_crop = lambda n: tile(n).evaluate("tile => shownCrop(tile)")
        aspect = lambda n: tile(n).evaluate("tile => aspect(tile)")
        own_crop = lambda n: tile(n).evaluate("tile => !tile.resized")
        layout = lambda: pg.evaluate("layout()")
        unsaved = lambda: pg.evaluate("unsaved()")
        collage_name = lambda: pg.evaluate("[$('readout').children[1].textContent, document.title]")   # the collage's name: above it, in the tab
        async def file_menu(item): await pg.click('#file-btn'); await pg.click(f'#{item}')   # an item of the File menu chosen
        async def loaded(): await pg.wait_for_function("!$('file-btn').disabled")   # the collage chosen loaded (busy grays File meanwhile)
        async def collage_menu(item):   # an item of the Collage menu chosen, its slide ended
            await pg.click('#collage-btn'); await pg.click(f'#{item}'); await pg.wait_for_function("!document.activeViewTransition")
        async def open_collages_dialog(): await file_menu('open-collage'); await pg.wait_for_selector('#collage-dialog[open]')
        async def open_collage(file):   # chosen in the collages dialog (open already)
            await pg.click(f'#collage-dialog button[value="{file}"]'); await pg.wait_for_function("$('readout').dataset.said === 'Collage as saved'")
        async def save_as(name):   # Save as…, the name typed, Enter
            await file_menu('save-as'); await pg.fill('#new-name', name); await pg.press('#new-name', 'Enter')
            await pg.wait_for_function("name => $('readout').children[1]?.textContent === name", arg=name)
        border_share = lambda: pg.evaluate("+(parseFloat(getComputedStyle(collage.firstChild).columnGap) / collage.offsetWidth).toFixed(3)")
        # The drop marker: 'tray' or 'main' lit up, 'ring', or a bar 'across' or 'down' (its length)
        marker = lambda: pg.evaluate("""(() => { const dropArea = document.querySelector('[data-drop]'), marker = $('marker');
            if (dropArea) return dropArea.id; if (marker.hidden) return ''; if (marker.matches('.ring')) return 'ring';
            const r = marker.getBoundingClientRect(); return r.width > r.height ? `across ${Math.round(r.width)}` : `down ${Math.round(r.height)}` })()""")
        NOTHING_SHOWN = "!document.querySelector('#ghost, #badge, .dragging, [data-drop]') && $('marker').hidden"
        nothing_shown = lambda: pg.evaluate(NOTHING_SHOWN)
        # Every row, at any depth: everything in it one height, from its left edge to its right
        ALIGNED = """[...collage.querySelectorAll('.row')].every(row => { const r = row.getBoundingClientRect(), boxes = [...row.children].map(el => el.getBoundingClientRect());
            return boxes.every(b => Math.abs(b.top - r.top) < 1 && Math.abs(b.bottom - r.bottom) < 1) && Math.abs(boxes[0].left - r.left) < 1 && Math.abs(boxes.at(-1).right - r.right) < 1 })"""
        aligned = lambda: pg.evaluate(ALIGNED)
        # What the gesture rules look at, in one call
        rule_state = lambda: pg.evaluate(f"""({{ layout: layout(), undos: undos.length, slides, nothingShown: ({NOTHING_SHOWN}), aligned: ({ALIGNED}),
            selection: {SELECTION}, tileSelected: !!document.querySelector('.tile.selected') }})""")

        async def settle():   # after a slide (view transitions made near-instant in SETUP, but one may wait on its new images) or a resize; other changes are instant
            await pg.wait_for_timeout(60); await pg.wait_for_function("!document.activeViewTransition")
        async def press(key):   # undo and redo may slide
            await pg.keyboard.press(key)
            if key.lower().endswith('z'): await settle()
        async def awaited(*values): return [await value if inspect.isawaitable(value) else value for value in values]
        async def gesture(name, action, result, want, moves, selected=()):
            """Do `action` (one gesture: a drag, a ×, a menu item, Apply…) and check `result(what action returned)` against
            `want`, together with the rules every gesture keeps: nothing left on screen from it (ghost, badge, marker, dimmed
            tile, lit area); every row filled, everything in it one height; only `selected` selected; it slides only if it
            `moves` tiles; then one ⌘Z gives back exactly the layout before and ⇧⌘Z the one after, each sliding as it did,
            no tile selected; or, if it changed nothing, nothing to undo. It ends redone, scrolled and selected as after the gesture. A broken
            rule shows by name in what the check got."""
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
                view = await pg.evaluate("window.keptSelection = selected(), [main.scrollTop, tray.scrollLeft]")
                await pg.keyboard.press('ControlOrMeta+z')   # (an instant change is undone at once; a slide takes a moment)
                if moves: await settle()
                back = await rule_state()
                await pg.keyboard.press('ControlOrMeta+Shift+z')
                if moves: await settle()
                again = await rule_state()
                await pg.evaluate("""([top, left]) => { main.scrollTop = top; tray.scrollLeft = left;   // each may scroll to what it changed,
                    keptSelection.forEach(el => el.classList.add('selected')); update() }""", view)   # and leaves tiles unselected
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
        async def drag_onto(n, onto, side='right', **kw):   # photo n onto photo `onto`: on its own edge on that side, or its middle
            box = await tile(onto).bounding_box(); x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
            x = {'left': box['x'] + at_own_edge, 'right': box['x'] + box['width'] - at_own_edge}.get(side, x)
            y = {'top': box['y'] + at_own_edge, 'bottom': box['y'] + box['height'] - at_own_edge}.get(side, y)
            return await drag(tile(n), x, y, **kw)
        async def to_tray(source, **kw):
            box = await pg.locator('#tray').bounding_box()
            return await drag(source, box['x'] + box['width'] / 2, box['y'] + box['height'] / 2, **kw)
        async def copy_drag(step):   # `step` (a drag) with ⌘/Ctrl held
            await pg.keyboard.down('ControlOrMeta'); seen = await step; await pg.keyboard.up('ControlOrMeta'); return seen
        async def remove(n): await tile(n).hover(); await tile(n).locator('.x-btn').click(); await settle()
        async def drag_by(x, y, dx, dy):   # press at (x, y), move by (dx, dy), let go
            await pg.mouse.move(x, y); await pg.mouse.down(); await pg.mouse.move(x + dx, y + dy, steps=5); await pg.mouse.up()
        async def row_edge(i):   # a point on the edge under row i: the middle of the border
            box = await pg.locator('.row').nth(i).bounding_box()
            return box['x'] + 200, box['y'] + box['height'] + await border_middle()
        async def resize_row(i, dy): await drag_by(*await row_edge(i), 0, dy)
        same_box = lambda a, b: all(round(a[k]) == round(b[k]) for k in a)   # two bounding boxes, to the pixel
        async def pan(n, dx, dy):
            box = await tile(n).bounding_box()
            await pg.keyboard.down('Alt'); await drag_by(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2, dx, dy); await pg.keyboard.up('Alt')
        keys = lambda *numbers: [f'./photo {n}.jpg' for n in numbers]

        # ── First screen, Reading a folder ──
        await pg.goto(URL); await pg.evaluate(SETUP)
        # Points by the app's own sizes, px in from a tile's edge: on the row's edge, on the tile's own edge, in its middle
        outer_edge, own_edge, scroll_band = await pg.evaluate("[outerEdge, ownEdge, scrollBand]")
        at_line, at_own_edge, at_middle = outer_edge / 2, outer_edge + 2, outer_edge + own_edge + 6
        border_middle = lambda: pg.evaluate("borderPx() / 2")   # px out from a tile's edge: the middle of the border
        shown = lambda: pg.evaluate("['#start', 'header', '#picker', '#tray'].map(sel => document.querySelector(sel).checkVisibility())")
        first = await shown()
        intro_tiles = await pg.evaluate("introTiles().map(entry => entry.htmlTile)")   # the collage intro's, in order
        await pg.click('#start-open'); await pg.wait_for_function("!$('tools').disabled")
        check('the first screen alone (no toolbar) until a folder is chosen; then the toolbar, picker and tray',
              [first, await shown()], [[True, False, False, False], [False, True, True, True]])
        check('no collages saved in it: no dialog, the collage intro, Untitled, just its tiles, the tray empty; the picker has the 10 photos',
              [await pg.is_visible('#collage-dialog'), await collage_name(), await pg.evaluate("collageTiles().map(tileName)"), await in_tray(), await unsaved(),
               await pg.locator('.thumbnail').count()],
              [False, ['Untitled', 'Untitled – trip'], intro_tiles, [], False, 10])
        folders = lambda: pg.evaluate("[...document.querySelectorAll('.folder')].map(folder => [folder.textContent, folder.matches('.open')])")
        check('the folder’s own photos, open; its subfolder folded; HEIC left out and counted on its folder’s line, no notice',
              [await folders(), await pg.is_visible('#notice')], [[['trip · 1 HEIC not shown', True], ['trip/party', False]], False])
        await collage_menu('clear-collage')   # cleared, as the intro's last step says
        await pg.locator('#collage-border').fill(str(round(await pg.evaluate("collageDefaults.collageBorder") * 1000)))   # a new collage's border (not the intro's), which the checks are measured with
        await press('Escape')
        await pg.wait_for_function("[...picks.querySelectorAll('.thumbnail')].every(thumbnail => thumbnail.firstChild.width > 0)")   # thumbnails drawn

        # ── Picker ──
        async def out_and_back():
            box = await thumbnail(3).bounding_box(); await pg.mouse.move(box['x'] + 20, box['y'] + 20); await pg.mouse.down()
            await pg.mouse.move(box['x'] - 200, box['y'] + 20, steps=5); seen = await pg.evaluate("[!!$('ghost'), !$('badge')]")
            await pg.mouse.move(box['x'] + 20, box['y'] + 20, steps=5); await pg.mouse.up()
            return seen
        await gesture('one thumbnail dragged out and back: a ghost follows it, no count; let go on the picker, nothing dropped',
                      out_and_back, lambda seen: awaited(seen, rows()), [[True, True], []], moves=False, selected=keys(3))
        await thumbnail(1).click(); await thumbnail(10).click(modifiers=['Shift']); ranged = await pg.text_content('#picker-count')
        await thumbnail(10).click(modifiers=['ControlOrMeta']); out = await pg.text_content('#picker-count'); await thumbnail(10).click(modifiers=['ControlOrMeta'])
        check('Shift-click selects a range; ⌘-click takes one out, and puts it back', [ranged, out, await pg.text_content('#picker-count')],
              ['10 photos · 10 selected', '10 photos · 9 selected', '10 photos · 10 selected'])
        box = await pg.locator('main').bounding_box(); middle = (box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
        drag_limit = await pg.evaluate("dragLimit"); await pg.evaluate("dragLimit = 3")
        await gesture('more than the limit: the badge says so, the “denied” cursor; nothing is dropped',
                      lambda: drag(thumbnail(1), *middle, during=lambda: pg.evaluate("[$('badge').textContent, document.body.matches('.cant-drop')]")),
                      lambda seen: awaited(seen, rows()), [['10 photos – select 3 or fewer', True], []], moves=False, selected=keys(*range(1, 11)))
        await pg.evaluate("limit => dragLimit = limit", drag_limit)
        async def all_placed(_): return [sorted(sum(await rows(), [])), await used()]
        await gesture('the selection dragged in: all 10 in rows, marked used in the picker', lambda: drag(thumbnail(1), *middle),
                      all_placed, [list(range(1, 11)), 'u' * 10], moves=True)
        shown_thumbnails = lambda: pg.evaluate("[...picks.querySelectorAll('.thumbnail')].filter(thumbnail => thumbnail.checkVisibility()).length")
        hidden_used = [await shown_thumbnails(), await pg.text_content('#picker-count')]; await pg.click('#show-used')
        check('Show used (off to start): none shown, the count says how many are used; on: all 10 shown',
              [*hidden_used, await shown_thumbnails()], [0, '10 photos · 10 used', 10])
        columns = lambda: pg.evaluate("getComputedStyle(picks).gridTemplateColumns.split(' ').map(parseFloat)")
        async def divider_by(dx, shift=False):
            box = await pg.locator('#divider').bounding_box()
            if shift: await pg.keyboard.down('Shift')
            await drag_by(box['x'] + box['width'] / 2, box['y'] + 200, dx, 0)
            if shift: await pg.keyboard.up('Shift')
            return await columns()
        start = await columns(); wide = await divider_by(-200); small = await divider_by(200, shift=True); fewer = await divider_by(60)
        box = await pg.locator('#divider').bounding_box(); await pg.mouse.move(box['x'] + box['width'] / 2, box['y'] + 200); await pg.mouse.down()
        await pg.mouse.move(box['x'] - 20, box['y'] + 200, steps=3); await pg.keyboard.down('Shift')
        await pg.mouse.move(box['x'] - 120, box['y'] + 200, steps=5); await pg.mouse.up(); await pg.keyboard.up('Shift')
        mid = await columns()
        picker_state = lambda: pg.evaluate("[$('picker').offsetWidth, picks.checkVisibility(), collage.offsetWidth, localStorage.sizes.includes('--picker: 0px')]")
        strip = await pg.evaluate("parseFloat(getComputedStyle(document.body).getPropertyValue('--strip'))")
        was = await picker_state(); await pg.locator('#divider').dblclick(); hidden = await picker_state()
        await pg.locator('#divider').dblclick(); back = [await columns() == mid, (await picker_state())[0] == was[0]]
        await divider_by(400); shut = (await picker_state())[:2]
        box = await pg.locator('#divider').bounding_box(); await drag_by(box['x'] + box['width'] / 2, box['y'] + 200, -200, 0)
        out = (await picker_state())[1]
        await pg.evaluate("document.body.style.cssText = localStorage.sizes = ''")   # as it opens, for the checks below
        on_a_line = len(start)
        check('the divider: dragged wider, one more thumbnail on a line; Shift-dragged back, still as many, smaller; then narrower, one fewer again; '
              'Shift pressed during a drag: as many on a line, bigger; double-click: hidden, a strip, the collage wider, kept so; '
              'double-click again: back as it was; dragged far right: hidden; the strip dragged out: shown',
              [len(wide), len(small), small[0] < wide[0], len(fewer), len(mid), mid[0] > fewer[0] + 30,
               hidden[0] == strip, hidden[1], hidden[2] > was[2], hidden[3], back, shut, out],
              [on_a_line + 1, on_a_line + 1, True, on_a_line, on_a_line, True, True, False, True, True, [True, True], [strip, False], True])

        # ── The collage's width, and the same layout at any window width ──
        proportions = lambda: pg.evaluate("(box => [+(parseFloat(getComputedStyle(collage).paddingTop) / box.width).toFixed(4), box.height / box.width])(collage.getBoundingClientRect())")
        at_first = await proportions(); widths = []
        beside_space = 1200 - await pg.evaluate("space.clientWidth")   # the window's width not in the space: the picker, main's padding, its scrollbar
        for space in (1050, 1600):   # within each part of the rule
            await pg.set_viewport_size({'width': beside_space + space, 'height': 900}); await settle()
            widths.append(await pg.evaluate("[collage.offsetWidth, +(collage.getBoundingClientRect().width / space.clientWidth).toFixed(3)]"))
        await pg.set_viewport_size({'width': 640, 'height': 900}); await settle(); narrow = await proportions()
        await pg.set_viewport_size({'width': 1200, 'height': 900}); await settle()
        check('collage width: 1000 px while the space is 1000–1111 px, then 90% of it; a narrow window: the same border share and proportions',
              [widths[0][0], widths[1][1], narrow[0] == at_first[0], abs(narrow[1] - at_first[1]) < 0.003], [1000, 0.9, True, True])

        # ── Dragging ──
        tall = round((await tile(5).bounding_box())['height'])
        async def after_5(seen): row = next(row for row in await rows() if 5 in row); return [*seen, row[row.index(5) + 1]]
        await gesture('beside 5: a bar as tall as 5, a ghost following; then 1 is right after 5',
                      lambda: drag_onto(1, 5, during=lambda: asyncio.gather(marker(), pg.evaluate("!!$('ghost')"))), after_5, [f'down {tall}', True, 1], moves=True)
        box = await tile(2).bounding_box(); wide = round((await pg.locator('#collage > .row').first.bounding_box())['width'])
        async def under_2(seen): before = await rows(); i = next(i for i, row in enumerate(before) if 2 in row); return [seen, before[i + 1]]
        await gesture('the very bottom of 2: a bar across the collage; then 4 alone in a new row there',
                      lambda: drag(tile(4), box['x'] + box['width'] / 2, box['y'] + box['height'] - at_line), under_2, [f'across {wide}', [4]], moves=True)

        # ── Stacks: 4 dropped under 2 makes them a stack, and the rest of the row spans its two rows ──
        plain = await layout(); box = await tile(2).bounding_box()
        async def stacked(seen): return [seen, any([[2], [4]] in row for row in await rows())]
        await gesture('on the bottom edge of 2 (its own): a bar as wide as 2; then 2 and 4 stacked; the row’s tiles as tall as the stack',
                      lambda: drag(tile(4), box['x'] + box['width'] / 2, box['y'] + box['height'] - at_own_edge), stacked, [f'across {round(box["width"])}', True], moves=True)
        box = await tile(4).bounding_box(); tall = round((await pg.locator('#collage > .row:has(> .stack)').bounding_box())['height'])
        async def beside_stack(seen): row = next(row for row in await rows() if [[2], [4]] in row); return [seen, row[row.index([[2], [4]]) + 1]]
        await gesture('the right edge of 4 (the stack’s edge): a bar the whole row’s height; then 5 right after the stack, as tall',
                      lambda: drag(tile(5), box['x'] + box['width'] - 3, box['y'] + box['height'] / 2), beside_stack, [f'down {tall}', 5], moves=True)
        b2, b4, b5 = [await tile(n).bounding_box() for n in (2, 4, 5)]
        async def stack_resized(_):
            a2, a4, a5 = [await tile(n).bounding_box() for n in (2, 4, 5)]
            return [round(a2['height'] - b2['height']), round(b4['height'] - a4['height']), same_box(a5, b5)]
        await gesture('the edge between 2 and 4, in the stack, dragged 30 px down: 2 that much taller, 4 shorter; 5 beside them as it was',
                      lambda: drag_by(b2['x'] + b2['width'] / 2, (b2['y'] + b2['height'] + b4['y']) / 2, 0, 30), stack_resized, [30, 30, True], moves=False)
        for _ in range(3): await press('ControlOrMeta+z')   # back to the plain rows
        await pg.evaluate("collage.children[1].scrollIntoView({ block: 'center' })"); await settle(); top = await rows(); n = top[0][-1]; box = await tile(n).bounding_box()
        x, y = box['x'] + box['width'] / 2, box['y'] + box['height']
        await pg.mouse.move(x, y - at_own_edge); photo_edge = await marker(); await pg.mouse.move(x, y + await border_middle()); row_edge_lit = await marker()
        below = await pg.locator('#collage > .row').nth(1).bounding_box()
        await drag_by(x, y - at_own_edge, 0, below['y'] + below['height'] + 2 - y + at_own_edge); await settle(); spanned = await rows()
        # Stacks in stacks: 5 beside 4 in 3's stack, then 1 on the top of 5; the row under 1 (two stacks in) resized
        await drag_onto(5, 4); await drag_onto(1, 5, 'top'); nested = (await rows())[0]
        box1 = await tile(1).bounding_box(); await drag_by(box1['x'] + box1['width'] / 2, box1['y'] + box1['height'] + 1, 0, 20)
        grew = round((await tile(1).bounding_box())['height'] - box1['height']); lined_up = await aligned()
        async def two_stacks(_): return [nested, grew, lined_up, (await rows())[0]]
        await gesture('stacks in stacks: 1 on the top of 5 in a stack’s row stacks with just 5; the row under 1 resizes, all still lined up; '
                      '6 under the spanning photo: two stacks side by side', lambda: drag_onto(6, n, 'bottom'), two_stacks,
                      [[[[2], [4, [[1], [5]]]], n], 20, True, [[[2], [4, [[1], [5]]]], [[n], [6]]]], moves=True)
        for _ in range(4): await press('ControlOrMeta+z')
        tall = await tile(n).bounding_box(); above = await pg.locator('#collage .stack > .row').first.bounding_box()
        async def unspanned(_): await settle(); await pg.evaluate("main.scrollTo(0, 0)"); return [photo_edge, row_edge_lit, spanned[0], await layout() == plain]
        await gesture('hover: on the bottom edge of the last tile of a row, its own edge lit; on the border, the whole row’s; '
                      'its edge dragged to the next row’s edge: it spans both; back up to the edge between them: the plain rows again',
                      lambda: drag_by(x, tall['y'] + tall['height'] - at_own_edge, 0, above['y'] + above['height'] + 2 - (tall['y'] + tall['height'] - at_own_edge)), unspanned,
                      [f'across {round(box["width"])}', f'across {wide}', [[top[0][:-1], top[1]], n], True], moves=True)
        i = next(i for i in range(1, len(top)) if len(top[i]) > 1); m = top[i][-1]   # the last photo of a row of two or more
        await pg.evaluate(f"collage.children[{i - 1}].scrollIntoView(); main.scrollBy(0, -60)"); await settle()
        box = await tile(m).bounding_box(); x, y = box['x'] + box['width'] / 2, box['y'] + at_own_edge
        await pg.mouse.move(x, y); photo_edge = await marker(); above = await pg.locator('#collage > .row').nth(i - 1).bounding_box()
        await drag_by(x, y, 0, above['y'] - 2 - y); await settle(); spanned = await rows()
        tall = await tile(m).bounding_box(); below = await pg.locator('#collage .stack > .row').last.bounding_box()
        async def unspanned_up(_): await settle(); await pg.evaluate("main.scrollTo(0, 0)"); return [photo_edge, spanned[i - 1], await layout() == plain]
        await gesture('its top edge too: on the top edge of the last tile of a row, lit; dragged to the top of the row above: '
                      'it spans both; back down to the edge between them: the plain rows again',
                      lambda: drag_by(x, tall['y'] + at_own_edge, 0, below['y'] - 2 - (tall['y'] + at_own_edge)), unspanned_up,
                      [f'across {round(box["width"])}', [[top[i - 1], top[i][:-1]], m], True], moves=True)

        # ── Spanning in all four directions, from any depth: a tile's own left or right edge spans columns ──
        async def arrange(spec):   # the collage as rows of these photos (a list in a row: a stack of rows), as rows() gives it
            await pg.evaluate("""spec => { const c = n => collageTiles().find(tile => tile.photoTile === `./photo ${n}.jpg`);
                const plan = rows => rows.map(row => row.map(item => Array.isArray(item) ? { stack: plan(item) } : entry(c(item))));
                restore({ ...JSON.parse(layout()), rows: plan(spec) }); }""", spec)
        async def span(n, side, to_n, to_side):   # photo n's own edge to photo to_n's edge
            box, to = await tile(n).bounding_box(), await tile(to_n).bounding_box()
            x, y = {'left': box['x'] + at_own_edge, 'right': box['x'] + box['width'] - at_own_edge}.get(side, box['x'] + box['width'] / 2), \
                   {'top': box['y'] + at_own_edge, 'bottom': box['y'] + box['height'] - at_own_edge}.get(side, box['y'] + box['height'] / 2)
            edge = {'left': to['x'], 'right': to['x'] + to['width'], 'top': to['y'], 'bottom': to['y'] + to['height']}[to_side]
            await pg.mouse.move(x, y); lit = await pg.evaluate("[...document.body.classList].filter(c => c === 'ns' || c === 'ew').join()")
            await drag_by(x, y, edge - x if side in ('left', 'right') else 0, edge - y if side in ('top', 'bottom') else 0); await settle()
            return lit
        await arrange([[[[1], [2]], 3, 9], [4, 5, 6], [7, 8]])
        await pg.mouse.move((await tile(5).bounding_box())['x'] + 9, (await tile(5).bounding_box())['y'] + 40)
        mid_row = await pg.evaluate("document.body.matches('.ew')")
        lit = await span(1, 'right', 3, 'right'); across = await rows()
        await gesture('a column’s top tile: its right edge lit ↔ (not a tile in the middle of a row); pulled across the next column: '
                      'it spans both, the one under it beside it; pulled back to the edge between them: as it was',
                      lambda: span(1, 'right', 2, 'right'), lambda _: awaited(mid_row, lit, across, rows()),
                      [False, 'ew', [[[[1], [2, 3]], 9], [4, 5, 6], [7, 8]], [[[[1], [2]], 3, 9], [4, 5, 6], [7, 8]]], moves=True)
        await arrange([[9, 3, [[1], [2]]], [4, 5, 6], [7, 8]])
        await gesture('the same leftwards', lambda: span(1, 'left', 3, 'left'), lambda _: rows(), [[9, [[1], [3, 2]]], [4, 5, 6], [7, 8]], moves=True)
        await arrange([[1], [2, 3], [4, 5, 6], [7, 8, 9]])
        await gesture('a tile as wide as the collage, its right edge pulled in to the edge between the two under it: it spans just the first',
                      lambda: span(1, 'right', 2, 'right'), lambda _: rows(), [[[[1], [2]], 3], [4, 5, 6], [7, 8, 9]], moves=True)
        await arrange([[1, 2, 3], [[[4], [5]], [[6], [7]]], [8, 9]])
        await gesture('the top tile of a column beside a stack: its top edge lit ↕; pulled up a row: the whole column spans it',
                      lambda: span(6, 'top', 1, 'top'), lambda lit: awaited(lit, rows()), ['ns', [[[[1, 2, 3], [4], [5]], [[6], [7]]], [8, 9]]], moves=True)
        await pg.evaluate("text => restore(JSON.parse(text))", plain)

        # ── Zooming in a tile ──
        await tile(3).click()   # selected: the zoom clears it, as any action does
        box = await tile(3).bounding_box(); shape = await aspect(3)
        async def zoom_in():
            await pg.mouse.move(box['x'] + box['width'] * 0.3, box['y'] + box['height'] * 0.3)
            await pg.keyboard.down('Alt'); await pg.mouse.wheel(0, -300); await pg.keyboard.up('Alt')
        zoomed = {}
        async def zoomed_in(_): zoomed.update(await shown_crop(3)); return [zoomed['w'] < 0.6, await aspect(3)]
        await gesture('Option-scroll zooms in; the tile keeps its shape; the selection cleared', zoom_in, zoomed_in, [True, shape], moves=False)
        placed = await rows()
        async def panned(_):
            x = (await shown_crop(3))['x']; w = (await shown_crop(3))['w']
            await pg.mouse.wheel(0, 100)   # plain scrolling
            return [x > zoomed['x'], await rows() == placed, (await shown_crop(3))['w'] == w]
        await tile(3).click()
        await gesture('Option-drag pans the image; the tile stays put; plain scrolling doesn’t zoom; the selection cleared', lambda: pan(3, -60, 0), panned, [True, True, True], moves=False)

        # ── Crop editor: square photo 7 to a 2.5:1 strip, with the bottom and top grips ──
        async def crop_7():
            await tile(7).dblclick(); await pg.wait_for_selector('#crop-editor[open]')
            for edge, dy in (('s', -0.3), ('n', 0.3)):
                grip = await pg.locator(f'#crop-box [data-grip={edge}]').bounding_box(); photo = await pg.locator('#crop-image').bounding_box()
                x, y = grip['x'] + grip['width'] / 2, grip['y'] + grip['height'] / 2
                await pg.mouse.move(x, y); await pg.mouse.down(); await pg.mouse.move(x, y + dy * photo['height'], steps=5); await pg.mouse.up()
            await pg.click('#apply')
        async def shape_7(_): return round(await aspect(7), 1)
        await gesture('the crop editor: the tile takes the crop’s shape; not left selected by the double-click', crop_7, shape_7, 2.5, moves=False)
        async def reset_then_close():
            await tile(7).dblclick(); await pg.wait_for_selector('#crop-editor[open]')
            name = await pg.text_content('#crop-name')
            await pg.mouse.click(5, 5); still_open = await pg.locator('#crop-editor[open]').count()
            await pg.click('#whole'); await pg.click('#close-btn')
            return [name, still_open]
        await gesture('the crop editor shows the tile’s name; a click outside doesn’t close it; Reset, then ×: nothing changed',
                      reset_then_close, lambda opened: awaited(*opened, shape_7(None)), ['./photo 7.jpg', 1, 2.5], moves=False)
        await thumbnail(7).dblclick(); await pg.wait_for_selector('#crop-editor.preview[open]')
        previewed = [await pg.evaluate("$('crop-image').src") == await tile(7).evaluate("tile => tile.image.src"), await pg.text_content('#crop-name'),
                     await pg.evaluate("[...$('crop-editor').querySelectorAll('button')].filter(b => b.checkVisibility()).map(b => b.id)")]
        await pg.mouse.click(5, 5); closed_outside = await pg.locator('#crop-editor[open]').count()
        await thumbnail(7).dblclick(); await pg.wait_for_selector('#crop-editor.preview[open]'); await pg.click('#close-btn')
        check('thumbnail 7 double-clicked: its screen copy, its name, only ×; a click outside closes it; previewed again, × closes it; not left selected',
              [*previewed, closed_outside, await pg.locator('#crop-editor[open]').count(), await selection()], [True, './photo 7.jpg', ['close-btn'], 0, 0, []])
        await press('Escape')

        # ── Border and color, ×, Export ──
        await pg.evaluate("$('collage-color').value = '#cc2222'; ['input', 'change'].forEach(type => $('collage-color').dispatchEvent(new Event(type)))")
        await gesture('border 20 = 2% of the collage’s width', lambda: pg.fill('#collage-border', '20'), lambda _: border_share(), 0.02, moves=False)
        corners = lambda: pg.evaluate("[...new Set([...collage.querySelectorAll('.tile')].map(tile => +(parseFloat(getComputedStyle(tile).borderTopLeftRadius) / collage.offsetWidth).toFixed(4)))]")
        await gesture('Corners 6.1: every collage tile’s corners 0.61% of the collage’s width', lambda: pg.fill('#corner-radius', '6.1'),
                      lambda _: awaited(corners(), pg.evaluate("JSON.parse(layout()).cornerRadius")), [[0.0061], 0.0061], moves=False)
        row_count = len(await rows())
        async def taken_out(_): return [4 in sum(await rows(), []), len(await rows()), await in_tray()]
        await gesture('× takes 4 out to the tray, selected there; its emptied row goes', lambda: remove(4), taken_out, [False, row_count - 1, [4]], moves=True, selected=[4])
        await press('Escape')

        # ── Saving ──
        await file_menu('save'); await pg.wait_for_selector('#collage-dialog[open]'); asked = await pg.is_visible('#new-name')
        await pg.fill('#new-name', 'Take 1'); await pg.press('#new-name', 'Enter'); await pg.wait_for_function("!unsaved()")
        text = await pg.evaluate("async () => (await (await dir.getFileHandle('Take 1.pz.json')).getFile()).text()")
        saved = json.loads(text)
        check('Save on a new collage asks its name (Enter saves); then the readout and the tab show it; Take 1.pz.json holds its schema and version, and the layout: rows, crops, border share, corners, color, tray',
              [asked, await collage_name(), text == await layout(), saved['schema'], saved['version'], 'crop' in saved['rows'][0][0], saved['collageBorder'], saved['cornerRadius'], saved['collageColor'], [c['photoTile'] for c in saved['tray']]],
              [True, ['Take 1', 'Take 1 – trip'], True, 'pz-collage', '0.1', True, 0.02, 0.0061, '#cc2222', ['./photo 4.jpg']])
        await pg.evaluate("main.scrollTo(0, 0)"); await drag_onto(3, 2, 'left')
        await pg.evaluate("$('collage-border').value = 6; $('collage-border').oninput(); $('collage-border').onchange()")
        await file_menu('open-folder'); await open_collage('Take 1.pz.json')
        check('reopening asks about the unsaved changes; then the folder’s collages to choose from; Take 1: exactly as saved',
              ['aren’t saved' in await pg.evaluate("window.asked || ''"), await layout() == text], [True, True])

        # ── Collage files: Save as, another opened, one deleted, a new one ──
        await pg.evaluate("$('collage-border').value = 12; $('collage-border').oninput(); $('collage-border').onchange()")
        await save_as('Take 2'); take2 = await layout()
        await open_collages_dialog(); listed = await pg.evaluate("[...$('collage-list').children].map(line => line.firstChild.textContent)")
        await open_collage('Take 1.pz.json')
        check('Save as Take 2; Open collage… lists both (not the folder’s other .pz.json files: no pz-collage schema, or not JSON); Take 1 opened: its layout, not Take 2’s',
              [listed, await layout() == text, take2 != text, await collage_name()], [['Take 1', 'Take 2'], True, True, ['Take 1', 'Take 1 – trip']])
        await save_as('Take 3'); await open_collages_dialog(); await open_collage('Take 1.pz.json'); await open_collages_dialog()
        deletable = await pg.evaluate("[...$('collage-list').children].map(choice => choice.querySelector('.delete') ? '×' : '')")
        await pg.hover('#collage-list > div:nth-child(3)'); await pg.click('#collage-list > div:nth-child(3) .delete')
        await pg.wait_for_function("$('collage-list').children.length === 2")
        files = await pg.evaluate("(async () => { const f = []; for await (const n of dir.keys()) if (n.endsWith('.pz.json')) f.push(n); return f.sort(); })()")
        check('Open collage…: × on each but the open one; × on Take 3 deletes it, from the list and the folder',
              [deletable, await pg.evaluate("[...$('collage-list').children].map(line => line.firstChild.textContent)"), files],
              [['', '×', '×'], ['Take 1', 'Take 2'], ['Album.pz.json', 'Broken.pz.json', 'Notes.pz.json', 'Take 1.pz.json', 'Take 2.pz.json']])
        await pg.keyboard.press('Escape')
        await file_menu('save-as'); await pg.wait_for_selector('#collage-dialog[open]')
        check('Save as…: × on each but the open one, as in Open collage…',
              await pg.evaluate("[...$('collage-list').children].map(choice => choice.querySelector('.delete') ? '×' : '')"), ['', '×'])
        await pg.keyboard.press('Escape')
        await pg.click('#file-btn'); nothing_to_revert = await pg.is_disabled('#revert'); await pg.keyboard.press('Escape')
        await pg.evaluate("$('collage-border').value = 30; $('collage-border').oninput(); $('collage-border').onchange(); window.asked = ''")
        await file_menu('revert'); await loaded()
        check('File ▸ Revert to saved: grayed with no changes; after one, it asks about the unsaved changes, then Take 1 exactly as saved, nothing to undo',
              [nothing_to_revert, 'aren’t saved' in await pg.evaluate("window.asked"), await layout() == text, await pg.is_disabled('#undo')], [True, True, True, True])
        await file_menu('new'); await loaded()
        new = json.loads(await layout()); defaults = await pg.evaluate("collageDefaults")
        check('File ▸ New collage: Untitled, empty, the border, corners, color and size the defaults, nothing in the tray, nothing to undo or redo',
              [await collage_name(), new['rows'], {key: new[key] for key in defaults}, new['tray'], await pg.is_disabled('#undo'), await pg.is_disabled('#redo')],
              [['Untitled', 'Untitled – trip'], [], defaults, [], True, True])
        await file_menu('open-intro'); await loaded()
        intro = await pg.evaluate("(({ collageBorder, cornerRadius }) => ({ collageBorder, cornerRadius }))(introPlan())")
        check('File ▸ Open collage intro: Untitled, its tiles, its own border and corners, nothing to undo',
              [await collage_name(), await pg.evaluate("collageTiles().map(tileName)"), {key: json.loads(await layout())[key] for key in intro}, await pg.is_disabled('#undo')],
              [['Untitled', 'Untitled – trip'], intro_tiles, intro, True])
        await open_collages_dialog(); await open_collage('Take 1.pz.json')

        # ── Row height: the row with 6 (the whole photo) and 7 (the strip) ──
        await tile(7).scroll_into_view_if_needed()
        i = next(i for i, row in enumerate(await rows()) if 7 in row)
        sizes = lambda: pg.evaluate(f"""i => Object.fromEntries([...collage.children[i].children].map(tile => {{
            const box = tile.getBoundingClientRect(); return [({NUMBER})(tile), {{ w: box.width, h: box.height, shownCrop: shownCrop(tile) }}] }}))""", i)
        start = await sizes()
        async def row_taller():
            x, y = await row_edge(i); await pg.mouse.move(x, y); await pg.mouse.down(); await pg.mouse.move(x, y + 80, steps=5)
            labels = dict(await pg.evaluate("[...document.querySelectorAll('.tile[data-size]')].map(tile => [tileName(tile), tile.dataset.size])"))
            await pg.mouse.up(); return labels
        async def taller_row(labels):
            taller = await sizes(); await tile(7).hover()
            return [sorted(labels), await pg.evaluate("[...document.querySelectorAll('.tile[data-size]')].map(tile => [tileName(tile), tile.dataset.size])") == [['./photo 7.jpg', labels['./photo 7.jpg']]],
                    [round(taller[k]['h'] - start[k]['h']) for k in start], all(abs(taller[k]['w'] - start[k]['w']) < 1 for k in start),
                    await own_crop(6), await own_crop(7)]
        await gesture('the edge under a row, dragged down: every tile 80 px taller, same widths; while it’s dragged, every tile in the row gives its size '
                      '(only those); after, only the one under the pointer, the same size; the photos’ own crops left alone', row_taller, taller_row,
                      [sorted(f'./photo {k}.jpg' for k in start), True, [80] * len(start), True, False, False], moves=False)
        taller = await sizes(); strip, taller_strip, whole = start['7']['shownCrop'], taller['7']['shownCrop'], taller['6']['shownCrop']
        async def shorter_row(_):
            shorter = (await sizes())['6']['shownCrop']
            return [taller_strip['h'] > strip['h'], round(taller_strip['y'], 4) == round(strip['y'], 4), round(taller_strip['w'], 4) == round(strip['w'], 4),
                    whole['h'], whole['w'] < 1, shorter['h'] < 1, shorter['y'], round(shorter['w'], 4) == round(whole['w'], 4)]
        await gesture('…taller, the strip shows more below, its top kept; the whole image zooms in to fill; dragged up: shorter, trimming the bottom, its top and width kept',
                      lambda: resize_row(i, -160), shorter_row, [True, True, True, 1, True, True, 0, True], moves=False)
        await resize_row(i, 120); await pan(6, 0, -30)   # 6 panned by hand: that's its own crop now
        panned_6 = await shown_crop(6)
        async def double_click_edge(): await pg.mouse.dblclick(*await row_edge(i))
        await gesture('double-click the edge: back to the tiles’ own crops (6 as panned)', double_click_edge,
                      lambda _: awaited(own_crop(7), shape_7(None), shown_crop(6)), [True, 2.5, panned_6], moves=False)
        before = await layout()
        main_box = await pg.locator('main').bounding_box(); low = main_box['y'] + main_box['height'] - scroll_band / 2
        view = await pg.evaluate("main.scrollTop"); await pg.evaluate("main.scrollTo(0, 0)"); x, y = await row_edge(0)
        async def edge_to_bottom():
            await pg.mouse.move(x, y); await pg.mouse.down(); await pg.mouse.move(x, low, steps=10)
            for _ in range(5): await pg.mouse.move(x + 1, low); await pg.mouse.move(x, low)
            scrolled = await pg.evaluate("main.scrollTop"); edge_y = (await row_edge(0))[1]   # where it was pressed
            await pg.mouse.up(); return [scrolled > 0, abs(edge_y - low) <= 3]
        await gesture('an edge dragged to the bottom of the collage scrolls it, the edge staying under the pointer', edge_to_bottom, lambda seen: seen, [True, True], moves=False)
        await press('ControlOrMeta+z'); await pg.evaluate("v => main.scrollTo(0, v)", view); await settle()   # (a hover straight after a scroll can miss the edge)

        # ── The edge between the first two in that row: dragged right, the first wider, the second narrower ──
        a, b = (await rows())[i][:2]
        box = await tile(a).bounding_box(); x, y = box['x'] + box['width'] + await border_middle(), box['y'] + box['height'] / 2
        await pg.mouse.move(x, y); lit = [await marker(), await pg.evaluate("document.body.matches('.ew')")]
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
        async def shift_drag(): await pg.keyboard.down('Shift'); await drag_by(x + 40, y, -20, 0); await pg.keyboard.up('Shift')
        async def centered(_):
            now = await sizes(); grew = now[str(b)]['shownCrop']
            return [middle(now[str(a)]['shownCrop']) == middle(crops[0]), middle(grew) == middle(crops[1]) or left(grew) == 0 or right(grew) == 1]
        await gesture('…with Shift held: both keep their centers (unless the image has no more on one side)', shift_drag, centered, [True, True], moves=False)

        # ── Size: 2560 × 1440, then Fit ──
        await pg.fill('#size-w', '2560'); await pg.fill('#size-h', '1440'); await pg.dispatch_event('#size-h', 'change')
        readout = lambda: pg.evaluate("[...$('readout').children].map(span => span.textContent)")
        off = await readout(); n = await pg.locator('#collage .tile').count(); border = int(2560 * int(await pg.input_value('#collage-border')) / 1000 + 0.5)
        async def fit(): await pg.click('#fit-height'); await settle()
        async def fitted(_): return [off[:2], await pg.text_content('#border-px') == str(border), off[2].startswith('2560 × ') and ' too ' in off[2], await readout(), json.loads(await layout())['size']]
        await gesture('a size of 2560 × 1440: the readout says how many photos, the collage’s name and how far off, the border its width beside its slider; Fit makes it exact',
                      fit, fitted,
                      [[f'{n} photos', 'Take 1'], True, True, [f'{n} photos', 'Take 1', '2560 × 1440 px ✓'], {'width': 2560, 'height': 1440}], moves=False)
        await press('ControlOrMeta+z')

        # ── Zooming the collage: Option + scroll beside it, out as far as it goes, then back in; a double-click the same ──
        width = lambda: pg.evaluate("collage.getBoundingClientRect().width"); full = await width()
        box = await pg.locator('main').bounding_box(); beside = (box['x'] + 10, box['y'] + box['height'] / 2)
        whole_in_view = lambda: pg.evaluate("collage.getBoundingClientRect().height <= main.clientHeight - 2 * parseFloat(getComputedStyle(main).paddingTop) + 1")
        async def zoom_view():
            await pg.mouse.move(*beside); await pg.keyboard.down('Alt'); await pg.mouse.wheel(0, 3000)
            out = [await width() < full, await whole_in_view()]
            await pg.mouse.wheel(0, -3000); await pg.keyboard.up('Alt'); back = round(await width()) == round(full)
            await pg.mouse.dblclick(*beside); clicked_out = [await width() < full, await whole_in_view()]
            await pg.mouse.dblclick(*beside)
            return [*out, back, *clicked_out, round(await width()) == round(full)]
        await gesture('Option + scroll beside the collage: smaller, no smaller than the whole of it in view; back to full width; '
                      'a double-click beside it the same, out and back; neither an undo step', zoom_view, lambda seen: seen, [True] * 6, moves=False)

        # ── Tray ──
        await tile(1).scroll_into_view_if_needed()
        async def before_1(_): return [next(row for row in await rows() if 1 in row), await in_tray()]
        await gesture('from the tray into a row, before 1', lambda: drag_onto(4, 1, 'left'), before_1, [[5, 4, 1], []], moves=True)
        await remove(1); await tile(6).scroll_into_view_if_needed()
        await gesture('a tile dragged onto the tray lights it up; most recent first; nothing selected', lambda: to_tray(tile(6)),
                      lambda seen: awaited(seen, in_tray()), ['tray', [6, 1]], moves=True)
        stayed = [await to_tray(tile(1)), await in_tray()]
        await gesture('one dragged from the tray and let go over it: not lit, it stays put; ⌘-dragged: the tray lit, a copy at its front',
                      lambda: copy_drag(to_tray(tile(1))), lambda seen: awaited(stayed, seen, in_tray()), [['', [6, 1]], 'tray', [1, 6, 1]], moves=True)
        await press('ControlOrMeta+z')
        await tile(6).evaluate("tile => { tile.crop = { x: 0.1, y: 0.1, w: 0.5, h: 0.5 }; tile.html = 'Hi'; makeImages(tile); applyCrop(tile) }")
        await gesture('× in the tray takes a tile out: its thumbnail no longer dimmed in the picker, selected there', lambda: remove(6),
                      lambda _: awaited(in_tray(), used()), [[1], 'uuuuu-uuuu'], moves=True, selected=keys(6))
        await tile(5).scroll_into_view_if_needed(); box = await tile(5).bounding_box()
        async def replaced(seen):
            return [seen, next(row for row in await rows() if 6 in row), await in_tray(), await tile(6).evaluate("tile => [tile.crop, tile.html ?? null]")]
        await gesture('from the picker onto the middle of 5: a ring; 6 takes its place, 5 to the tray; '
                      '6, cropped and written on before it was taken out, comes in fresh: the whole image, nothing written',
                      lambda: drag(thumbnail(6), box['x'] + box['width'] / 2, box['y'] + box['height'] / 2), replaced,
                      ['ring', [6, 4], [5, 1], [{'x': 0, 'y': 0, 'w': 1, 'h': 1}, None]], moves=True)
        boxes = lambda: pg.evaluate("collageTiles().map(tile => { const r = tile.getBoundingClientRect(); return [r.x, r.y, r.width, r.height].map(Math.round) })")
        box = await tile(4).bounding_box(); boxes_before = await boxes()
        ring_label = lambda: pg.evaluate("getComputedStyle($('marker'), '::after').content")
        async def option_drop():   # Option pressed and let go over the tile, then held at the drop
            async def labels():
                plain = await ring_label(); await pg.keyboard.down('Alt'); held = await ring_label()
                await pg.keyboard.up('Alt'); let_go = await ring_label(); await pg.keyboard.down('Alt')
                return [await marker(), plain, held, let_go]
            seen = await copy_drag(drag(thumbnail(1), box['x'] + box['width'] / 2, box['y'] + box['height'] / 2, during=labels))
            await pg.keyboard.up('Alt'); return seen
        async def fitted(seen):
            return [seen, next(row for row in await rows() if 6 in row), await in_tray(), await boxes() == boxes_before]
        await gesture('Option-dropped from the picker onto the middle of 4 (⌘ too: 1 is in use): the ring says "Fit to tile" only while Option is held; '
                      '1 takes its place in its shape, cropped; nothing in the collage moves; 4 to the tray', option_drop, fitted,
                      [['ring', 'none', '"Fit to tile"', 'none'], [6, 1], [4, 5, 1], True], moves=True)
        await press('ControlOrMeta+z')
        was = await tile(6).evaluate("tile => { const was = tile.crop; tile.crop = { x: 0.1, y: 0.1, w: 0.5, h: 0.5 }; applyCrop(tile); return was }")
        before = await layout(); refused = [await to_tray(thumbnail(6), during=nothing_shown), await layout() == before]
        async def copied_in(_):
            return [refused, await pg.evaluate("""(() => { const copy = tray.firstChild, tile = collageTiles().find(each => each.photoTile === './photo 6.jpg');
                return [tileName(copy), copy.crop === wholeCrop, copy.image.src === tile.image.src] })()""")]
        await gesture('a used photo dragged from the picker: nothing follows it, nothing’s dropped; ⌘-dragged, a copy at the front '
                      'of the tray: the whole image, sharing its screen copy', lambda: copy_drag(to_tray(thumbnail(6))), copied_in,
                      [[True, True], ['./photo 6.jpg', True, True]], moves=True)
        await press('ControlOrMeta+z')
        await tile(6).evaluate("(tile, crop) => (tile.crop = crop, applyCrop(tile))", was); await to_tray(tile(6))
        # The tray's tiles: their heights, and their tops (all the same: one row)
        tray_sizes = lambda: pg.evaluate("['offsetHeight', 'offsetTop'].map(k => [...new Set([...tray.children].map(tile => tile[k]))])")
        box = await pg.locator('#tray-edge').bounding_box(); x, y = box['x'] + 300, box['y'] + box['height'] / 2
        tray_was = (await tray_sizes())[0][0]; await drag_by(x, y, 0, -60); taller = await tray_sizes()
        await drag_by(x, y - 60, 0, -5000); tallest = await tray_sizes(); kept = await pg.evaluate("localStorage.sizes === document.body.style.cssText")
        box = await pg.locator('#tray-edge').bounding_box(); await drag_by(x, box['y'] + box['height'] / 2, 0, -200); no_taller = await tray_sizes() == tallest
        await pg.locator('#tray-edge').dblclick()
        tray_state = lambda: pg.evaluate("[panelHidden('--tray'), [...new Set([...tray.children].map(tile => tile.offsetWidth))], tray.children.length]")
        hidden = await tray_state(); n = await pg.evaluate(f"({NUMBER})(collageTiles()[0])"); await remove(n); sent = await tray_state()
        await press('ControlOrMeta+z'); await pg.locator('#tray-edge').dblclick(); back = (await tray_sizes())[0]
        await pg.evaluate("document.body.style.cssText = localStorage.sizes = ''")   # as it opens, for the checks below
        check('dragging the tray’s top edge: its tiles 60 px taller, still one row; it stops at its limit; kept in the browser; '
              'double-click: hidden, its tiles 0 wide; × on a collage tile: into it, still hidden; double-click: back as tall as it was',
              [taller[0], len(taller[1]), no_taller, kept, hidden[:2], sent, back],
              [[tray_was + 60], 1, True, True, [True, [0]], [True, [0], hidden[2] + 1], tallest[0]])
        await tile(6).click(); await tile(1).click(modifiers=['ControlOrMeta'])
        await tile(4).scroll_into_view_if_needed()
        async def took_both(seen): return [seen, next(row for row in await rows() if 4 in row), await in_tray()]
        await gesture('⌘-click selects in the tray; dragging one takes the selection, its badge following',
                      lambda: drag_onto(6, 4, during=lambda: pg.evaluate("$('badge')?.textContent ?? ''")), took_both,
                      ['2 tiles', [4, 6, 1], [5]], moves=True)
        await press('ControlOrMeta+z')
        await tile(6).click(); await tile(1).click(modifiers=['ControlOrMeta'])
        await gesture('the two over a tile’s middle: the “denied” cursor, no marker; nothing dropped',
                      lambda: drag_onto(6, 4, 'middle', during=lambda: pg.evaluate("[$('marker').hidden, document.body.matches('.cant-drop')]")),
                      lambda seen: awaited(seen, in_tray()), [[True, True], [6, 5, 1]], moves=False, selected=[6, 1])
        await tile(5).click(); await tile(1).click(modifiers=['Shift'])
        await gesture('Shift-click selects a range in the tray; × on one removes the selection, their thumbnails selected in the picker',
                      lambda: remove(1), lambda _: in_tray(), [6], moves=True, selected=keys(1, 5))
        await press('ControlOrMeta+z'); await press('Escape')
        box = await tile(5).bounding_box(); await pg.mouse.move(box['x'] + 10, box['y'] + 10); await pg.mouse.down()
        await pg.mouse.move(box['x'] + 30, box['y'] - 10, steps=4); mid_drag = await pg.evaluate("[!!$('ghost'), document.querySelectorAll('.dragging').length]")
        await tile(5).dispatch_event('pointermove', {'buttons': 0, 'clientX': box['x'] + 40, 'clientY': box['y'] - 20}); missed = await pg.evaluate("[!!$('ghost'), document.querySelectorAll('.dragging').length]")
        await pg.mouse.up(); await press('Escape')
        check('a let-go that was missed (a move with no button down) ends the drag: its ghost gone, the tile not dimmed',
              [mid_drag, missed, await in_tray()], [[True, 1], [False, 0], [6, 5, 1]])

        # ── Undo and redo, ⌘S ──
        first = (await rows())[0][0]; await tile(first).scroll_into_view_if_needed(); before = await layout()
        await drag_onto(6, first); after = await layout()
        await pg.click('#undo'); await settle(); by_button = [await layout() == before, await pg.is_disabled('#redo')]
        await pg.click('#redo'); await settle()
        check('Undo and Redo in the toolbar undo and redo; Redo grayed with nothing to redo',
              [*by_button, await layout() == after, await pg.is_disabled('#redo')], [True, False, True, True])
        last = sum(await rows(), [])[-1]; await tile(last).scroll_into_view_if_needed(); await remove(last)
        await pg.evaluate("main.scrollTo(0, 0)"); await press('ControlOrMeta+z')
        in_view = await tile(last).evaluate("tile => { const r = tile.getBoundingClientRect(), m = main.getBoundingClientRect(); return r.top >= m.top - 1 && r.bottom <= m.bottom + 1 }")
        check('scrolled to the top, ⌘Z of a change at the bottom: the view goes to it (not left at the top)',
              [await pg.evaluate("main.scrollHeight > main.clientHeight * 1.5"), in_view, await layout() == after], [True, True, True])
        await pg.evaluate("main.scrollTo(0, 0)"); await press('Escape')   # back where the checks below expect it
        box = await tile(first).bounding_box(); steps = await pg.evaluate("undos.length")
        async def two_turns():
            await pg.mouse.move(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
            await pg.keyboard.down('Alt'); await pg.mouse.wheel(0, -100); await pg.mouse.wheel(0, -100); await pg.keyboard.up('Alt')
        await gesture('a zoom gesture (two wheel turns) is one undo step', two_turns, lambda _: pg.evaluate("undos.length"), steps + 1, moves=False)
        await press('ControlOrMeta+z')
        placed = sum(await rows(), [])
        async def all_in_tray(_): return [await rows(), (await in_tray())[:len(placed)], await pg.is_disabled('#all-to-tray')]
        await gesture('Collage ▸ All to tray: the collage, in order, at the front of the tray; the item off', lambda: collage_menu('all-to-tray'),
                      all_in_tray, [[], placed, True], moves=True)
        await press('ControlOrMeta+z')
        in_collage = sum(await rows(), []); freed = keys(*sorted(n for n in await in_tray() if n and n not in in_collage))
        await gesture('Collage ▸ Clear tray: the tray empty, the collage kept, the thumbnails of photos no longer in use selected in the picker', lambda: collage_menu('clear-tray'),
                      lambda _: awaited(in_tray(), pg.is_disabled('#clear-tray'), pg.evaluate("collage.children.length > 0")), [[], True, True], moves=True, selected=freed)
        await press('ControlOrMeta+z'); await press('Escape')
        in_collage, kept = await pg.evaluate(f"collageTiles().map({NUMBER})"), await in_tray()
        freed = keys(*sorted({n for n in in_collage if n and n not in kept}))
        await gesture('Collage ▸ Clear collage: the collage empty, the tray kept, the thumbnails of photos no longer in use selected in the picker', lambda: collage_menu('clear-collage'),
                      lambda _: awaited(rows(), pg.is_disabled('#clear-collage'), in_tray()), [[], True, kept], moves=True, selected=freed)
        await press('ControlOrMeta+z'); await press('Escape')
        await press('ControlOrMeta+s'); await pg.wait_for_function("!unsaved()")
        await pg.evaluate("main.scrollTo(0, 0)"); was = await rows(); a, b = was[1][0], was[0][0]
        await gesture('a tile onto the middle of another: a ring round it; then the two swap places', lambda: drag_onto(a, b, 'middle'),
                      lambda seen: awaited(seen, rows()), ['ring', [[{a: b, b: a}.get(n, n) for n in row] for row in was]], moves=True)
        box = await tile(b).bounding_box()
        await gesture('just past a tile’s own edge: its middle, a ring; the two swap back',
                      lambda: drag(tile(a), box['x'] + box['width'] - at_middle, box['y'] + 2 * at_middle), lambda seen: awaited(seen, rows()), ['ring', was], moves=True)
        await press('ControlOrMeta+z')   # swapped again, as the checks below expect

        # ── Copies: ⌘-drag ──
        await tile(first).hover(); await pg.keyboard.down('ControlOrMeta')
        copy_cursor = await tile(first).evaluate("tile => getComputedStyle(tile).cursor"); await pg.keyboard.up('ControlOrMeta')
        check('the copy cursor over a tile while ⌘ is held', copy_cursor, 'copy')
        await pg.evaluate("main.scrollTo(0, 0)"); first_n, second_n = (await rows())[0][:2]   # the first two in the top row
        crop_set = {'x': 0.1, 'y': 0.2, 'w': 0.5, 'h': 0.5}
        was = await tile(first_n).evaluate("(tile, crop) => { const was = tile.crop; tile.crop = crop; applyCrop(tile); return was }", crop_set)
        async def twins(_):
            found = await pg.evaluate(f"collageTiles().filter(tile => tile.photoTile === './photo {first_n}.jpg').map(tile => JSON.stringify([tile.crop, tile.resized ?? null, tile.html ?? null]))")
            return [len(found), len(set(found)), json.loads(found[0])[0] == crop_set]
        await gesture('a tile ⌘-dragged beside another: a copy there, with its crops, the tile left where it was',
                      lambda: copy_drag(drag_onto(first_n, second_n)), twins, [2, 1, True], moves=True)
        await press('ControlOrMeta+z')
        await tile(first_n).evaluate("(tile, crop) => (tile.crop = crop, applyCrop(tile))", was)

        # ── Selection: in the collage as in the tray, dragged, and × on it; one in the whole app; Esc, an edge or empty space clears it ──
        await pg.evaluate("main.scrollTo(0, 0)"); top_row = (await rows())[0]; p, q, r = top_row[:3]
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
        await tile(p).click(); await tile(r).click(modifiers=['ControlOrMeta'])
        async def top_row_now(_): return (await rows())[0]
        await gesture('…dropped beside one of themselves: the two side by side there', lambda: drag_onto(r, p), top_row_now, [p, r, q], moves=True)
        await press('ControlOrMeta+z')
        await tile(p).click(); await tile(q).click(modifiers=['ControlOrMeta'])
        async def x_on(n): await tile(n).hover(); await tile(n).locator('.x-btn').click(); await settle()
        async def front_two(_): return (await in_tray())[:2]
        await gesture('× on a selected collage tile: the selection to the tray, selected there', lambda: x_on(q), front_two, [p, q], moves=True, selected=[p, q])
        async def out_of_tray(_): return [n for n in (p, q) if n in await in_tray()]
        await gesture('…× again takes both out, their thumbnails selected in the picker', lambda: x_on(q), out_of_tray, [], moves=True, selected=keys(p, q))
        await press('ControlOrMeta+z'); await press('ControlOrMeta+z')
        await tile(p).click(); await tile(q).click(modifiers=['ControlOrMeta']); await x_on(q)
        await thumbnail(p).click(); only_photo = await selection(); await press('ControlOrMeta+z')
        check('one selection: tiles × to the tray, selected there, then a click on a thumbnail: only it selected', only_photo, keys(p))
        await tile(p).click(); await resize_row(0, 20); edge_pressed = await selection(); await press('ControlOrMeta+z')
        main_box = await pg.locator('main').bounding_box(); mid_y = (await tile(p).bounding_box())['y'] + 20
        await tile(p).click(); await pg.mouse.click(main_box['x'] + main_box['width'] - 5, mid_y); on_scrollbar = await selection()
        await pg.mouse.click(main_box['x'] + 8, mid_y); on_space = await selection()
        await tile(p).click(); await press('Escape')
        check('cleared by an edge dragged, a press on the empty space beside the collage, and Esc; kept by a press on the collage’s scrollbar',
              [edge_pressed, on_scrollbar, on_space, await selection()], [[], [p], [], []])

        # ── ↻: a photo added, one in the collage removed, another edited (now 600×1200) ──
        edited, gone = placed[0], placed[1]
        await tile(edited).scroll_into_view_if_needed(); await copy_drag(to_tray(tile(edited)))
        box_in_collage = lambda el: el.evaluate("el => { const r = el.getBoundingClientRect(), c = collage.getBoundingClientRect(); return [r.x - c.x, r.y - c.y, r.width, r.height].map(Math.round) }")   # in the collage
        was = await box_in_collage(tile(gone))
        await pg.evaluate("""async ([edited, gone]) => {
          const write = async (name, w, h) => { const writer = await (await dir.getFileHandle(name, {create:true})).createWritable();
            const canvas = new OffscreenCanvas(w, h); canvas.getContext('2d').fillRect(0, 0, w, h);
            await writer.write(await canvas.convertToBlob({type:'image/jpeg'})); await writer.close(); };
          await write('photo 11.jpg', 800, 600); await write(`photo ${edited}.jpg`, 600, 1200); await dir.removeEntry(`photo ${gone}.jpg`);
        }""", [edited, gone])
        await pg.click('#refresh'); await pg.wait_for_function("$('readout').dataset.said?.startsWith('Read')"); await settle()
        note = tile_named(f'./photo {gone}.jpg (missing)')
        check('↻: the new photo in the picker; the removed one gone from it, a stand-in in its place, as big, and the notice says so; the edited one redrawn, its copy too',
              [await thumbnail(11).count(), await thumbnail(gone).count(), await note.evaluate(f"tile => tile.html.includes('./photo {gone}.jpg')"), await box_in_collage(note) == was,
               await pg.is_visible('#notice') and '1' in await pg.text_content('#notice span'),
               await pg.evaluate(f"allTiles().filter(tile => tile.photoTile === './photo {edited}.jpg').map(tile => tile.photoRatio)")],
              [1, 0, True, True, True, [0.5, 0.5]])
        check('…the new photo selected, and only it', await selection(), keys(11))
        twin = pg.locator('#tray > .tile >> nth=0'); await twin.hover(); await twin.locator('.x-btn').click(); await settle()   # the copy taken out
        k = (await in_tray())[-1]; was = await rows(); await note.scroll_into_view_if_needed(); box = await note.bounding_box()
        await gesture('a tile dropped on the note takes its place; the note goes, not to the tray',
                      lambda: drag(tile(k), box['x'] + box['width'] / 2, box['y'] + box['height'] / 2),
                      lambda _: awaited(note.count(), rows(), pg.evaluate(f"[...tray.children].some(tile => tileName(tile) === './photo {k}.jpg')")),
                      [0, [[k if n == gone else n for n in row] for row in was], False], moves=True)

        # ── × on a thumbnail: it, or the selection's photos not in use, zapped (in the layout); Show: hidden, ↺ ──
        spare, taken = (await in_tray())[0], placed[2]
        await gesture('× in the tray: its thumbnail, its photo no longer in use, the selection, in the picker', lambda: remove(spare),
                      lambda _: pg.evaluate(f"[...tray.children].some(tile => tileName(tile) === './photo {spare}.jpg')"), False, moves=True, selected=keys(spare))
        for n in (11, taken): await thumbnail(n).click(modifiers=['ControlOrMeta'])
        await thumbnail(11).hover(); await thumbnail(11).locator('.x-btn').click()
        zapped = [await thumbnail(n).is_visible() for n in (11, spare, taken)]; in_layout = json.loads(await layout())['zapped']
        await pg.click('#show-zapped'); await thumbnail(11).hover(); await thumbnail(11).locator('.x-btn').click()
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

        # ── HTML tiles: one made, into the collage, stretched, written in and cropped; Export, Save, reopen, ↻ ──
        html = tile_named('HTML 1'); example = await pg.evaluate("examples.styled")
        async def choose_example(name): await pg.click('#examples-btn'); await pg.click(f'[data-example={name}]')
        async def new_html_tile(): await pg.click('#html-tile-btn'); await pg.wait_for_selector('#crop-editor.html-tile[open]')
        async def made_and_closed(): tiles = await pg.evaluate("allTiles().length"); await new_html_tile(); await pg.click('#close-btn'); return tiles
        async def none_made(tiles): return [await pg.evaluate("allTiles().length") - tiles, await pg.is_visible('#crop-editor')]
        await gesture('HTML Tile, then ×: no tile made (nor an undo step)', made_and_closed, none_made, [0, False], moves=False)
        async def make_styled(): await new_html_tile(); await choose_example('styled'); await pg.click('#apply'); await settle()
        await gesture('HTML Tile, Examples ▸ Styled text, Apply: a tile at the front of the tray, with that HTML on its page', make_styled,
                      lambda _: awaited(pg.evaluate("tray.firstChild.htmlTile"), html.evaluate("tile => [tile.html, tile.page.width, tile.page.height]")),
                      ['HTML 1', [example, *await pg.evaluate("[examplePages.styled.width, examplePages.styled.height]")]], moves=True)
        k = await pg.evaluate(f"({NUMBER})(collageTiles()[0])"); await pg.evaluate("main.scrollTo(0, 0)")
        box = await tile(k).bounding_box(); await drag(html, box['x'] + box['width'] - at_own_edge, box['y'] + box['height'] / 2)
        box = await html.bounding_box()
        async def stretched(_):
            now = await html.bounding_box()
            return [await html.evaluate("tile => !!tile.closest('#collage')"), round(now['height'] - box['height']), round(now['width'] - box['width'])]
        await gesture('into the collage beside a tile; the edge under it dragged 300 px: 300 taller, as wide',
                      lambda: drag_by(box['x'] + box['width'] / 2, box['y'] + box['height'] + 3, 0, 300), stretched, [True, 300, 0], moves=False)
        w = await html.evaluate("tile => shownCrop(tile).w")
        drawn = lambda: pg.evaluate("$('crop-layer').src")
        async def write_in_html():
            await html.dblclick(); await pg.wait_for_selector('#crop-editor.html-tile[open]'); was = await drawn()
            await pg.fill('#html-text', '<p style="font-size: 60px">Merry Christmas</p>'); typed = await drawn()
            await pg.click('#redraw'); refreshed = await drawn()
            await pg.evaluate("$('page-color').value = '#f6efe0'")
            grip = await pg.locator('#crop-box [data-grip=e]').bounding_box(); photo = await pg.locator('#crop-image').bounding_box()
            await drag_by(grip['x'] + grip['width'] / 2, grip['y'] + grip['height'] / 2, -0.2 * photo['width'], 0)
            await pg.click('#apply')
            return [typed == was, refreshed != was]
        async def written(drawing): return [*drawing, *await html.evaluate("tile => [tile.html, tile.page.color]"), round(w - await html.evaluate("tile => shownCrop(tile).w"), 2)]
        await gesture('double-click: the crop editor with the HTML text box and color; written in (drawn on ↻, not as typed), a color chosen, cropped 20% narrower, Apply',
                      write_in_html, written, [True, True, '<p style="font-size: 60px">Merry Christmas</p>', '#f6efe0', 0.2], moves=False)
        await press('Escape')
        pane = lambda: pg.is_visible('#html-text')
        await pg.evaluate("navigator.clipboard.writeText = text => Promise.resolve(window.copied = text)")
        async def write_on_photo():
            await tile(k).dblclick(); await pg.wait_for_selector('#crop-editor:not(.html-tile)[open]')
            closed = await pane(); await pg.click('#html-toggle'); await settle(); opened = await pane()
            await pg.evaluate("window.copied = null"); label = await pg.text_content('#ai-prompt'); await pg.click('#ai-prompt')
            says = await pg.text_content('#ai-prompt') != label; copied = await pg.evaluate("copied")
            await pg.fill('#html-text', 'Summer'); await pg.click('#apply')
            return [closed, opened, says, copied]
        async def written_on(seen):
            on_photo = await tile(k).evaluate("tile => [tile.html, !!tile.layer.getAttribute('src')]")
            await tile(k).dblclick(); await pg.wait_for_selector('#crop-editor[open]'); open_again = await pane(); await pg.click('#close-btn')
            return [*seen, on_photo, open_again]
        await gesture('a photo tile: its editor with the HTML pane closed, the HTML button opens it; Copy AI prompt with no request: says so, copies nothing; '
                      'written on, its text over it, and the pane open next time', write_on_photo, written_on,
                      [False, True, True, None, ['Summer', True], True], moves=False)
        await press('Escape')
        async def example_on_photo():
            await tile(k).dblclick(); await pg.wait_for_selector('#crop-editor:not(.html-tile)[open]')
            before = await pg.evaluate("[$('page-w').value, JSON.stringify(cropBox), $('crop-layer').src]")
            await choose_example('styled')
            after = await pg.evaluate("[$('page-w').value, JSON.stringify(cropBox), $('crop-layer').src, $('html-text').value == examples.styled]")
            await pg.click('#apply')
            return [after[0] == before[0], after[1] == before[1], after[2] != before[2], after[3]]
        async def example_written(seen): return [*seen, await tile(k).evaluate("tile => tile.html") == await pg.evaluate("examples.styled")]
        await gesture('a photo tile: Examples ▸ Styled text replaces its HTML and is drawn at once, its page and crop box kept; Apply',
                      example_on_photo, example_written, [True, True, True, True, True], moves=False)
        await press('Escape'); await html.scroll_into_view_if_needed()
        async def copied_html(_):
            pair = await pg.evaluate("[tray.firstChild, collageTiles().find(tile => tile.htmlTile)].map(tile => JSON.stringify([tile.htmlTile, tile.html, tile.page, tile.crop, tile.resized ?? null]))")
            return [pair[0] == pair[1], json.loads(pair[0])[0]]
        await gesture('an HTML tile ⌘-dragged to the tray: a copy, by the same name, with its HTML, page and crops', lambda: copy_drag(to_tray(html)), copied_html,
                      [True, 'HTML 1'], moves=True)
        async with pg.expect_download() as download: await pg.click('#export')
        await pg.wait_for_function("$('readout').dataset.said?.startsWith('Exported')")
        await press('ControlOrMeta+s'); await pg.wait_for_function("!unsaved()"); text = await layout()
        no_dialog = not await pg.is_visible('#collage-dialog')
        await file_menu('open-folder'); await open_collage('Take 1.pz.json')
        reopened = await layout() == text
        await pg.click('#refresh'); await pg.wait_for_function("$('readout').dataset.said?.startsWith('Read')"); await settle()
        check('Export downloads it, named for the collage; ⌘S saves it (no dialog); reopened (the HTML tile’s copy too), and ↻: just as it was',
              [(await download.value).suggested_filename, no_dialog, reopened, await layout() == text], ['Take 1.jpg', True, True, True])
        await new_html_tile(); await choose_example('prompt'); opened = await pane()
        await pg.evaluate("$('html-text').value = $('html-text').value.replace(/(\\*\\* REQUEST \\*\\*)[^]*?-->/, '$1\\n\\nA test wish\\n\\n-->')")
        await pg.click('#ai-prompt'); copied = await pg.evaluate("copied"); await pg.click('#apply'); await settle()
        check('HTML Tile, Examples ▸ AI Prompt: the pane open; Copy AI prompt ends with what’s written under "** REQUEST **"',
              [opened, copied.rstrip().endswith('A test wish')], [True, True])

        # ── An HTML tile's size: set in the crop editor ──
        first = pg.locator('#tray > .tile >> nth=0')
        async def page_size():
            await first.dblclick(); await pg.wait_for_selector('#crop-editor[open]')
            grip = await pg.locator('#crop-box [data-grip=e]').bounding_box(); photo = await pg.locator('#crop-image').bounding_box()
            await drag_by(grip['x'] + grip['width'] / 2, grip['y'] + grip['height'] / 2, -0.2 * photo['width'], 0)
            await pg.fill('#page-w', '800'); await pg.fill('#page-h', '200'); await pg.click('#ai-prompt'); copied = await pg.evaluate("copied")
            await pg.click('#apply')
            return all(size in copied.splitlines()[0] for size in ('800', '200'))
        async def page_set(says):
            return [says, await first.evaluate("tile => [tile.page.width, tile.page.height, Math.round(tile.crop.w * 10) / 10]"), '"width": 800' in await layout()]
        await gesture('Size 800 × 200 in the crop editor: Copy AI prompt says so; Apply: the tile that shape, its crop kept (20% narrower), in the layout',
                      page_size, page_set, [True, [800, 200, 0.8], True], moves=False)

        check('no page errors', errors, [])
        await browser.close()
    print(f'{sum(ok)}/{len(ok)} passed'); sys.exit(0 if all(ok) else 1)

# Every run logged in tests/runs.log (not in git): when, how many passed, how long, on which commit, and the checks
# that failed (a crash too). Under a failure, Claude adds its cause: a real bug, a test out of date, or flaky.
def log():
    commit = subprocess.run(['git', '-C', ROOT, 'describe', '--always', '--dirty= + changes'], capture_output=True, text=True).stdout.strip()
    with open(os.path.join(ROOT, 'tests', 'runs.log'), 'a') as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M')}  {sum(ok)}/{len(ok)} passed  {round(time.time() - START)} s  {commit}\n")
        f.writelines(f'  FAIL {name}\n' for name in failed)

try:
    asyncio.run(main())
except Exception as e:
    failed.append(f'crashed: {type(e).__name__}: {str(e).splitlines()[0]}'); raise
finally:
    log()
