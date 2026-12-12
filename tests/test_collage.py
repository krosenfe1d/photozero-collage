"""End-to-end tests for photozero-collage.html.

Serves the page on localhost, replaces the folder picker with a folder in the browser's private file system (OPFS)
holding ten generated JPEGs of different shapes (each shows its number) and a subfolder with one more, and drives it
with headless Chromium.

    pip install playwright && playwright install chromium
    python tests/test_collage.py
"""
import asyncio, functools, http.server, json, os, socketserver, subprocess, sys, threading, time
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
  window.showDirectoryPicker = async () => dir;
  window.confirm = m => (window.asked = m, true);
  document.head.insertAdjacentHTML('beforeend', '<style>::view-transition-group(*), ::view-transition-old(*), ::view-transition-new(*) { animation-duration: 1ms !important; }</style>');
}"""

ok, failed, START = [], [], time.time()
def check(name, got, want):
    ok.append(got == want)
    if got != want: failed.append(name)
    print(('PASS ' if got == want else 'FAIL ') + name, '' if got == want else f'got {got!r} want {want!r}')

NUMBER = "card => parseInt(card.name.slice(8))"   # "./photo 5.jpg" → 5

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(ignore_default_args=['--hide-scrollbars'])   # real scrollbars, as with a mouse
        pg = await browser.new_page(viewport={'width': 1200, 'height': 900}, accept_downloads=True)
        errors = []; pg.on('pageerror', lambda e: errors.append(str(e)))

        # Photos by number, as in the code: a card in the collage or tray, a tile in the picker
        card = lambda n: pg.locator(f'.card:is([title="./photo {n}.jpg"], [title$="\\a ./photo {n}.jpg"])')   # after a hover: its size, then its name
        tile = lambda n: pg.locator(f'.tile[title="./photo {n}.jpg"]')
        rows = lambda: pg.evaluate(f"""(() => {{ const items = row => [...row.children].map(item => item.matches('.stack')
            ? [...item.children].map(items) : ({NUMBER})(item)); return [...collage.children].map(items) }})()""")   # a stack: its rows
        in_tray = lambda: pg.evaluate(f"[...tray.children].map({NUMBER})")
        used = lambda: pg.evaluate("[...picks.querySelectorAll('.tile')].map(tile => tile.classList.contains('used') ? 'u' : '-').join('')")
        crop = lambda n: card(n).evaluate("card => card.crop")
        aspect = lambda n: card(n).evaluate("card => aspect(card)")
        own_crop = lambda n: card(n).evaluate("card => JSON.stringify(card.crop) === JSON.stringify(card.frame)")
        layout = lambda: pg.evaluate("layout()")
        unsaved = lambda: pg.evaluate("unsaved()")
        name = lambda: pg.evaluate("[$('readout').children[1].textContent, document.title]")   # the collage's name: above it, in the tab
        async def open_folder(): await pg.click('#open-btn'); await pg.click('#open-folder')
        async def open_collage_menu(): await pg.click('#open-btn'); await pg.click('#open-collage'); await pg.wait_for_selector('#collage-dialog[open]')
        async def open_collage(file):   # chosen in the collages dialog (open already)
            await pg.click(f'#collage-dialog button[value="{file}"]'); await pg.wait_for_function("$('readout').dataset.said === 'Layout as saved'")
        async def save_as(name):   # Save as…, the name typed, Enter
            await pg.click('#save-btn'); await pg.click('#save-as'); await pg.fill('#new-name', name); await pg.press('#new-name', 'Enter')
            await pg.wait_for_function("name => $('readout').children[1]?.textContent === name", arg=name)
        border_share = lambda: pg.evaluate("+(parseFloat(getComputedStyle(collage.firstChild).columnGap) / collage.offsetWidth).toFixed(3)")
        # The drop marker: 'tray' or 'main' lit up, 'ring', or a bar 'across' or 'down' (its length)
        marker = lambda: pg.evaluate("""(() => { const lit = document.querySelector('[data-drop]'), marker = $('marker');
            if (lit) return lit.id; if (marker.hidden) return ''; if (marker.className) return marker.className;
            const r = marker.getBoundingClientRect(); return r.width > r.height ? `across ${Math.round(r.width)}` : `down ${Math.round(r.height)}` })()""")

        async def settle(): await pg.wait_for_timeout(60)   # for a slide (view transitions made near-instant in SETUP) or a resize
        async def press(key): await pg.keyboard.press(key); await settle()
        async def drag(source, x, y, during=marker):
            """Drag `source` (a card or a tile) to (x, y); returns `during()` as it was just before the drop."""
            box = await source.bounding_box()
            await pg.mouse.move(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2); await pg.mouse.down()
            await pg.mouse.move(x, y, steps=8); seen = await during()
            await pg.mouse.up(); await pg.wait_for_function("$('readout').dataset.said !== 'Adding…'"); await settle()
            return seen
        async def drag_onto(n, onto, fx=0.9, fy=0.5, **kw):   # photo n onto photo `onto`, at fractions fx, fy of its card
            box = await card(onto).bounding_box()
            return await drag(card(n), box['x'] + box['width'] * fx, box['y'] + box['height'] * fy, **kw)
        async def to_tray(source):
            box = await pg.locator('#tray').bounding_box()
            return await drag(source, box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
        async def remove(n): await card(n).hover(); await card(n).locator('.x-btn').click(); await settle()
        async def drag_by(x, y, dx, dy):   # press at (x, y), move by (dx, dy), let go
            await pg.mouse.move(x, y); await pg.mouse.down(); await pg.mouse.move(x + dx, y + dy, steps=5); await pg.mouse.up(); await settle()
        async def row_edge(i):   # a point on the edge under row i
            box = await pg.locator('.row').nth(i).bounding_box()
            return box['x'] + 200, box['y'] + box['height'] + 10
        async def resize_row(i, dy): await drag_by(*await row_edge(i), 0, dy)
        same_box = lambda a, b: all(round(a[k]) == round(b[k]) for k in a)   # two bounding boxes, to the pixel
        async def option_drag(n, dx, dy):
            box = await card(n).bounding_box()
            await pg.keyboard.down('Alt'); await drag_by(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2, dx, dy); await pg.keyboard.up('Alt')

        # ── First screen, Reading a folder ──
        await pg.goto(URL); await pg.evaluate(SETUP)
        shown = lambda: pg.evaluate("['start', 'picker', 'tray'].map(id => $(id).checkVisibility())")
        check('first screen only, until a folder is chosen', await shown(), [True, False, False])
        await pg.click('#open-btn'); first = await pg.evaluate("[$('open-folder').disabled, $('open-collage').disabled]"); await pg.click('#open-folder')
        await pg.wait_for_function("!$('save-btn').matches(':disabled')")
        check('Open ⏷: Open collage… greyed until a folder is open; then the picker and tray',
              [first, await shown(), await pg.is_disabled('#open-collage')], [[False, True], [False, True, True], False])
        check('no collages saved in it: no dialog, a new collage, Untitled', [await pg.is_visible('#collage-dialog'), await name()], [False, ['Untitled', 'Untitled – trip']])
        folders = lambda: pg.evaluate("[...document.querySelectorAll('.folder')].map(folder => [folder.textContent, folder.matches('.open')])")
        check('the folder’s own photos, open; its subfolder folded; HEIC left out, its folder says so and its tooltip how to convert, no notice',
              [await folders(), 'save them as JPEG' in await pg.get_attribute('.folder >> nth=0', 'title'), await pg.is_visible('#notice')],
              [[['trip · 1 HEIC not shown', True], ['trip/party', False]], True, False])
        check('the picker has the 10 photos; a new collage has just the Getting started card; tray empty',
              [await pg.locator('.tile').count(), await pg.evaluate("collageCards().map(card => card.name)"), await in_tray(), await unsaved()],
              [10, ['Getting started'], [], False])
        for _ in range(2): await pg.locator('.card.html-card').hover(); await pg.locator('.card.html-card .x-btn').click(); await settle()   # × to the tray, × out of it
        await pg.wait_for_function("[...picks.querySelectorAll('.tile')].every(tile => tile.firstChild.width > 0)")   # thumbnails drawn

        # ── Picker ──
        await tile(1).click(); await tile(10).click(modifiers=['Shift'])
        check('Shift-click selects a range', await pg.text_content('#count'), '10 photos · 10 selected')
        box = await pg.locator('main').bounding_box(); middle = (box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
        await pg.evaluate("dragLimit = 3")
        badge = await drag(tile(1), *middle, during=lambda: pg.text_content('#badge'))
        check('more than the limit: the count says so, nothing is dropped', [badge, await rows()], ['10 photos – select 3 or fewer', []])
        await pg.evaluate("dragLimit = 50")
        await drag(tile(1), *middle)
        check('the selection dragged in: all 10 in rows, marked used in the picker', [sorted(sum(await rows(), [])), await used()], [list(range(1, 11)), 'u' * 10])
        shown_tiles = lambda: pg.evaluate("[...picks.querySelectorAll('.tile')].filter(tile => tile.checkVisibility()).length")
        check('Show used (off to start): none shown, none left selected; the count says how many are used',
              [await shown_tiles(), await pg.text_content('#count')], [0, '10 photos · 10 used'])
        await pg.click('#show-used')
        check('…on: all 10 shown', await shown_tiles(), 10)
        columns = lambda: pg.evaluate("getComputedStyle(picks).gridTemplateColumns.split(' ').map(parseFloat)")
        async def divider_by(dx, alt=False):
            box = await pg.locator('#divider').bounding_box()
            if alt: await pg.keyboard.down('Alt')
            await drag_by(box['x'] + 4, box['y'] + 200, dx, 0)
            if alt: await pg.keyboard.up('Alt')
            return await columns()
        start = await columns(); wide = await divider_by(-200)
        check('the picker: 2 photos on a line to start; the divider dragged wider, 3 on a line', [len(start), len(wide)], [2, 3])
        small = await divider_by(200, alt=True); fewer = await divider_by(60)
        check('Option-dragged back: still 3 on a line, smaller; then dragged narrower, 2 on a line (1 at the first size)',
              [len(small), small[0] < wide[0], len(fewer)], [3, True, 2])
        box = await pg.locator('#divider').bounding_box(); await pg.mouse.move(box['x'] + 4, box['y'] + 200); await pg.mouse.down()
        await pg.mouse.move(box['x'] - 20, box['y'] + 200, steps=3); await pg.keyboard.down('Alt')
        await pg.mouse.move(box['x'] - 120, box['y'] + 200, steps=5); await pg.mouse.up(); await pg.keyboard.up('Alt'); await settle()
        mid = await columns()
        check('Option pressed during the drag: from then on, as many on a line, bigger', [len(mid), mid[0] > fewer[0] + 30], [2, True])
        least = await divider_by(1000)
        check('dragged far narrower: 1 on a line, no smaller than Option set it, not cut off',
              [len(least), round(least[0]) >= round(mid[0]), await pg.evaluate("picks.scrollWidth <= picks.clientWidth")], [1, True, True])
        await pg.locator('#divider').dblclick(); await settle()
        check('double-click the divider: back to 2 on a line at 100 px, as it opens, and kept so',
              [len(await columns()), await pg.evaluate("[document.body.style.cssText, localStorage.sizes]")], [2, ['', '']])

        # ── The collage: rows fill the width, all cards in a row one height; its width ──
        even = await pg.evaluate("""[...collage.children].every(row => { const cards = [...row.children].map(card => card.getBoundingClientRect());
            return new Set(cards.map(box => Math.round(box.height))).size === 1
                && Math.round(cards.at(-1).right - cards[0].left) === Math.round(row.getBoundingClientRect().width) })""")
        check('every row fills the width, its cards one height', even, True)
        widths = []
        for w in (1400, 2000):
            await pg.set_viewport_size({'width': w, 'height': 900}); await settle()
            widths.append(await pg.evaluate("[collage.offsetWidth, +(collage.getBoundingClientRect().width / space.clientWidth).toFixed(3)]"))
        await pg.set_viewport_size({'width': 1200, 'height': 900}); await settle()
        check('collage width: 1000 px while the space is 1000–1200 px, then 1/1.2 of it', [widths[0][0], widths[1][1]], [1000, 0.833])

        # ── Moving cards ──
        ghost = lambda: pg.evaluate("[$('ghost').offsetHeight, +($('ghost').offsetWidth / $('ghost').offsetHeight).toFixed(2)]")
        tall = round((await card(5).bounding_box())['height'])
        seen = await drag_onto(1, 5, during=lambda: asyncio.gather(marker(), ghost()))
        row = next(row for row in await rows() if 5 in row)
        check('beside 5: a bar as tall as 5, a small copy following; then 1 is right after 5, the copy gone',
              [*seen, row[row.index(5) + 1], await pg.evaluate("!$('ghost')")], [f'down {tall}', [80, 1.5], 1, True])
        box = await card(2).bounding_box(); wide = round((await pg.locator('#collage > .row').first.bounding_box())['width'])
        seen = await drag(card(4), box['x'] + box['width'] / 2, box['y'] + box['height'] - 3)
        before = await rows(); i = next(i for i, row in enumerate(before) if 2 in row)
        check('the very bottom of 2: a bar across the collage; then 4 alone in a new row there', [seen, before[i + 1]], [f'across {wide}', [4]])

        # ── Stacks: 4 dropped under 2 makes them a stack, and the rest of the row spans its two rows ──
        # Every row, at any depth: everything in it one height, from its left edge to its right
        aligned = lambda: pg.evaluate("""[...collage.querySelectorAll('.row')].every(row => { const r = row.getBoundingClientRect(), boxes = [...row.children].map(el => el.getBoundingClientRect());
            return boxes.every(b => Math.abs(b.top - r.top) < 1 && Math.abs(b.bottom - r.bottom) < 1) && Math.abs(boxes[0].left - r.left) < 1 && Math.abs(boxes.at(-1).right - r.right) < 1 })""")
        plain = await layout(); box = await card(2).bounding_box()
        seen = await drag(card(4), box['x'] + box['width'] / 2, box['y'] + box['height'] - 40)
        check('40 px into the bottom of 2: a bar as wide as 2; then 2 and 4 stacked; the row’s photos as tall as the stack, all filling the width',
              [seen, any([[2], [4]] in row for row in await rows()), await aligned()], [f'across {round(box["width"])}', True, True])
        box = await card(4).bounding_box(); tall = round((await pg.locator('#collage > .row:has(> .stack)').bounding_box())['height'])
        seen = await drag(card(5), box['x'] + box['width'] - 3, box['y'] + box['height'] / 2)
        row = next(row for row in await rows() if [[2], [4]] in row)
        check('the right edge of 4 (the stack’s edge): a bar the whole row’s height; then 5 right after the stack, as tall',
              [seen, row[row.index([[2], [4]]) + 1], await aligned()], [f'down {tall}', 5, True])
        b2, b4, b5 = [await card(n).bounding_box() for n in (2, 4, 5)]
        await drag_by(b2['x'] + b2['width'] / 2, (b2['y'] + b2['height'] + b4['y']) / 2, 0, 30)
        a2, a4, a5 = [await card(n).bounding_box() for n in (2, 4, 5)]
        check('the edge between 2 and 4, in the stack, dragged 30 px down: 2 that much taller, 4 shorter; 5 beside them as it was',
              [round(a2['height'] - b2['height']), round(b4['height'] - a4['height']), same_box(a5, b5)], [30, 30, True])
        await press('ControlOrMeta+z')
        stacked = await layout(); await press('ControlOrMeta+z'); await press('ControlOrMeta+Shift+z'); redone = await layout()
        await press('ControlOrMeta+z'); await press('ControlOrMeta+z')
        check('undo and redo bring the stack back exactly (as Save would); two ⌘Z: the plain rows again',
              [redone == stacked, '"stack"' in stacked, await layout() == plain], [True, True, True])
        await pg.evaluate("collage.children[1].scrollIntoView({ block: 'center' })"); await settle(); top = await rows(); n = top[0][-1]; box = await card(n).bounding_box()
        x, y = box['x'] + box['width'] / 2, box['y'] + box['height']
        await pg.mouse.move(x, y - 9); photo_edge = await marker(); await pg.mouse.move(x, y + 5); row_edge_lit = await marker()
        below = await pg.locator('#collage > .row').nth(1).bounding_box()
        await drag_by(x, y - 9, 0, below['y'] + below['height'] + 2 - y + 9); spanned = await rows()
        # Stacks in stacks: 5 beside 4 in 3's stack, then 1 on the top of 5; the row under 1 (two stacks in) resized
        await drag_onto(5, 4, fx=0.9); await drag_onto(1, 5, fx=0.5, fy=0.1); nested = (await rows())[0]
        box1 = await card(1).bounding_box(); await drag_by(box1['x'] + box1['width'] / 2, box1['y'] + box1['height'] + 1, 0, 20)
        grew = round((await card(1).bounding_box())['height'] - box1['height']); lined_up = await aligned()
        await drag_onto(6, n, fx=0.5, fy=0.9); two_stacks = (await rows())[0]   # under the spanning photo
        text = await layout(); await press('ControlOrMeta+z'); await press('ControlOrMeta+Shift+z'); redone = await layout() == text
        check('stacks in stacks: 1 on the top of 5 in a stack’s row stacks with just 5; the row under 1 resizes, all still lined up; '
              '6 under the spanning photo: two stacks side by side; undo/redo exact',
              [nested, grew, lined_up, two_stacks, await aligned(), redone],
              [[[[2], [4, [[1], [5]]]], n], 20, True, [[[2], [4, [[1], [5]]]], [[n], [6]]], True, True])
        for _ in range(4): await press('ControlOrMeta+z')
        tall = await card(n).bounding_box(); above = await pg.locator('#collage .stack > .row').first.bounding_box()
        await drag_by(x, tall['y'] + tall['height'] - 9, 0, above['y'] + above['height'] + 2 - (tall['y'] + tall['height'] - 9))
        await pg.evaluate("main.scrollTo(0, 0)")
        check('hover: 9 px up in the last photo of a row, its own edge lit; on the border, the whole row’s; '
              'its edge dragged to the next row’s edge: it spans both; back up to the line between them: the plain rows again',
              [photo_edge, row_edge_lit, spanned[0], await layout() == plain],
              [f'across {round(box["width"])}', f'across {wide}', [[top[0][:-1], top[1]], n], True])
        i = next(i for i in range(1, len(top)) if len(top[i]) > 1); m = top[i][-1]   # the last photo of a row of two or more
        await pg.evaluate(f"collage.children[{i - 1}].scrollIntoView(); main.scrollBy(0, -60)"); await settle()
        box = await card(m).bounding_box(); x, y = box['x'] + box['width'] / 2, box['y'] + 9
        await pg.mouse.move(x, y); photo_edge = await marker(); above = await pg.locator('#collage > .row').nth(i - 1).bounding_box()
        await drag_by(x, y, 0, above['y'] - 2 - y); spanned = await rows()
        tall = await card(m).bounding_box(); below = await pg.locator('#collage .stack > .row').last.bounding_box()
        await drag_by(x, tall['y'] + 9, 0, below['y'] - 2 - (tall['y'] + 9))
        await pg.evaluate("main.scrollTo(0, 0)")
        check('its top edge too: 9 px down in the last photo of a row, lit; dragged to the top of the row above: '
              'it spans both; back down to the line between them: the plain rows again',
              [photo_edge, spanned[i - 1], await layout() == plain], [f'across {round(box["width"])}', [[top[i - 1], top[i][:-1]], m], True])

        # ── Spanning in all four directions, from any depth: a photo's own left or right edge spans columns ──
        async def arrange(spec):   # the collage as rows of these photos (a list in a row: a stack of rows), as rows() gives it
            await pg.evaluate("""spec => { const c = n => collageCards().find(card => card.name === `./photo ${n}.jpg`);
                const plan = rows => rows.map(row => row.map(item => Array.isArray(item) ? { stack: plan(item) } : entry(c(item))));
                restore({ ...JSON.parse(layout()), rows: plan(spec) }); }""", spec); await settle()
        async def pull(n, side, to_n, to_side):   # photo n's own edge (9 px in) to photo to_n's edge
            box, to = await card(n).bounding_box(), await card(to_n).bounding_box()
            x, y = {'left': box['x'] + 9, 'right': box['x'] + box['width'] - 9}.get(side, box['x'] + box['width'] / 2), \
                   {'top': box['y'] + 9, 'bottom': box['y'] + box['height'] - 9}.get(side, box['y'] + box['height'] / 2)
            edge = {'left': to['x'], 'right': to['x'] + to['width'], 'top': to['y'], 'bottom': to['y'] + to['height']}[to_side]
            await pg.mouse.move(x, y); lit = await pg.evaluate("[...document.body.classList].filter(c => c === 'ns' || c === 'ew').join()")
            await drag_by(x, y, edge - x if side in ('left', 'right') else 0, edge - y if side in ('top', 'bottom') else 0)
            return lit
        await arrange([[[[1], [2]], 3, 9], [4, 5, 6], [7, 8]])
        await pg.mouse.move((await card(5).bounding_box())['x'] + 9, (await card(5).bounding_box())['y'] + 40)
        mid_row = await pg.evaluate("document.body.classList.contains('ew')")
        lit = await pull(1, 'right', 3, 'right'); across = await rows()
        check('a column’s top photo: its right edge lit ↔ (not a photo in the middle of a row); pulled across the next column: '
              'it spans both, the one under it beside it', [mid_row, lit, across], [False, 'ew', [[[[1], [2, 3]], 9], [4, 5, 6], [7, 8]]])
        await pull(1, 'right', 2, 'right')
        check('…pulled back to the line between them: as it was', await rows(), [[[[1], [2]], 3, 9], [4, 5, 6], [7, 8]])
        await arrange([[9, 3, [[1], [2]]], [4, 5, 6], [7, 8]]); await pull(1, 'left', 3, 'left')
        check('the same leftwards', await rows(), [[9, [[1], [3, 2]]], [4, 5, 6], [7, 8]])
        await arrange([[1], [2, 3], [4, 5, 6], [7, 8, 9]]); await pull(1, 'right', 2, 'right')
        check('a photo as wide as the collage, its right edge pulled in to the line between the two under it: it spans just the first',
              await rows(), [[[[1], [2]], 3], [4, 5, 6], [7, 8, 9]])
        await arrange([[1, 2, 3], [[[4], [5]], [[6], [7]]], [8, 9]]); arranged = await layout()
        lit = await pull(6, 'top', 1, 'top'); pulled_up = await rows(); await press('ControlOrMeta+z')
        check('the top photo of a column beside a stack: its top edge lit ↕; pulled up a row: the whole column spans it; one ⌘Z undoes it',
              [lit, pulled_up, await layout() == arranged], ['ns', [[[[1, 2, 3], [4], [5]], [[6], [7]]], [8, 9]], True])
        await pg.evaluate("text => restore(JSON.parse(text))", plain); await settle()

        # ── Zooming in a card ──
        box = await card(3).bounding_box(); shape = await aspect(3)
        await pg.mouse.move(box['x'] + box['width'] * 0.3, box['y'] + box['height'] * 0.3)
        await pg.keyboard.down('Alt'); await pg.mouse.wheel(0, -300); await pg.keyboard.up('Alt'); await settle()
        zoomed = await crop(3)
        check('Option-scroll zooms in; the card keeps its shape', [zoomed['w'] < 0.6, await aspect(3)], [True, shape])
        await option_drag(3, -60, 0)
        check('Option-drag pans the photo; the card stays put', [(await crop(3))['x'] > zoomed['x'], await rows()], [True, before])
        w = (await crop(3))['w']; await pg.mouse.wheel(0, 100); await settle()
        check('plain scrolling doesn’t zoom', (await crop(3))['w'], w)

        # ── Cropping: square photo 7 to a 2.5:1 strip, with the bottom and top grips ──
        await card(7).dblclick(); await pg.wait_for_selector('#cropper[open]')
        for edge, dy in (('s', -0.3), ('n', 0.3)):
            grip = await pg.locator(f'#crop-box [data-grip={edge}]').bounding_box(); photo = await pg.locator('#photo').bounding_box()
            x, y = grip['x'] + grip['width'] / 2, grip['y'] + grip['height'] / 2
            await pg.mouse.move(x, y); await pg.mouse.down(); await pg.mouse.move(x, y + dy * photo['height'], steps=5); await pg.mouse.up()
        await pg.click('#done'); await settle()
        check('the card takes the crop’s shape', round(await aspect(7), 1), 2.5)
        await card(7).dblclick(); await pg.click('#whole'); await pg.click('#cancel')
        check('Whole photo, then Cancel: the crop is kept', round(await aspect(7), 1), 2.5)
        await tile(7).dblclick(); await pg.wait_for_selector('#cropper.preview[open]')
        previewed = [await pg.evaluate("$('photo').src") == await card(7).evaluate("card => card.firstChild.src"),
                 await pg.evaluate("[...$('cropper').querySelectorAll('button')].some(b => b.checkVisibility())")]
        await pg.mouse.click(5, 5); await settle()
        check('picker photo 7 double-clicked: its card’s copy, no buttons; a click outside closes it', [*previewed, await pg.locator('#cropper[open]').count()], [True, False, 0])
        await card(7).dblclick(); await pg.wait_for_selector('#cropper[open]'); await pg.mouse.click(5, 5); await settle()
        check('the crop editor after it: buttons back; a click outside doesn’t close it', [await pg.locator('#done').is_visible(), await pg.locator('#cropper[open]').count()], [True, 1])
        await pg.click('#cancel')

        # ── Border and colour, Tray, Export ──
        await pg.fill('#border', '20'); await pg.dispatch_event('#border', 'input')
        await pg.evaluate("$('color').value = '#cc2222'; $('color').dispatchEvent(new Event('input'))")
        check('border 20 = 2% of the collage’s width', await border_share(), 0.02)
        await remove(4)
        check('× takes 4 out to the tray; its emptied row goes', [4 in sum(await rows(), []), len(await rows()), await in_tray()], [False, len(before) - 1, [4]])
        async with pg.expect_download() as download: await pg.click('#export')
        check('Export downloads collage.jpg', (await download.value).suggested_filename, 'collage.jpg')

        # ── Saving ──
        check('changes to save', await unsaved(), True)
        await pg.click('#save-btn'); await pg.click('#save'); await pg.wait_for_selector('#collage-dialog[open]'); asked = await pg.is_visible('#new-name')
        await pg.fill('#new-name', 'Take 1'); await pg.press('#new-name', 'Enter'); await pg.wait_for_function("!unsaved()")
        check('Save on a new collage asks its name (Enter saves); then the readout and the tab show it', [asked, await name()], [True, ['Take 1', 'Take 1 – trip']])
        text = await pg.evaluate("async () => (await (await dir.getFileHandle('Take 1.pzc.json')).getFile()).text()")
        saved = json.loads(text)
        check('Take 1.pzc.json holds the layout: rows, crops (and own crops), border share, colour, tray',
              [text == await layout(), 'frame' in saved['rows'][0][0], saved['border'], saved['color'], [c['name'] for c in saved['tray']]],
              [True, True, 0.02, '#cc2222', ['./photo 4.jpg']])
        await pg.evaluate("main.scrollTo(0, 0)"); await drag_onto(3, 2, fx=0.1)
        await pg.evaluate("$('border').value = 6; $('border').oninput(); $('border').onchange()")
        await open_folder(); await open_collage('Take 1.pzc.json')
        check('reopening asks about the unsaved changes', 'aren’t saved' in await pg.evaluate("window.asked || ''"), True)
        check('…then the folder’s collages to choose from; Take 1: exactly as saved', await layout() == text, True)

        # ── Collage files: Save as, another opened, one deleted, a new one ──
        await pg.evaluate("$('border').value = 12; $('border').oninput(); $('border').onchange()")
        await save_as('Take 2'); take2 = await layout()
        await open_collage_menu(); listed = await pg.evaluate("[...$('collage-list').children].map(line => line.firstChild.textContent)")
        await open_collage('Take 1.pzc.json')
        check('Save as Take 2; Open collage… lists both; Take 1 opened: its layout, not Take 2’s',
              [listed, await layout() == text, take2 != text, await name()], [['Take 1', 'Take 2'], True, True, ['Take 1', 'Take 1 – trip']])
        await save_as('Take 3'); await open_collage_menu(); await open_collage('Take 1.pzc.json'); await open_collage_menu()
        deletable = await pg.evaluate("[...$('collage-list').children].map(choice => choice.querySelector('.delete') ? '×' : '')")
        await pg.hover('#collage-list > div:nth-child(3)'); await pg.click('#collage-list > div:nth-child(3) .delete')
        await pg.wait_for_function("$('collage-list').children.length === 2")
        files = await pg.evaluate("(async () => { const f = []; for await (const n of dir.keys()) if (n.endsWith('.pzc.json')) f.push(n); return f.sort(); })()")
        check('Open collage…: × on each but the open one; × on Take 3 deletes it, from the list and the folder',
              [deletable, await pg.evaluate("[...$('collage-list').children].map(line => line.firstChild.textContent)"), files],
              [['', '×', '×'], ['Take 1', 'Take 2'], ['Take 1.pzc.json', 'Take 2.pzc.json']])
        await pg.keyboard.press('Escape')
        await open_collage_menu(); await pg.click('#collage-dialog button[value="new"]'); await pg.wait_for_function("$('readout').children[1]?.textContent === 'Untitled'")
        new = json.loads(await layout())
        check('New collage: the Getting started card, the border, colour and size as at first, nothing in the tray',
              [[c['name'] for row in new['rows'] for c in row], new['border'], new['color'], new['size'], new['tray']],
              [['Getting started'], 0.006, '#ffffff', {'width': 3000}, []])
        await open_collage_menu(); await open_collage('Take 1.pzc.json')

        # ── The same layout at any window width ──
        proportions = lambda: pg.evaluate("(box => [+(parseFloat(getComputedStyle(collage).paddingTop) / box.width).toFixed(4), box.height / box.width])(collage.getBoundingClientRect())")
        wide = await proportions()
        await pg.set_viewport_size({'width': 640, 'height': 900}); await settle()
        narrow = await proportions()
        await pg.set_viewport_size({'width': 1200, 'height': 900}); await settle()
        check('a narrow window: the same border share and proportions', [narrow[0], abs(narrow[1] - wide[1]) < 0.003], [wide[0], True])

        # ── Row height: the row with 6 (the whole photo) and 7 (the strip) ──
        await card(7).scroll_into_view_if_needed()
        i = next(i for i, row in enumerate(await rows()) if 7 in row)
        sizes = lambda: pg.evaluate(f"""i => Object.fromEntries([...collage.children[i].children].map(card => {{
            const box = card.getBoundingClientRect(); return [({NUMBER})(card), {{ w: box.width, h: box.height, crop: card.crop }}] }}))""", i)
        start = await sizes()
        x, y = await row_edge(i); await pg.mouse.move(x, y); await pg.mouse.down(); await pg.mouse.move(x, y + 80, steps=5)
        labels = dict(await pg.evaluate("[...document.querySelectorAll('.card[data-size]')].map(card => [card.name, card.dataset.size])"))
        await pg.mouse.up(); await settle(); taller = await sizes(); await card(7).hover()
        check('while it’s dragged, every card in the row gives its size (only those); after, none; the same in its tooltip, above its name',
              [sorted(labels), await pg.locator('.card[data-size]').count(), await card(7).get_attribute('title')],
              [sorted(f'./photo {k}.jpg' for k in start), 0, f"{labels['./photo 7.jpg']}\n./photo 7.jpg"])
        check('the edge under a row, dragged down: every card 80 px taller, same widths',
              [round(taller[k]['h'] - start[k]['h']) for k in start] + [all(abs(taller[k]['w'] - start[k]['w']) < 1 for k in start)], [80] * len(start) + [True])
        strip, taller_strip, whole = start['7']['crop'], taller['7']['crop'], taller['6']['crop']
        check('…the strip shows more below, its top kept; the whole photo zooms in to fill',
              [taller_strip['h'] > strip['h'], round(taller_strip['y'], 4) == round(strip['y'], 4), round(taller_strip['w'], 4) == round(strip['w'], 4),
               whole['h'], whole['w'] < 1], [True, True, True, 1, True])
        await resize_row(i, -160); shorter = (await sizes())['6']['crop']
        check('dragged up: shorter, trimming the bottom, its top and width kept', [shorter['h'] < 1, shorter['y'], round(shorter['w'], 4) == round(whole['w'], 4)], [True, 0, True])
        check('a resize leaves the photos’ own crops alone', [await own_crop(6), await own_crop(7)], [False, False])
        await resize_row(i, 120); await option_drag(6, 0, -30)   # 6 panned by hand: that's its own crop now
        panned = await crop(6)
        await pg.mouse.dblclick(*await row_edge(i)); await settle()
        check('double-click the edge: back to the photos’ own crops (6 as panned)', [await own_crop(7), round(await aspect(7), 1), await crop(6) == panned], [True, 2.5, True])

        # ── The line between the first two in that row: dragged right, the first wider, the second narrower ──
        a, b = (await rows())[i][:2]
        box = await card(a).bounding_box(); x, y = box['x'] + box['width'] + 1, box['y'] + box['height'] / 2
        await pg.mouse.move(x, y); lit = [await marker(), await pg.evaluate("document.body.classList.contains('ew')")]
        start, tall = await sizes(), await pg.evaluate("collage.offsetHeight")
        await drag_by(x, y, 40, 0); after = await sizes()
        check('the line between two side by side: lit, ↔; dragged 40 px: one 40 wider, the other 40 narrower; heights and the collage’s kept',
              [lit[0].startswith('down'), lit[1], round(after[str(a)]['w'] - start[str(a)]['w']), round(after[str(b)]['w'] - start[str(b)]['w']),
               all(abs(after[k]['h'] - start[k]['h']) < 0.5 for k in start), await pg.evaluate("collage.offsetHeight") == tall],
              [True, True, 40, -40, True, True])
        left, right = lambda c: round(c['x'], 4), lambda c: round(c['x'] + c['w'], 4)
        middle = lambda c: round(c['x'] + c['w'] / 2, 4)
        crops = [after[str(n)]['crop'] for n in (a, b)]
        check('…it slides over them: the first’s left side kept, the second’s right side',
              [left(crops[0]), right(crops[1])], [left(start[str(a)]['crop']), right(start[str(b)]['crop'])])
        await pg.keyboard.down('Alt'); await drag_by(x + 40, y, -20, 0); await pg.keyboard.up('Alt'); centred = await sizes()
        grew = centred[str(b)]['crop']
        check('…with Option held: both keep their centres (unless the photo has no more on one side)',
              [middle(centred[str(a)]['crop']), middle(grew) == middle(crops[1]) or left(grew) == 0 or right(grew) == 1], [middle(crops[0]), True])
        await pg.mouse.dblclick(x + 20, y); await settle()
        check('double-click it: both show their own crops', [await own_crop(a), await own_crop(b)], [True, True])

        # ── Size: 2560 × 1440, then Fit height ──
        await pg.fill('#size-w', '2560'); await pg.fill('#size-h', '1440'); await pg.dispatch_event('#size-h', 'change'); await settle()
        readout = lambda: pg.evaluate("[...$('readout').children].map(span => span.textContent)")
        off = await readout(); before = await layout()
        await pg.click('#fit-height'); await settle()
        fitted = [await readout(), json.loads(await layout())['size']]
        await press('ControlOrMeta+z')
        n = await pg.locator('#collage .card').count()
        check('a size of 2560 × 1440: the readout says how many photos, the collage’s name, and how far off; Fit height makes it exact; ⌘Z undoes the fit',
              [off[:2], off[2].startswith('2560 × ') and ' too ' in off[2], *fitted, await layout() == before],
              [[f'{n} photos', 'Take 1'], True, [f'{n} photos', 'Take 1', '2560 × 1440 px ✓'], {'width': 2560, 'height': 1440}, True])

        # ── Zooming the collage: Option + scroll beside it, out as far as it goes, then back in ──
        width = lambda: pg.evaluate("collage.getBoundingClientRect().width"); full = await width(); before = await layout()
        box = await pg.locator('main').bounding_box(); await pg.mouse.move(box['x'] + 10, box['y'] + box['height'] / 2)
        await pg.keyboard.down('Alt'); await pg.mouse.wheel(0, 3000); await settle()
        out = [await width() < full, await pg.evaluate("collage.getBoundingClientRect().height <= main.clientHeight - 48 + 1")]
        await pg.mouse.wheel(0, -3000); await pg.keyboard.up('Alt'); await settle()
        check('Option + scroll beside the collage: smaller, no smaller than the whole of it in view; back to full width; not an undo step',
              [*out, round(await width()) == round(full), await layout() == before], [True, True, True, True])

        # ── Tray ──
        await card(1).scroll_into_view_if_needed()
        await drag_onto(4, 1, fx=0.1)
        check('from the tray into a row, before 1', [next(row for row in await rows() if 1 in row), await in_tray()], [[5, 4, 1], []])
        await remove(1); await card(6).scroll_into_view_if_needed()
        check('a card dragged onto the tray lights it up; most recent first', [await to_tray(card(6)), await in_tray()], ['tray', [6, 1]])
        before = await layout()
        check('one dragged from the tray and let go over it: not lit, it stays put, nothing to undo',
              [await to_tray(card(1)), await in_tray(), await layout() == before], ['', [6, 1], True])
        await remove(6)
        check('× in the tray clears a photo: no longer dimmed in the picker', [await in_tray(), await used()], [[1], 'uuuuu-uuuu'])
        await tile(1).click(); await tile(10).click(modifiers=['Shift'])
        check('Shift-click selects a range of the photos not in use', await pg.evaluate("selected().map(tile => tile.name)"), ['./photo 6.jpg'])
        await card(5).scroll_into_view_if_needed(); box = await card(5).bounding_box(); before = await layout()
        seen = await drag(tile(6), box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
        replaced = [seen, next(row for row in await rows() if 6 in row), await in_tray()]
        await press('ControlOrMeta+z'); undone = await layout() == before; await press('ControlOrMeta+Shift+z')
        check('from the picker onto the middle of 5: a ring; 6 takes its place, 5 to the tray; one ⌘Z undoes it',
              [*replaced, undone], ['ring', [6, 4], [5, 1], True])
        await to_tray(tile(6))
        check('from the picker to the tray', [await in_tray(), await used()], [[6, 5, 1], 'u' * 10])
        # The tray's photos: their heights, and their tops (all the same: one row)
        tray_sizes = lambda: pg.evaluate("['offsetHeight', 'offsetTop'].map(k => [...new Set([...tray.children].map(card => card[k]))])")
        box = await pg.locator('#tray-edge').bounding_box(); x, y = box['x'] + 300, box['y'] + 4
        await drag_by(x, y, 0, -60); taller = await tray_sizes()
        await drag_by(x, y - 60, 0, -5000); tallest = await tray_sizes()
        check('dragging the tray’s top edge: its photos 60 px taller, still one row; at most 40% of the window',
              [taller[0], len(taller[1]), tallest[0]], [[150], 1, [360]])
        check('…kept in the browser for next time, with the picker’s sizes', await pg.evaluate("localStorage.sizes === document.body.style.cssText"), True)
        await pg.locator('#tray-edge').dblclick(); await settle()
        check('double-click the tray’s top edge: back to 90 px, and kept so',
              [(await tray_sizes())[0], await pg.evaluate("localStorage.sizes")], [[90], ''])
        in_tray_selected = lambda: pg.evaluate(f"selected(tray).map({NUMBER})")
        await card(6).click(); await card(1).click(modifiers=['ControlOrMeta'])
        await card(4).scroll_into_view_if_needed(); before = await layout()
        seen = await drag_onto(6, 4, during=lambda: pg.evaluate("$('badge').hidden ? '' : $('badge').textContent"))
        moved = [seen, next(row for row in await rows() if 4 in row), await in_tray()]
        await press('ControlOrMeta+z')
        check('⌘-click selects in the tray; dragging one takes the selection, its count following; one ⌘Z undoes it',
              [*moved, await layout() == before], ['2 photos', [4, 6, 1], [5], True])
        await card(5).click(); await card(1).click(modifiers=['Shift']); await remove(1); removed = await in_tray()
        await press('ControlOrMeta+z')
        check('Shift-click selects a range in the tray; × on one removes the selection', [removed, await in_tray()], [[6], [6, 5, 1]])
        await press('Escape')
        check('Esc clears the tray’s selection', await in_tray_selected(), [])

        # ── Undo and redo, ⌘S ──
        first = (await rows())[0][0]; await card(first).scroll_into_view_if_needed(); before = await layout()
        await drag_onto(6, first); after = await layout()
        await press('ControlOrMeta+z'); undone = await layout()
        await press('ControlOrMeta+Shift+z')
        check('⌘Z undoes a move, ⇧⌘Z redoes it', [undone == before, await layout() == after], [True, True])
        last = sum(await rows(), [])[-1]; await card(last).scroll_into_view_if_needed(); await remove(last)
        await pg.evaluate("main.scrollTo(0, 0)"); await press('ControlOrMeta+z')
        in_view = await card(last).evaluate("card => { const r = card.getBoundingClientRect(), m = main.getBoundingClientRect(); return r.top >= m.top - 1 && r.bottom <= m.bottom + 1 }")
        check('scrolled to the top, ⌘Z of a change at the bottom: the view goes to it (not left at the top)',
              [await pg.evaluate("main.scrollHeight > main.clientHeight * 1.5"), in_view, await layout() == after], [True, True, True])
        await pg.evaluate("main.scrollTo(0, 0)")   # back where the checks below expect it
        box = await card(first).bounding_box(); await pg.mouse.move(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
        await pg.keyboard.down('Alt'); await pg.mouse.wheel(0, -100); await pg.mouse.wheel(0, -100); await pg.keyboard.up('Alt'); await settle()
        await press('ControlOrMeta+z')
        check('one ⌘Z undoes a whole zoom gesture', await layout() == after, True)
        await pg.fill('#border', '5'); await press('ControlOrMeta+z')
        check('⌘Z undoes a border change', [await pg.input_value('#border'), await border_share()], ['20', 0.02])
        placed = sum(await rows(), [])
        await pg.click('#tray-btn'); await pg.click('#all-to-tray'); await settle()
        check('Tray ▸ All to tray: the collage, in order, at the front of the tray; the item off',
              [await rows(), (await in_tray())[:len(placed)], await pg.is_disabled('#all-to-tray')], [[], placed, True])
        await press('ControlOrMeta+z')
        check('…one ⌘Z brings the collage back', await layout() == after, True)
        await pg.click('#tray-btn'); await pg.click('#clear-tray'); await settle()
        cleared = [await in_tray(), await pg.is_disabled('#clear-tray'), len(await rows()) > 0]
        await press('ControlOrMeta+z')
        check('Tray ▸ Clear tray: the tray empty, the collage kept; one ⌘Z brings it back', [*cleared, await layout() == after], [[], True, True, True])
        trayed = await in_tray(); await pg.click('#tray-btn'); await pg.click('#all-to-collage'); await settle()
        moved = [await in_tray(), sum(await rows(), [])[-len(trayed):]]
        await press('ControlOrMeta+z')
        check('Tray ▸ All to collage: the tray, in its order, at the end of the collage; one ⌘Z undoes it', [*moved, await layout() == after], [[], trayed, True])
        await press('ControlOrMeta+s'); await pg.wait_for_function("!unsaved()")
        check('⌘S saves', await unsaved(), False)
        await pg.evaluate("main.scrollTo(0, 0)"); was = await rows(); a, b = was[1][0], was[0][0]
        seen = await drag_onto(a, b, fx=0.5)
        check('a card onto the middle of another: a ring round it; then the two swap places',
              [seen, await rows()], ['ring', [[{a: b, b: a}.get(n, n) for n in row] for row in was]])

        # ── Cursor ──
        await card(first).hover(); cursor = lambda: card(first).evaluate("card => getComputedStyle(card).cursor")
        grab = await cursor(); await pg.keyboard.down('Alt'); move = await cursor(); await pg.keyboard.up('Alt')
        check('an open hand over a card; move arrows while Option is held', [grab, move], ['grab', 'move'])

        # ── ↻: a photo added, one in the collage removed, another edited (now 600×1200) ──
        edited, gone = placed[0], placed[1]
        where = lambda el: el.evaluate("el => { const r = el.getBoundingClientRect(), c = collage.getBoundingClientRect(); return [r.x - c.x, r.y - c.y, r.width, r.height].map(Math.round) }")   # in the collage
        was = await where(card(gone))
        await pg.evaluate("""async ([edited, gone]) => {
          const write = async (name, w, h) => { const file = await (await dir.getFileHandle(name, {create:true})).createWritable();
            const canvas = new OffscreenCanvas(w, h); canvas.getContext('2d').fillRect(0, 0, w, h);
            await file.write(await canvas.convertToBlob({type:'image/jpeg'})); await file.close(); };
          await write('photo 11.jpg', 800, 600); await write(`photo ${edited}.jpg`, 600, 1200); await dir.removeEntry(`photo ${gone}.jpg`);
        }""", [edited, gone])
        await pg.click('#refresh'); await pg.wait_for_function("$('readout').dataset.said?.startsWith('Read')"); await settle()
        check('↻ says what changed', await pg.evaluate("$('readout').dataset.said"), 'Read the folder again: 1 new, 1 removed, 1 redrawn')
        note = pg.locator(f'.card[title="./photo {gone}.jpg (missing)"]')
        check('…the new photo in the picker; the removed one gone from it, a note in its place, as big, and the notice says so; the edited one redrawn',
              [await tile(11).count(), await tile(gone).count(), await note.evaluate("card => card.html"), await where(note) == was,
               "1 photo(s) can't be found or read" in await pg.text_content('#notice span'), await card(edited).evaluate("card => card.ratio")],
              [1, 0, f'./photo {gone}.jpg\nis no longer in the folder', True, True, 0.5])
        k = (await in_tray())[-1]; was = await rows(); await note.scroll_into_view_if_needed(); box = await note.bounding_box()
        await drag(card(k), box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
        check('a photo dropped on the note takes its place; the note goes, not to the tray',
              [await note.count(), await rows(), k in await in_tray()],
              [0, [[k if n == gone else n for n in row] for row in was], False])
        check('…the new photo selected, and only it', await pg.evaluate("selected().map(tile => tile.name)"), ['./photo 11.jpg'])

        # ── × on a picker tile: it, or the selection's photos not in use, zapped (in the layout); Show: hidden, ↺ ──
        spare, taken = (await in_tray())[0], placed[2]; await remove(spare)   # out of the tray: no longer in use
        for n in (spare, taken): await tile(n).click(modifiers=['ControlOrMeta'])
        await tile(11).hover(); await tile(11).locator('.x-btn').click(); await settle()
        zapped = [await tile(n).is_visible() for n in (11, spare, taken)]; in_layout = json.loads(await layout())['zapped']
        await pg.click('#show-zapped'); await tile(11).hover(); await tile(11).locator('.x-btn').click(); await settle()
        visible = [await tile(n).is_visible() for n in (11, spare)]
        await press('ControlOrMeta+z'); undone = json.loads(await layout())['zapped']; await pg.click('#show-zapped')
        both = sorted(['./photo 11.jpg', f'./photo {spare}.jpg'])
        check('× on a selected photo in the picker: the selection’s photos not in use zapped, kept in the layout; one in '
              'use stays; Show: hidden, ↺: one shown again; ⌘Z zaps it again; the count says how many',
              [zapped, in_layout, visible, undone, '· 2 hidden' in await pg.text_content('#count')],
              [[False, False, True], both, [True, True], both, True])

        # ── Folders: a subfolder read when opened; Shift-click passes over folder lines; folded, its photos hidden and
        # unselected; ↻ opens the folder of a photo in use ──
        party, tile21 = pg.locator('.folder >> nth=1'), pg.locator('.tile[title="./party/photo 21.jpg"]')
        unread = await tile21.count(); await party.click(); await settle(); opened = await tile21.is_visible()
        await tile21.click(); await tile(taken).click(modifiers=['Shift'])
        across = [await pg.locator('.folder.selected').count(), await pg.evaluate("selected().map(tile => tile.name)")]
        await party.click(); await settle()
        folded = [await tile21.is_visible(), await pg.evaluate("selected().map(tile => tile.name)")]
        await party.click(); await settle(); await press('Escape'); await tile21.scroll_into_view_if_needed(); await to_tray(tile21); await party.click(); await settle()
        await pg.click('#refresh'); await pg.wait_for_function("$('readout').dataset.said?.startsWith('Read')"); await settle()
        check('a subfolder: read when opened; Shift-click across its line leaves the line out; folded, its photo hidden '
              'and unselected; its photo in the tray by its key; ↻ opens its folder again',
              [unread, opened, across[0], './party/photo 21.jpg' in across[1], folded[0], './party/photo 21.jpg' in folded[1],
               '"./party/photo 21.jpg"' in await layout(), await party.evaluate("folder => folder.matches('.open')")],
              [0, True, 0, True, False, False, True, True])

        # ── HTML cards: one made, into the collage, stretched, written in and cropped; Export, Save, reopen, ↻ ──
        html = pg.locator('.card.html-card:not([title$="(missing)"])'); before = await layout(); example = await pg.evaluate("examples.text")
        await pg.click('#html-card-btn'); await pg.click('[data-example=text]'); await settle()
        made_one = [await pg.evaluate("tray.firstChild.name"), await html.evaluate("card => [card.html, card.width, Math.round(card.ratio * 100) / 100]")]
        await press('ControlOrMeta+z'); undone = await layout() == before; await press('ControlOrMeta+Shift+z')
        check('HTML Card ▸ Eg: Text: a card at the front of the tray, with that HTML on a 400 × 300 page; one ⌘Z undoes it',
              [*made_one, undone], ['HTML 1', [example, 400, 1.33], True])
        k = await pg.evaluate(f"({NUMBER})(collageCards()[0])"); await pg.evaluate("main.scrollTo(0, 0)")
        box = await card(k).bounding_box(); await drag(html, box['x'] + box['width'] * 0.9, box['y'] + box['height'] / 2)
        box = await html.bounding_box()
        await drag_by(box['x'] + box['width'] / 2, box['y'] + box['height'] + 3, 0, 300)
        after = await html.bounding_box()
        check('into the collage beside a photo; the edge under it dragged 300 px: 300 taller, as wide',
              [await html.evaluate("card => !!card.closest('#collage')"), round(after['height'] - box['height']), round(after['width'] - box['width'])],
              [True, 300, 0])
        await pg.mouse.dblclick(after['x'] + after['width'] / 2, after['y'] + after['height'] + 3); await settle()
        own = await html.evaluate("card => JSON.stringify(card.crop) === JSON.stringify(card.frame)")
        await press('ControlOrMeta+z')
        check('double-click that edge: back to its own crop, as a photo is', own, True)
        w = await html.evaluate("card => card.crop.w")
        await html.dblclick(); await pg.wait_for_selector('#cropper.html-card[open]')
        drawn = lambda: pg.evaluate("$('layer').src"); was = await drawn()
        await pg.fill('#markup', '<p style="font-size: 60px">Merry Christmas</p>'); typed = await drawn()
        await pg.click('#redraw'); refreshed = await drawn()
        await pg.evaluate("$('html-color').value = '#f6efe0'")
        grip = await pg.locator('#crop-box [data-grip=e]').bounding_box(); photo = await pg.locator('#photo').bounding_box()
        await drag_by(grip['x'] + grip['width'] / 2, grip['y'] + grip['height'] / 2, -0.2 * photo['width'], 0)
        await pg.click('#done'); await settle()
        written = lambda: html.evaluate("card => [card.html, card.color, card.crop.w]")
        done = await written(); await press('ControlOrMeta+z'); undone = await written(); await press('ControlOrMeta+Shift+z')
        check('double-click: the crop editor with the text box and colour; written in (drawn on ↻, not as typed), a colour chosen, '
              'cropped 20% narrower, Done; one ⌘Z undoes it',
              [typed == was, refreshed != was, *done[:2], round(w - done[2], 2), *undone[:2], undone[2] == w],
              [True, True, '<p style="font-size: 60px">Merry Christmas</p>', '#f6efe0', 0.2, example, '#ffffff', True])
        await card(k).dblclick(); await pg.wait_for_selector('#cropper:not(.html-card)[open]')
        pane = lambda: pg.is_visible('#markup'); closed = await pane(); await pg.click('#html-toggle'); await settle(); opened = await pane()
        await pg.evaluate("navigator.clipboard.writeText = text => Promise.resolve(window.copied = text)")
        await pg.click('#ai-prompt'); copied = await pg.evaluate("copied"); h = round(400 / await card(k).evaluate("card => card.ratio"))
        check('Copy AI prompt: a prompt for this photo’s shape, ending where the request goes; the button says so',
              [f'400 px wide and {h} px tall' in copied, copied.endswith('Request: '), await pg.text_content('#ai-prompt')],
              [True, True, 'Copied ✓'])
        await pg.fill('#markup', 'Summer'); await pg.click('#done'); await settle()
        on_photo = lambda: card(k).evaluate("card => [card.html, !!card.layer.getAttribute('src')]")
        written_on = await on_photo(); await press('ControlOrMeta+z'); undone = await on_photo(); await press('ControlOrMeta+Shift+z')
        await card(k).dblclick(); await pg.wait_for_selector('#cropper[open]'); open_again = await pane(); await pg.click('#cancel')
        check('a photo: its editor with the HTML pane closed, the HTML button opens it; written on, its text over it, and the '
              'pane open next time; one ⌘Z takes it off', [closed, opened, written_on, open_again, undone],
              [False, True, ['Summer', True], True, [None, False]])
        check('the readout counts it apart', (await pg.evaluate("$('readout').firstChild.textContent")).endswith(', 1 HTML card'), True)
        async with pg.expect_download() as download: await pg.click('#export')
        await pg.wait_for_function("$('readout').dataset.said?.startsWith('Exported')")
        await press('ControlOrMeta+s'); await pg.wait_for_function("!unsaved()"); text = await layout()
        no_dialog = not await pg.is_visible('#collage-dialog')
        await open_folder(); await open_collage('Take 1.pzc.json')
        reopened = await layout() == text
        await pg.click('#refresh'); await pg.wait_for_function("$('readout').dataset.said?.startsWith('Read')"); await settle()
        check('Export works with it, named for the collage; ⌘S saves it (no dialog); reopened, and ↻: just as it was',
              [(await download.value).suggested_filename, no_dialog, reopened, await layout() == text], ['Take 1.jpg', True, True, True])
        for example in ('pattern', 'shapes'): await pg.click('#html-card-btn'); await pg.click(f'[data-example={example}]'); await settle()
        check('HTML Card ▸ Eg: Pattern, Eg: Shapes: stripes on deep red, balls in SVG', await pg.evaluate(
              "[...tray.children].slice(0, 2).map(card => [card.html.slice(0, 4), card.color])"), [['<svg', '#ffffff'], ['<div', '#9b1c1c']])
        await pg.click('#html-card-btn'); await pg.click('[data-example=prompt]'); await settle()
        await pg.dblclick('#tray > .card >> nth=0'); await pg.wait_for_selector('#cropper[open]'); opened = await pane()
        await pg.click('#ai-prompt'); copied = await pg.evaluate("copied"); await pg.click('#cancel')
        check('HTML Card ▸ AI Prompt: the pane open with what to do; the request under "Request:" ends the copied prompt',
              [opened, copied.startswith('Write HTML for a page 400 px wide and 300 px tall'), copied.endswith('Request: "Happy Birthday" with 6 different colored ballons drifting above')],
              [True, True, True])

        # ── An HTML card's size: set in the crop editor ──
        first = pg.locator('#tray > .card >> nth=0')
        await first.dblclick(); await pg.wait_for_selector('#cropper[open]')
        grip = await pg.locator('#crop-box [data-grip=e]').bounding_box(); photo = await pg.locator('#photo').bounding_box()
        await drag_by(grip['x'] + grip['width'] / 2, grip['y'] + grip['height'] / 2, -0.2 * photo['width'], 0)
        await pg.fill('#html-w', '800'); await pg.fill('#html-h', '200'); await pg.click('#ai-prompt'); copied = await pg.evaluate("copied")
        await pg.click('#done'); await settle()
        check("Size 800 × 200 in the crop editor: Copy AI prompt says so; Done: the card that shape, its crop kept (20% narrower), saved",
              [copied.startswith('Write HTML for a page 800 px wide and 200 px tall'),
               await first.evaluate("card => [card.width, card.ratio, Math.round(card.crop.w * 10) / 10]"), '"width": 800' in await layout()],
              [True, [800, 4, 0.8], True])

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
