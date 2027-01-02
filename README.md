# PhotoZero Collage

**Lay out photos as a collage — no app installed, runs locally in your browser**

I created this to speed up making collages quickly from a collection of image/photos to share out, use as a monitor background or print. Classic collage apps are too heavy, and want to copy your images or upload them. This requires nothing, just point it at your folder of images, and have instant fun.

## How to run

Open the GitHub-hosted **[PhotoZero Collage](https://krosenfe1d.github.io/photozero-collage/photozero-collage.html)**, or download [`photozero-collage.html`](photozero-collage.html) (GitHub's download button) and open it.

**Requires a Chromium-based browser** (Chrome, Edge…) on macOS, Windows or Linux, because it relies on Chromium's [File System Access API](https://developer.mozilla.org/docs/Web/API/Window/showDirectoryPicker). I've only tested it on macOS.

## What it does

Drag photos in and the collage fits itself: it always fills the width however you stack, stretch or resize them. Add special HTML or text tiles to your collage to spice things up.

- **Not a template.** Rows, columns and stacks nest as deep as you like, and any photo can stretch over its neighbors or leave a gap, so the layout suits your photos instead of the other way round.
- **Shuffle for a start.** Drop the photos you want into the collage and press R until a layout catches your eye, then make it yours.
- **Any photo in any shape.** Choose a tile shape, square or 4:5 say, for the photos you select and those you add from then on. With all of them alike, like a yearbook, the number in a row sets how large they are, and R rearranges them without changing the grid.
- **Full quality, any size.** Export draws on the original files at whatever width you choose, or fits an exact size: type one, or pick one made for a screen, a phone, an email, Instagram or a print.
- **Big folders.** Hundreds of photos are fine, weed out the ones you don't want as you go.
- **iPhone photos as they are.** HEIC photos work without converting them, on any Mac and most Windows PCs.
- **Write on a photo.** Double-click a photo in the collage, click anywhere on it and type. Move, copy, tilt, size and color the text as you like, with a soft shadow behind it where the photo is busy.
- **Come back to it.** Save as many collages of a folder as you like (small json files in the folder), and every change can be undone.

As you point at things, the toolbar shows what you can do there; the **?** button sums up the gestures.

## Safe and private

- Nothing leaves your computer. It's a single web page with no uploads, installs or dependencies.
- Your photos are never changed or deleted. The only files the page writes in the folder are its collages (`name.pz.json`), when you click Save, and the only ones it deletes, with × in Open collage… or Save as…; × on a photo in the folder sidebar just hides it there (Show: hidden brings it back); the exported JPEG goes to your Downloads.
- Closing or reloading the page with a layout you haven't saved asks first.

## More

- See [HOW-IT-WORKS](HOW-IT-WORKS.md)

